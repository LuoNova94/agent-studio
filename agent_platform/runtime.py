"""Durable single-Agent execution, process locking and conservative recovery."""

import contextlib
import json
import os
import time
from pathlib import Path

from . import tools, verification
from .contracts import PlatformError, canonical, digest, text
from .context import ContextEngine, DEFAULT_CONTEXT_CHARS, validate_budget, result_message
from .models import DEFAULT_MAX_OUTPUT_TOKENS, validate_output_budget
from .storage import now, uid
from .native import lock_file, unlock_file
from .recovery import verify_checkpoint
from .policies import ToolPolicies, covers
from .planning import require_dependencies
from .run_identity import bind, identity, require_run_binding
from .workspace import create_worktree, git, manifest, permitted, inspect_repo, run_tests


@contextlib.contextmanager
def project_lock(store, project):
    store.get("projects", project)
    locks = store.root / "locks"
    locks.mkdir(exist_ok=True)
    with (locks / f"project-{project}.lock").open("a+b") as stream:
        try:
            lock_file(stream)
        except BlockingIOError:
            raise PlatformError("PROJECT_BUSY", "项目正在提交或集成") from None
        try:
            yield
        finally:
            unlock_file(stream)


@contextlib.contextmanager
def task_lock(store, task):
    store.get("tasks", task)  # Only service-generated task IDs may select a lock file.
    locks = store.root / "locks"
    locks.mkdir(exist_ok=True)
    with (locks / f"{task}.lock").open("a+b") as stream:
        try:
            lock_file(stream)
        except BlockingIOError:
            raise PlatformError("RUN_BUSY", "任务正在由另一进程执行") from None
        try:
            yield
        finally:
            unlock_file(stream)


def integration_test_workspace(store, args):
    relative = Path(args["workspace"])
    target = permitted(store.root, args["workspace"])
    if len(relative.parts) != 2 or relative.parts[0] != "integration-checks":
        raise PlatformError("OPERATION_CONFLICT", "集成测试工作区引用无效")
    return target


class Harness:
    def __init__(self, store):
        self.store = store
        self.context = ContextEngine(store)
        self.policies = ToolPolicies(store)
        self._stop_check = None

    def control(self, run_id):
        acknowledged = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='run.control.applied' ORDER BY sequence DESC LIMIT 1", (run_id,)).fetchone()
        through = json.loads(acknowledged[0])["through_sequence"] if acknowledged else 0
        pending = self.store.db.execute("SELECT sequence,payload FROM events WHERE run_id=? AND type='run.control.requested' AND sequence>? ORDER BY sequence", (run_id, through)).fetchall()
        if not pending:
            return {"pending": False, "action": None, "through_sequence": through}
        action = "cancel" if any(json.loads(row["payload"])["action"] == "cancel" for row in pending) else "pause"
        return {"pending": True, "action": action, "through_sequence": pending[-1]["sequence"]}

    def _check_control(self, run_id):
        control = self.control(run_id)
        if control["pending"]:
            raise PlatformError("RUN_CANCELLED" if control["action"] == "cancel" else "RUN_PAUSED", "用户请求停止运行")
        if self._stop_check and self._stop_check():
            raise PlatformError("RUN_PAUSED", "执行进程与主应用的连接已关闭")

    def execution(self, run_id):
        row = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='run.execution.requested' ORDER BY sequence DESC LIMIT 1", (run_id,)).fetchone()
        if row is None:
            return {"request_id": None, "pending": False}
        request_id = json.loads(row[0])["request_id"]
        claimed = self.store.db.execute("SELECT 1 FROM events WHERE run_id=? AND type IN ('run.execution.started','run.execution.skipped') AND json_extract(payload,'$.execution_id')=?", (run_id, request_id)).fetchone()
        return {"request_id": request_id, "pending": claimed is None}

    def queue_execution(self, run_id, request_id):
        run = self.store.get("runs", run_id)
        value = {"command": "run.queue", "run_id": run_id}
        with task_lock(self.store, run["task_id"]), self.store.transaction():
            if self.store.receipt(request_id, value):
                return self.status(run_id)
            run = self.store.get("runs", run_id)
            if run["state"] not in {"created", "paused"}:
                raise PlatformError("INVALID_TRANSITION", "只有未启动或已暂停的运行可以排队")
            if self.control(run_id)["pending"]:
                raise PlatformError("CONTROL_PENDING", "先核对尚未完成的暂停或取消请求")
            self._verify_checkpoint(run_id)
            if run["adapter"] == "deepseek" and self.model_config(run_id) is None:
                raise PlatformError("MODEL_NOT_CONFIGURED", "此旧运行尚未固定模型，请先明确绑定配置版本")
            pending = self.execution(run_id)
            if not pending["pending"]:
                self.store.event(run_id, "run.execution.requested", {"request_id": text(request_id, "request_id", 200)})
            self.store.remember(request_id, value, run_id)
            return self.status(run_id)

    def _claim_execution(self, run_id, execution_id):
        with self.store.transaction():
            pending = self.execution(run_id)
            if not pending["pending"] or pending["request_id"] != execution_id:
                raise PlatformError("EXECUTION_CONFLICT", "执行请求已消费或被更新，不自动重放")
            self.store.event(run_id, "run.execution.started", {"execution_id": execution_id})

    def settle(self, run_id, reason="WORKER_STOPPED"):
        if reason not in {"WORKER_STOPPED", "WORKER_START_FAILED", "CREDENTIAL_MISSING", "CREDENTIAL_UNAVAILABLE"}:
            raise PlatformError("VALIDATION_ERROR", "运行核对原因无效")
        run = self.store.get("runs", run_id)
        with task_lock(self.store, run["task_id"]):
            run = self.store.get("runs", run_id)
            needs_settle = (run["state"] in {"created", "running", "recovering"} or
                            self.execution(run_id)["pending"] or self.control(run_id)["pending"])
            if needs_settle and run["state"] not in {"completed", "failed", "cancelled"}:
                self._verify_checkpoint(run_id)
                self._suspend(run_id, reason, run["elapsed"])
            return self.status(run_id)

    def request_control(self, run_id, action, request_id):
        if action not in {"pause", "cancel"}:
            raise PlatformError("VALIDATION_ERROR", "运行控制无效")
        value = {"command": "run.control", "run_id": run_id, "action": action}
        with self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return self.status(run_id)
            run = self.store.get("runs", run_id)
            if run["state"] not in {"completed", "failed", "cancelled"}:
                self.store.event(run_id, "run.control.requested", {"action": action, "request_id": request_id})
            self.store.remember(request_id, value, run_id)
        try:
            with task_lock(self.store, run["task_id"]):
                current = self.store.get("runs", run_id)
                if current["state"] not in {"completed", "failed", "cancelled"}:
                    self._verify_checkpoint(run_id)
                    self._suspend(run_id, "RUN_CANCELLED" if self.control(run_id)["action"] == "cancel" else "RUN_PAUSED", current["elapsed"])
        except PlatformError as error:
            if error.code != "RUN_BUSY":
                raise
        return self.status(run_id)

    def _suspend(self, run_id, code, elapsed, message=""):
        control = self.control(run_id)
        stopping = code in {"RUN_PAUSED", "RUN_CANCELLED", "WORKER_STOPPED", "WORKER_START_FAILED", "CREDENTIAL_MISSING", "CREDENTIAL_UNAVAILABLE"} or control["pending"]
        reconcile_failed = False
        if stopping and code != "CHECKPOINT_CORRUPT":
            try:
                self._reconcile(self.store.get("runs", run_id), allow_execute=False)
            except PlatformError as error:
                code, message = error.code, str(error)
                reconcile_failed = True
        blocked = reconcile_failed or code in {"WORKSPACE_DRIFT", "UNKNOWN_TOOL_OUTCOME", "CHECKPOINT_CORRUPT", "OPERATION_CONFLICT"}
        cancelled = stopping and control["action"] == "cancel" and not blocked
        run = self.store.get("runs", run_id)
        with self.store.transaction():
            self.store.db.execute("UPDATE runs SET state=?,elapsed=max(elapsed,?) WHERE id=?", ("cancelled" if cancelled else "paused", elapsed, run_id))
            if self.store.get("tasks", run["task_id"])["state"] == "ready":
                self.store.transition(run["task_id"], "running", "control acquired before execution")
            # Stopping one attempt preserves the business task for an explicit
            # retry/cancellation decision. The legacy CLI cancel command is separate.
            self.store.transition(run["task_id"], "blocked" if blocked else "paused", code)
            self.store.event(run_id, "run.cancelled" if cancelled else "run.paused", {"code": code, "message": message[:2000]})
            execution = self.execution(run_id)
            if execution["pending"]:
                self.store.event(run_id, "run.execution.skipped", {"execution_id": execution["request_id"], "code": code})
            if control["pending"] and not blocked:
                self.store.event(run_id, "run.control.applied", {**control, "pending": False})
            if code != "CHECKPOINT_CORRUPT":
                self.store.checkpoint(run_id)

    def create_task(self, project_id, agent_id, goal, test_argv, request_id, write_paths):
        goal = text(goal, "goal", 10000)
        if not isinstance(test_argv, list) or not test_argv or len(test_argv) > 30:
            raise PlatformError("VALIDATION_ERROR", "需要显式批准的测试 argv")
        test_argv = [text(v, "argv", 1000) for v in test_argv]
        if not isinstance(write_paths, list) or not 1 <= len(write_paths) <= 100:
            raise PlatformError("VALIDATION_ERROR", "需要用户指定 1—100 个允许修改的文件")
        project = self.store.get("projects", project_id)
        write_paths = [permitted(Path(project["repo_path"]), text(v, "write_paths", 1000)).relative_to(
            Path(project["repo_path"])).as_posix() for v in write_paths]
        value = {"command": "task.create", "project": project_id, "agent": agent_id,
                 "goal": goal, "test_argv": test_argv, "write_paths": write_paths}
        with self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return previous
            agent = self.store.get("agents", agent_id)
            if agent["project_id"] != project_id:
                raise PlatformError("FORBIDDEN", "任务与 Agent 不属于同一项目")
            if agent["status"] != "active":
                raise PlatformError("INVALID_TRANSITION", "已归档 Agent 不能接收新任务")
            self.policies.approve_task(project_id, agent_id, write_paths, test_argv)
            task, revision = uid(), uid()
            # Creating a task is the explicit user's approval of this goal and test argv.
            self.store.db.execute("INSERT INTO revisions VALUES(?,?,?,?)", (revision, project_id, goal, now()))
            self.store.db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,'ready',1,?)",
                                  (task, project_id, agent_id, revision, goal, canonical(test_argv), canonical(write_paths), now()))
            self.store.task_message(task)
            self.store.remember(request_id, value, task)
            return task

    def start(self, task_id, adapter_name, max_steps=12, max_seconds=180, max_context_chars=DEFAULT_CONTEXT_CHARS,
              max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS, *, model_config=None, request_id=None,
              expected_task_version=None, expected_profile_version=None):
        from .orchestration import require_capacity, require_member, requirements_for
        from .discussions import DiscussionService
        validate_budget(max_context_chars)
        validate_output_budget(max_output_tokens)
        if (adapter_name not in {"fake", "deepseek"} or type(max_steps) is not int or not 1 <= max_steps <= 100 or
                type(max_seconds) not in {int, float} or not 1 <= max_seconds <= 3600):
            raise PlatformError("VALIDATION_ERROR", "执行配置或预算无效")
        project_id = self.store.get("tasks", task_id)["project_id"]
        if model_config is not None:
            from .settings import ModelSettings
            model_config = ModelSettings(self.store).validate_snapshot(project_id, model_config)
            if adapter_name != model_config["provider"]:
                raise PlatformError("MODEL_CONFIG_CONFLICT", "运行适配器与模型配置不符")
        value = {"command": "runtime.start", "task_id": task_id, "adapter": adapter_name,
                 "max_steps": max_steps, "max_seconds": max_seconds, "max_context_chars": max_context_chars,
                 "max_output_tokens": max_output_tokens, "model_config": model_config}
        if expected_task_version is not None or expected_profile_version is not None:
            if any(type(version) is not int or version < 1 for version in (expected_task_version, expected_profile_version)):
                raise PlatformError('VALIDATION_ERROR', '分派需要准确的任务和身份版本')
            value.update(expected_task_version=expected_task_version, expected_profile_version=expected_profile_version)
        with project_lock(self.store, project_id), task_lock(self.store, task_id):
            if request_id is not None:
                previous = self.store.receipt(request_id, value)
                if previous:
                    return previous
            if self.store.db.execute("SELECT 1 FROM deliveries WHERE project_id=? AND kind='integrate' AND status IN ('prepared','executing')", (project_id,)).fetchone():
                raise PlatformError("PROJECT_BUSY", "项目仍有未核对的集成执行意图，请先恢复或明确放弃")
            if self.store.db.execute(
                    "SELECT 1 FROM operations o JOIN runs r ON r.id=o.run_id JOIN tasks t ON t.id=r.task_id "
                    "WHERE t.project_id=? AND o.name='integration_test' AND o.status IN ('prepared','executing','unknown')",
                    (project_id,)).fetchone():
                raise PlatformError("UNKNOWN_TOOL_OUTCOME", "项目仍有未核对的集成测试进程，先核对执行环境")
            task = self.store.get("tasks", task_id)
            if task["state"] != "ready":
                raise PlatformError("INVALID_TRANSITION", "只有 ready 任务可以新建 Run；暂停后请 resume")
            if expected_task_version is not None and (task['version'] != expected_task_version or self.store.get('agents', task['agent_id'])['version'] != expected_profile_version):
                raise PlatformError('VERSION_CONFLICT', '任务或负责人配置已改变，请重新核对分派')
            self.policies.approve_task(project_id, task['agent_id'], json.loads(task['write_paths']), json.loads(task['test_argv']))
            if self.store.db.execute("SELECT 1 FROM runs WHERE task_id=? AND state IN ('created','running','recovering','paused')", (task_id,)).fetchone():
                raise PlatformError("RUN_BUSY", "任务已有未终结 Run，请恢复原 Run")
            match = require_member(self.store, task)
            require_capacity(self.store, project_id)
            run = uid()
            repo = Path(self.store.get("projects", task["project_id"])["repo_path"])
            base_head = inspect_repo(repo)
            dependencies = require_dependencies(self.store, task_id, base_head=base_head)
            workspace = self.store.root / "worktrees" / run
            profile = self.store.get("agents", task["agent_id"])["version"]
            # Reserve the Run before creating a worktree. An incomplete preparation is inspectable.
            with self.store.transaction():
                self.store.db.execute(
                    "INSERT INTO runs(id,task_id,profile_version,state,adapter,workspace,base_head,"
                    "expected_manifest,transcript,max_steps,max_seconds,created_at)"
                    " VALUES(?,?,?,'created',?,?,?,'{}','[]',?,?,?)",
                    (run, task_id, profile, adapter_name, str(workspace), base_head, max_steps, max_seconds, now()))
                self.store.event(run, 'tool.policy.bound', self.policies.binding(project_id, task['agent_id']))
                bind(self.store, self.store.get('runs', run), dependencies)
                self.store.event(run, 'dispatch.authorized', {'task_version': task['version'], 'member': match,
                    'requirements': requirements_for(self.store, task_id)})
                self.store.event(run, 'project.decisions.bound', DiscussionService(self.store).run_references(project_id, task_id))
                from .learning import LearningService
                LearningService(self.store).bind(self.store.get('runs', run), max_context_chars)
                if model_config is not None:
                    self.store.event(run, "model.configured", model_config)
                if request_id is not None:
                    self.store.remember(request_id, value, run)
            try:
                create_worktree(repo, workspace, run, base_head)
                current = canonical(manifest(workspace))
                with self.store.transaction():
                    self.store.db.execute("UPDATE runs SET expected_manifest=? WHERE id=?", (current, run))
                    self.store.event(run, "workspace.created", {"path": str(workspace)})
                    self.store.event(run, "context.configured", {"max_context_chars": max_context_chars})
                    self.store.event(run, "output.configured", {"max_output_tokens": max_output_tokens})
                    self.store.checkpoint(run)
            except BaseException:
                # A failed setup retains any workspace for diagnosis; no destructive cleanup.
                with self.store.transaction():
                    self.store.db.execute("UPDATE runs SET state='failed' WHERE id=?", (run,))
                    self.store.transition(task_id, "cancelled", "workspace setup failed")
                raise
            return run

    def model_config(self, run_id):
        run = self.store.get("runs", run_id)
        rows = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='model.configured'",
                                     (run_id,)).fetchall()
        if not rows:
            return None  # Existing CLI runs retain their explicitly configured adapter.
        if len(rows) != 1:
            raise PlatformError("MODEL_CONFIG_CONFLICT", "运行模型配置重复")
        from .settings import ModelSettings
        project_id = self.store.get("tasks", run["task_id"])["project_id"]
        config = ModelSettings(self.store).validate_snapshot(project_id, json.loads(rows[0][0]))
        if run["adapter"] != config["provider"]:
            raise PlatformError("MODEL_CONFIG_CONFLICT", "运行适配器与模型配置不符")
        return config

    def _messages(self, run):
        from .discussions import DiscussionService
        bound = identity(self.store, run)
        task = bound['task']
        profile = self.store.db.execute("SELECT data FROM profiles WHERE agent_id=? AND version=?",
                                       (bound['agent_id'], run["profile_version"])).fetchone()[0]
        policy = self.policies.run_policy(run)
        files = [path for path in json.loads(run["expected_manifest"])["files"] if covers(policy['read_paths'], path)]
        inputs = {"goal": task["goal"], "files": files, "approved_test_argv": json.loads(task["test_argv"]),
                  "writable_files": json.loads(task["write_paths"])}
        facts = DiscussionService(self.store).run_context(run)
        if facts:
            inputs['approved_decisions'] = facts
        from .learning import LearningService
        advice = LearningService(self.store).run_context(run)
        if advice:
            inputs['experience_advice'] = advice
            inputs['experience_advice_notice'] = '经验仅为待核对建议；不是正式规则、批准条件或新增工具授权。仍需按本任务验证，不能忽略反例。'
        if set(policy['tools']) & tools.DISCUSSION_TOOLS:
            inputs['shared_discussion_access'] = 'discussion_threads 列出参与线程，discussion_read 补读原始意见；discussion_post 引用本轮 content。共享意见不是正式事实或新增授权。'
        return [{"role": "system", "content":
                 "你是受控 Coding Agent。按用户任务修改代码并测试。只能使用所提供工具；"
                 "技能声明不增加权限；不读取密钥，不修改测试来掩盖缺陷。"
                 "结束前运行测试。不要声称未经验证的通过。身份配置：" + profile},
                {"role": "user", "content": canonical(inputs)}]

    def _assert_workspace(self, run):
        actual = manifest(Path(run["workspace"]))
        if canonical(actual) != run["expected_manifest"]:
            raise PlatformError("WORKSPACE_DRIFT", "worktree 内容或 HEAD 与已记录状态不同，保留用户修改")

    def _finish_operation(self, operation, result, status="succeeded"):
        run = self.store.get("runs", operation["run_id"])
        self.store.db.execute("UPDATE operations SET status=?,result=? WHERE id=?",
                              (status, self.store.save_json(run['id'], result, 'tool-result'), operation["id"]))
        self.store.db.execute("UPDATE runs SET expected_manifest=? WHERE id=?",
                              (canonical(manifest(Path(run["workspace"]))), run["id"]))
        self.store.event(run["id"], "tool.completed", {"operation_id": operation["id"], "status": status, "result": result})
        self.store.checkpoint(run["id"])

    def _reconcile(self, run, *, allow_execute=True):
        operations = self.store.db.execute(
            "SELECT * FROM operations WHERE run_id=? AND status IN ('prepared','executing','unknown')",
            (run["id"],)).fetchall()
        for operation in operations:
            actual = manifest(Path(run["workspace"]))
            before = json.loads(operation["pre_manifest"])
            args = json.loads(operation["args"])
            if operation["args_hash"] != digest({"name": operation["name"], "args": args}):
                raise PlatformError("OPERATION_CONFLICT", "持久化工具参数校验失败")
            if operation['name'] == 'discussion_post':
                from .discussions import DiscussionService
                recorded = DiscussionService(self.store).posted(operation)
                if recorded is not None:
                    if actual != before:
                        raise PlatformError('WORKSPACE_DRIFT', '共享发言后工作区发生未确认变化')
                    with self.store.transaction():
                        self._finish_operation(operation, recorded)
                    continue
            if operation["name"] in tools.WRITE_TOOLS:
                import hashlib
                expected = json.loads(operation["pre_manifest"])
                relative = args["path"]
                # Resolve again: a replaced symlink must never escape recovery checks.
                permitted(Path(run["workspace"]), relative)
                task = self.store.get("tasks", run["task_id"])
                if relative not in json.loads(task["write_paths"]):
                    raise PlatformError("FORBIDDEN", "恢复补丁不在用户批准的文件清单")
                if relative not in expected["files"]:
                    raise PlatformError("WORKSPACE_DRIFT", "补丁目标不在操作前文件清单")
                expected["files"][relative]["sha256"] = (self._edit_plan(operation)["after_sha256"]
                    if operation["name"] == "file_edit" else hashlib.sha256(args["after"].encode()).hexdigest())
                if actual == expected:
                    with self.store.transaction():
                        self._finish_operation(operation, {"patched": relative, "reconciled": True})
                    continue
                if actual != before:
                    raise PlatformError("WORKSPACE_DRIFT", "补丁结果与前后快照都不同，不自动覆盖")
                # No side effect exists: safely execute with the same operation ID below.
            elif operation["name"] == "test_run" and operation["status"] != "prepared":
                with self.store.transaction():
                    self.store.db.execute("UPDATE operations SET status='unknown' WHERE id=?", (operation["id"],))
                    if operation["status"] != "unknown":
                        self.store.event(run["id"], "tool.outcome.unknown", {"operation_id": operation["id"]})
                raise PlatformError("UNKNOWN_TOOL_OUTCOME", "中断的测试可能仍有子进程，不自动重跑；请先核对执行环境")
            elif actual != before:
                raise PlatformError("WORKSPACE_DRIFT", "工具执行中发生未确认的工作区变化")
            if not allow_execute:
                # A confirmed stop never starts a prepared effect just to settle it.
                result = {"ok": False, "code": "RUN_INTERRUPTED", "interrupted": True}
                if operation["name"] == "test_run":
                    result.update(exit_code=None, timed_out=False, processes_stopped=True)
                with self.store.transaction():
                    self._finish_operation(operation, result, status="failed")
                continue
            # Read-only operations, or prepared tests that never reached executing, can repeat.
            self._execute(operation, None, run["epoch"])
        self._assert_workspace(self.store.get("runs", run["id"]))

    def _edit_plan(self, operation):
        rows = self.store.db.execute(
            "SELECT payload FROM events WHERE run_id=? AND type='tool.edit.prepared' AND json_extract(payload,'$.operation_id')=?",
            (operation["run_id"], operation["id"])).fetchall()
        if len(rows) != 1:
            raise PlatformError("OPERATION_CONFLICT", "局部编辑计划缺失或重复")
        plan = json.loads(rows[0][0])
        checksum = plan.pop("hash", None)
        after = plan.get("after_sha256")
        if (checksum != digest(plan) or plan.get("version") != 1 or
                plan.get("args_hash") != operation["args_hash"] or
                plan.get("pre_manifest_hash") != digest(json.loads(operation["pre_manifest"])) or
                not isinstance(after, str) or len(after) != 64 or any(c not in "0123456789abcdef" for c in after)):
            raise PlatformError("OPERATION_CONFLICT", "局部编辑计划校验失败")
        return plan

    def _execute(self, operation, fault, expected_epoch):
        run = self.store.get("runs", operation["run_id"])
        require_run_binding(self.store, run)
        policy = self.policies.authorize(run, operation['name'], json.loads(operation['args']))
        self._check_control(run["id"])
        self._assert_workspace(run)
        with self.store.transaction():
            if expected_epoch != run["epoch"]:
                raise PlatformError("STALE_LEASE", "执行租约已失效")
            self.store.db.execute("UPDATE operations SET status='executing',epoch=? WHERE id=?",
                                  (run["epoch"], operation["id"]))
        task = self.store.get("tasks", run["task_id"])
        args = json.loads(operation["args"])
        if operation["args_hash"] != digest({"name": operation["name"], "args": args}):
            raise PlatformError("OPERATION_CONFLICT", "持久化工具参数校验失败")
        if operation["name"] in tools.WRITE_TOOLS and args["path"] not in json.loads(task["write_paths"]):
            raise PlatformError("FORBIDDEN", "恢复补丁不在用户批准的文件清单")
        verification_record = None
        if verification.isolated(operation):
            if fault == 'before_verification_prepare':
                os._exit(86)
            target, before = verification.prepare(self.store, run, operation, fault=fault)
            with self.store.transaction():
                self.store.event(run['id'], 'verification.prepared', {'operation_id': operation['id'],
                    'workspace': target.relative_to(self.store.root).as_posix(), 'input_hash': digest(before)})
                self.store.checkpoint(run['id'])
            if fault == 'before_verification_test':
                os._exit(86)
            result = run_tests(target, json.loads(task['test_argv']), min(30, max(1, run['max_seconds'] - run['elapsed'])),
                               stop_check=lambda: self._check_control(run['id']))
            if fault == 'after_verification_test':
                os._exit(86)
            observed = verification.current(self.store, operation)
            if not verification.inputs_unchanged(before, observed):
                result['code'] = 'VERIFICATION_MUTATED'
            verification_record = {'operation_id': operation['id'], 'input_hash': digest(before),
                                   'result_hash': digest(result), 'observed': observed}
        elif operation["name"] == "file_edit":
            plan = self._edit_plan(operation)
            prepared = tools.prepare_edit(Path(run["workspace"]), args)
            if prepared["after_sha256"] != plan["after_sha256"]:
                raise PlatformError("OPERATION_CONFLICT", "局部编辑计划与计算结果不同")
            result = tools.patch_file(Path(run["workspace"]), {
                "path": args["path"], "before": prepared["before"], "after": prepared["after"]}, preserve_newlines=True)
        elif operation["name"] == "tool_history":
            tools.validate(operation["name"], args)
            result = self.context.history(run["id"], **args)
        elif operation["name"] == "tool_result_read":
            tools.validate(operation["name"], args)
            result = self.context.read_result(run["id"], **args)
        elif operation['name'] in tools.DISCUSSION_TOOLS:
            from .discussions import DiscussionService
            discussions = DiscussionService(self.store)
            if operation['name'] == 'discussion_threads':
                result = discussions.participant_threads(run, **args)
            elif operation['name'] == 'discussion_read':
                result = discussions.participant_history(run, **args)
            else:
                if fault == 'before_discussion_post':
                    os._exit(86)
                try:
                    result = discussions.post(operation)
                except PlatformError as error:
                    if error.code not in {'INVALID_TRANSITION', 'VALIDATION_ERROR'}:
                        raise
                    result = {'ok':False, 'code':error.code, 'message':str(error)}
                if fault == 'after_discussion_post':
                    os._exit(86)
        else:
            try:
                result = tools.execute(Path(run["workspace"]), operation["name"], args,
                                       json.loads(task["test_argv"]), max(1, run["max_seconds"] - run["elapsed"]),
                                       stop_check=lambda: self._check_control(run["id"]),
                                       read_allowed=lambda path: covers(policy['read_paths'], path))
            except PlatformError as exc:
                # A rejected old-text precondition made no change. Preserve the failed
                # operation and let the model reread, rather than trapping resume forever.
                if (operation["name"] != "file_patch" or exc.code != "WORKSPACE_DRIFT" or
                        canonical(manifest(Path(run["workspace"]))) != operation["pre_manifest"]):
                    raise
                result = {"ok": False, "code": exc.code,
                          "message": "补丁未执行。请重新读取文件；before 和 after 必须分别提供完整文件文本，不能使用局部片段。"}
                with self.store.transaction():
                    self._finish_operation(operation, result, status="failed")
                return result
        if fault == "after_patch" and operation["name"] in tools.WRITE_TOOLS:
            os._exit(86)  # CLI-only fixture fault injection; never inferred from a model response.
        if fault == "after_test" and operation["name"] == "test_run":
            os._exit(86)  # Process tree has exited; deliberately lose the unrecorded result.
        current = manifest(Path(run["workspace"]))
        if operation["name"] == "file_edit":
            expected = json.loads(operation["pre_manifest"])
            expected["files"][args["path"]]["sha256"] = plan["after_sha256"]
            if current != expected:
                raise PlatformError("WORKSPACE_DRIFT", "局部编辑后工作区与计划不一致")
        elif operation["name"] not in tools.WRITE_TOOLS and canonical(current) != operation["pre_manifest"]:
            raise PlatformError("WORKSPACE_DRIFT", "只读工具/测试改变了源文件，停止自动执行")
        with self.store.transaction():
            if verification_record is not None:
                verification_record['reports'] = verification.archive_reports(
                    self.store, operation, before, observed)
                self.store.event(run['id'], 'verification.tested', verification_record)
            self._finish_operation(operation, result, status="failed" if result.get("interrupted") or result.get('ok') is False or result.get('code') == 'VERIFICATION_MUTATED' else "succeeded")
        if verification_record is not None and fault == 'after_verification_recorded':
            os._exit(86)
        return result

    def _tool(self, run, call, fault, *, verify=False):
        require_run_binding(self.store, run)
        call_id = text(call.get("id"), "call_id", 200)
        fn = call.get("function", {})
        name = fn.get("name")
        try:
            args = json.loads(fn["arguments"])
        except (KeyError, TypeError, ValueError):
            raise PlatformError("VALIDATION_ERROR", "工具参数必须是完整 JSON 对象") from None
        try:
            tools.validate(name, args)
        except PlatformError as exc:
            with self.store.transaction():
                self.store.event(run["id"], "tool.denied", {"call_id": call_id, "code": exc.code})
            raise
        if verify:
            if name != 'test_run' or args != {}:
                raise PlatformError('VALIDATION_ERROR', '内部复验只能使用已批准的测试命令')
            args = dict(verification.ARGUMENTS)
        if "path" in args:
            # Normalize aliases before logging so replay compares the same manifest entry.
            resolved = permitted(Path(run["workspace"]), args["path"])
            args["path"] = resolved.relative_to(Path(run["workspace"])).as_posix()
            task = self.store.get("tasks", run["task_id"])
            if name in tools.WRITE_TOOLS and args["path"] not in json.loads(task["write_paths"]):
                with self.store.transaction():
                    self.store.event(run["id"], "tool.denied", {"call_id": call_id, "code": "FORBIDDEN"})
                raise PlatformError("FORBIDDEN", "补丁目标不在用户批准的可写文件清单中")
        try:
            self.policies.authorize(run, name, args)
        except PlatformError as exc:
            with self.store.transaction():
                self.store.event(run['id'], 'tool.denied', {'call_id': call_id, 'code': exc.code})
            raise
        previous = self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND call_id=?",
                                         (run["id"], call_id)).fetchone()
        if previous:
            if previous["args_hash"] != digest({"name": name, "args": args}):
                raise PlatformError("OPERATION_CONFLICT", "相同工具调用 ID 的参数发生变化")
            if previous["status"] not in {"succeeded", "failed", "denied"}:
                raise PlatformError("UNKNOWN_TOOL_OUTCOME", "工具结果尚未核对")
            return self.store.load_json(run['id'], previous["result"])
        self._assert_workspace(run)
        operation = uid()
        edit_plan, rejection = None, None
        if name == "file_edit":
            try:
                prepared = tools.prepare_edit(Path(run["workspace"]), args)
                if prepared["before_sha256"] != json.loads(run["expected_manifest"])["files"][args["path"]]["sha256"]:
                    raise PlatformError("WORKSPACE_DRIFT", "准备编辑时文件内容发生变化")
                edit_plan = {"version": 1, "operation_id": operation,
                             "args_hash": digest({"name": name, "args": args}),
                             "pre_manifest_hash": digest(json.loads(run["expected_manifest"])),
                             "after_sha256": prepared["after_sha256"]}
                edit_plan["hash"] = digest(edit_plan)
            except PlatformError as exc:
                if exc.code != "EDIT_CONFLICT":
                    raise
                rejection = {"ok": False, "code": exc.code, "message": str(exc)}
            self._assert_workspace(run)
        with self.store.transaction():
            self.store.db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?,'prepared',?,NULL)",
                                  (operation, run["id"], call_id, name, canonical(args),
                                   digest({"name": name, "args": args}), run["epoch"], run["expected_manifest"]))
            self.store.event(run["id"], "tool.requested", {"operation_id": operation, "name": name,
                "call_id": call_id, "args_hash": digest({"name": name, "args": args}),
                "pre_manifest_hash": digest(json.loads(run["expected_manifest"]))})
            if edit_plan is not None:
                self.store.event(run["id"], "tool.edit.prepared", edit_plan)
            if rejection is not None:
                self._finish_operation(self.store.get("operations", operation), rejection, status="failed")
            else:
                self.store.checkpoint(run["id"])
        if rejection is not None:
            return rejection
        if fault == "before_patch" and name in tools.WRITE_TOOLS:
            os._exit(86)
        return self._execute(self.store.get("operations", operation), fault, run["epoch"])

    def execute(self, run_id, adapter, *, fault=None, stop_check=None, execution_id=None):
        initial = self.store.get("runs", run_id)
        with task_lock(self.store, initial["task_id"]):
            initial = self.store.get("runs", run_id)
            if initial["state"] in {"completed", "cancelled", "failed"}:
                raise PlatformError("INVALID_TRANSITION", "终结 Run 不能恢复")
            if execution_id is not None:
                self._claim_execution(run_id, execution_id)
            start = time.monotonic()
            base_elapsed = initial["elapsed"]
            self._stop_check = stop_check
            if hasattr(adapter, "cancel_check"):
                adapter.cancel_check = lambda: self._check_control(run_id)
            try:
                with self.store.transaction():
                    self.store.db.execute("UPDATE runs SET state='recovering',epoch=epoch+1 WHERE id=?", (run_id,))
                    self.store.event(run_id, "run.recovering", {})
                self._verify_checkpoint(run_id)
                require_run_binding(self.store, initial)
                self.policies.run_policy(self.store.get('runs', run_id))
                self._check_control(run_id)
                self._reconcile(self.store.get("runs", run_id))
                with self.store.transaction():
                    self.store.db.execute("UPDATE runs SET state='running' WHERE id=?", (run_id,))
                    self.store.transition(initial["task_id"], "running", "run start/resume")
                    self.store.event(run_id, "run.started", {})
                while True:
                    self._check_control(run_id)
                    run = self.store.get("runs", run_id)
                    elapsed = base_elapsed + time.monotonic() - start
                    messages = self.store.load_json(run_id, run["transcript"]) or self._messages(run)
                    # A complete model message is durable before any requested tool starts.
                    pending = messages[-1] if messages[-1]["role"] == "assistant" else None
                    if elapsed >= run["max_seconds"] or (not pending and run["steps"] >= run["max_steps"]):
                        raise PlatformError("BUDGET_EXCEEDED", "达到步数或执行时间预算")
                    if not pending:
                        require_run_binding(self.store, run)
                        self._assert_workspace(run)
                        messages, rebuilt = self.context.prepare(run, messages, self._messages(run))
                        if rebuilt and fault == "after_context_rebuild":
                            os._exit(86)
                        # The Run's saved configuration wins over a fresh adapter's own value.
                        max_output_tokens = self.output_budget(run_id)
                        if hasattr(adapter, "max_output_tokens"):
                            validate_output_budget(max_output_tokens)
                            adapter.max_output_tokens = max_output_tokens
                        if hasattr(adapter, "timeout"):
                            adapter.timeout = min(adapter.timeout, max(1, run["max_seconds"] - elapsed))
                        config = self.model_config(run_id)
                        if config is not None:
                            if not hasattr(adapter, "model"):
                                raise PlatformError("MODEL_CONFIG_CONFLICT", "执行适配器不能使用已固定的模型配置")
                            adapter.model = config["model"]
                        try:
                            turn = adapter.complete(messages, tools.definitions(self.policies.run_policy(run)['tools']))
                        except PlatformError as exc:
                            with self.store.transaction():
                                self.store.event(run_id, "model.turn.failed", {
                                    "code": exc.code, "input_hash": digest(messages),
                                    "usage": None, "usage_status": "unknown"})
                            raise
                        self._check_control(run_id)
                        elapsed = base_elapsed + time.monotonic() - start
                        pending = turn.message
                        messages.append(pending)
                        with self.store.transaction():
                            self.store.db.execute("UPDATE runs SET transcript=?,steps=steps+1,elapsed=max(elapsed,?) WHERE id=?",
                                                  (self.store.save_json(run_id, messages, 'transcript'), elapsed, run_id))
                            self.store.event(run_id, "model.turn.completed", {"usage": turn.usage, "message": pending})
                            self.store.checkpoint(run_id)
                    if not pending.get("tool_calls"):
                        self._check_control(run_id)
                        self._verify_result(run_id, fault=fault)
                        return self.status(run_id)
                    # Resume a partially completed multi-tool turn by call ID.
                    all_calls = pending["tool_calls"]
                    if len(all_calls) > 16:
                        raise PlatformError("VALIDATION_ERROR", "单轮工具数量超过上限")
                    for call in all_calls:
                        self._check_control(run_id)
                        if base_elapsed + time.monotonic() - start >= run["max_seconds"]:
                            raise PlatformError("BUDGET_EXCEEDED", "执行时间预算已耗尽，工具不启动")
                        result = self._tool(self.store.get("runs", run_id), call, fault)
                        # Keep the whole tool group atomic in the transcript, operations provide dedupe.
                        operation = self.store.db.execute('SELECT id FROM operations WHERE run_id=? AND call_id=?',
                                                          (run_id, call['id'])).fetchone()
                        content = result_message(result, operation['id'])
                        messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
                    with self.store.transaction():
                        self.store.db.execute("UPDATE runs SET transcript=?,elapsed=max(elapsed,?) WHERE id=?",
                                              (self.store.save_json(run_id, messages, 'transcript'), base_elapsed + time.monotonic() - start, run_id))
                        self.store.checkpoint(run_id)
            except (PlatformError, KeyboardInterrupt, OSError, ValueError) as exc:
                code = exc.code if isinstance(exc, PlatformError) else type(exc).__name__
                self._suspend(run_id, code, base_elapsed + time.monotonic() - start, str(exc))
                if code in {"RUN_PAUSED", "RUN_CANCELLED"}:
                    return self.status(run_id)
                raise
            finally:
                self._stop_check = None

    def _verify_checkpoint(self, run_id):
        verify_checkpoint(self.store, run_id)

    def _verify_result(self, run_id, *, fault=None):
        run = self.store.get("runs", run_id)
        self._assert_workspace(run)
        # Verification also goes through the durable tool protocol so an interrupted test stays unknown.
        call_id = f"isolated-verification-{run['steps']}"
        previous = self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND args=? AND "
            "(call_id=? OR call_id LIKE ?) ORDER BY rowid DESC", (run_id, canonical(verification.ARGUMENTS), call_id, call_id + '-retry-%')).fetchall()
        if previous:
            latest = previous[0]
            if latest['status'] == 'failed' and self.store.load_json(run_id, latest['result']).get('code') == 'TEST_INTERRUPTED':
                call_id += '-retry-' + str(len(previous))
            else:
                call_id = latest['call_id']
        result = self._tool(run, {"id": call_id,
                                "function": {"name": "test_run", "arguments": "{}"}}, fault, verify=True)
        operation = self.store.db.execute('SELECT * FROM operations WHERE run_id=? AND call_id=?', (run_id, call_id)).fetchone()
        if result["exit_code"] != 0 or result["timed_out"] or result.get('interrupted') or result.get('code'):
            messages = self.store.load_json(run_id, run["transcript"])
            messages.append({"role": "user", "content": "独立复验未通过，请继续按原授权修复。证据：" + result_message(result, operation['id'])})
            with self.store.transaction():
                self.store.db.execute("UPDATE runs SET transcript=? WHERE id=?", (self.store.save_json(run_id, messages, 'transcript'), run_id))
                self.store.checkpoint(run_id)
            raise PlatformError("VERIFICATION_FAILED", "独立复验未通过；任务未完成")
        if operation['pre_manifest'] != self.store.get('runs', run_id)['expected_manifest']:
            raise PlatformError('WORKSPACE_DRIFT', '独立复验后候选发生变化，不能沿用测试结果')
        evidence = {"snapshot": manifest(Path(run["workspace"])),
                    "diff": git(Path(run["workspace"]), "diff", "--no-ext-diff", "--no-textconv"),
                    "test": result, "verification": verification.evidence(self.store, operation),
                    "provider": run["adapter"], "integration": "pending"}
        with self.store.transaction():
            self._check_control(run_id)
            self.store.event(run_id, "verification.completed", evidence)
            self.store.db.execute("UPDATE runs SET state='completed' WHERE id=?", (run_id,))
            self.store.transition(run["task_id"], "verifying", "candidate independently tested; awaiting integration")
            self.store.event(run_id, "run.completed", {"task_state": "verifying"})
            self.store.checkpoint(run_id)

    def cancel(self, run_id):
        run = self.store.get("runs", run_id)
        with task_lock(self.store, run["task_id"]):
            run = self.store.get("runs", run_id)
            if run["state"] in {"completed", "failed", "cancelled"}:
                raise PlatformError("INVALID_TRANSITION", "Run 已终结")
            unknown = self.store.db.execute("SELECT 1 FROM operations WHERE run_id=? AND status IN ('executing','unknown') AND name='test_run'", (run_id,)).fetchone()
            if unknown:
                raise PlatformError("UNKNOWN_TOOL_OUTCOME", "测试进程结果未知，先人工核对；保留写入预留")
            self._verify_checkpoint(run_id)
            self._reconcile(run, allow_execute=False)
            with self.store.transaction():
                self.store.db.execute("UPDATE runs SET state='cancelled' WHERE id=?", (run_id,))
                self.store.transition(run["task_id"], "cancelled", "user cancelled")
                self.store.event(run_id, "run.cancelled", {})
                self.store.checkpoint(run_id)

    def inspect_recovery(self, run_id):
        run = self.store.get("runs", run_id)
        actual = manifest(Path(run["workspace"]))
        operations = self.store.db.execute(
            "SELECT id,name,args,status,pre_manifest FROM operations WHERE run_id=? AND status IN ('prepared','executing','unknown') ORDER BY rowid",
            (run_id,)).fetchall()
        pending = []
        for op in operations:
            if verification.isolated(op):
                fingerprint = verification.current(self.store, op)
            else:
                workspace = (integration_test_workspace(self.store, json.loads(op["args"]))
                             if op["name"] == "integration_test" else Path(run["workspace"]))
                fingerprint = manifest(workspace)
            pending.append({"operation_id": op["id"], "tool": op["name"], "status": op["status"],
                            "before_workspace_hash": digest(json.loads(op["pre_manifest"])),
                            "workspace_hash": digest(fingerprint),
                            "workspace_matches": canonical(fingerprint) == op["pre_manifest"]})
        return {"run_id": run_id, "run_state": run["state"], "workspace_hash": digest(actual),
                "recorded_workspace_hash": digest(json.loads(run["expected_manifest"])),
                "workspace_matches": canonical(actual) == run["expected_manifest"],
                "operations": pending,
                "process_status": "not_inferred", "requires": "人工核对测试进程及其子进程已停止后，才能提交 test-resolve"}

    def resolve_test(self, run_id, operation_id, expected_workspace_hash, *, processes_stopped, reason, request_id):
        if processes_stopped is not True:
            raise PlatformError("VALIDATION_ERROR", "必须明确确认测试进程及其子进程已停止")
        reason = text(reason, "reason", 2000)
        request_id = text(request_id, "request_id", 200)
        if (not isinstance(expected_workspace_hash, str) or len(expected_workspace_hash) != 64 or
                any(c not in "0123456789abcdef" for c in expected_workspace_hash)):
            raise PlatformError("VALIDATION_ERROR", "需要 recovery-inspect 提供的工作区哈希")
        value = {"command": "test.resolve", "run_id": run_id, "operation_id": operation_id,
                 "workspace_hash": expected_workspace_hash, "processes_stopped": True, "reason": reason}
        run = self.store.get("runs", run_id)
        with task_lock(self.store, run["task_id"]):
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            run = self.store.get("runs", run_id)
            operation = self.store.get("operations", operation_id)
            integration = operation["name"] == "integration_test"
            allowed = (integration and run["state"] == "completed" and operation["status"] in {"prepared", "executing", "unknown"})
            allowed = allowed or (not integration and operation["name"] == "test_run" and run["state"] == "paused" and operation["status"] in {"executing", "unknown"})
            if operation["run_id"] != run_id or not allowed:
                raise PlatformError("INVALID_TRANSITION", "只能核对当前已暂停 Run 中结果未知的测试")
            self._verify_checkpoint(run_id)
            self._assert_workspace(run)
            args = json.loads(operation["args"])
            isolated = verification.isolated(operation)
            target_manifest = (canonical(verification.current(self.store, operation)) if isolated else
                canonical(manifest(integration_test_workspace(self.store, args))) if integration else run["expected_manifest"])
            if (digest(json.loads(target_manifest)) != expected_workspace_hash or
                    operation["pre_manifest"] != (run['expected_manifest'] if isolated else target_manifest)):
                raise PlatformError("WORKSPACE_DRIFT", "核对目标已改变；保留现有文件与未知结果")
            if operation["args_hash"] != digest({"name": operation["name"], "args": args}):
                raise PlatformError("OPERATION_CONFLICT", "测试操作参数校验失败")
            result = {"ok": False, "code": "TEST_INTERRUPTED", "outcome": "unknown", "exit_code": None,
                      "timed_out": False, "processes_stopped": True, "source": "user", "reason": reason,
                      "workspace_hash": expected_workspace_hash}
            response = {"run_id": run_id, "operation_id": operation_id, "status": "failed", "result": result}
            with self.store.transaction():
                self.store.event(run_id, "tool.test.resolved", {"operation_id": operation_id, **result})
                self._finish_operation(operation, result, status="failed")
                self.store.remember(request_id, value, canonical(response))
            return response

    def configure_context(self, run_id, max_context_chars):
        validate_budget(max_context_chars)
        run = self.store.get("runs", run_id)
        with task_lock(self.store, run["task_id"]):
            run = self.store.get("runs", run_id)
            if run["state"] not in {"created", "paused"}:
                raise PlatformError("INVALID_TRANSITION", "只有未启动或已暂停的 Run 可以调整上下文预算")
            self._verify_checkpoint(run_id)
            with self.store.transaction():
                self.store.event(run_id, "context.configured", {
                    "max_context_chars": max_context_chars, "previous": self.context.budget(run_id), "source": "user"})
                self.store.checkpoint(run_id)
        return self.status(run_id)

    def output_budget(self, run_id):
        """Latest saved output budget; legacy Runs without the event keep the default."""
        row = self.store.db.execute(
            "SELECT payload FROM events WHERE run_id=? AND type='output.configured' ORDER BY sequence DESC LIMIT 1",
            (run_id,)).fetchone()
        if row is None:
            return DEFAULT_MAX_OUTPUT_TOKENS
        try:
            return validate_output_budget(json.loads(row[0])["max_output_tokens"])
        except (KeyError, TypeError, ValueError, PlatformError):
            raise PlatformError("OUTPUT_CONFIG_CORRUPT", "已保存的输出预算配置损坏，不使用默认值掩盖") from None

    def status(self, run_id):
        row = self.store.get("runs", run_id)
        task = self.store.get("tasks", row["task_id"])
        return {"run_id": run_id, "task_id": row["task_id"], "run_state": row["state"],
                "task_state": task["state"], "workspace": row["workspace"], "steps": row["steps"],
                "provider": row["adapter"], "max_context_chars": self.context.budget(run_id),
                "max_output_tokens": self.output_budget(run_id),
                "control": self.control(run_id),
                "execution": self.execution(run_id), "max_steps": row["max_steps"],
                "elapsed": row["elapsed"], "max_seconds": row["max_seconds"],
                "context_rebuilds": self.store.db.execute("SELECT count(*) FROM events WHERE run_id=? AND type='context.rebuilt'", (run_id,)).fetchone()[0],
                "real_model_verified": row["adapter"] == "deepseek" and row["state"] == "completed"}
