"""User-reviewed Git effects with durable, content-addressed execution intents."""

import contextlib
import hashlib
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

from .contracts import PlatformError, canonical, digest, text
from .runtime import Harness, project_lock, task_lock
from .storage import now, uid
from .workspace import git, manifest, permitted, run_tests
from .native import test_process


def git_data(repo, *args, content=None, index=None, merge=False):
    env = dict(os.environ)
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        if content is not None:
            if args[0] != "hash-object" or args[-1] != "--stdin":
                raise PlatformError("VALIDATION_ERROR", "Git 输入只用于确定的提交对象")
            source = Path(directory) / "commit"
            source.write_bytes(content)
            args = (*args[:-1], str(source))
        try:
            with test_process(["git", "-c", "core.hooksPath=" + os.devnull, "-c", "core.autocrlf=false",
                               "-C", str(repo), *args], env=env, stdout=output, stderr=errors) as process:
                process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            raise PlatformError("GIT_TIMEOUT", "Git 操作超时，所属进程树已停止") from None
        output.seek(0); errors.seek(0)
        if process.returncode:
            if merge and process.returncode == 1:
                raise PlatformError("INTEGRATION_CONFLICT", output.read(4000).decode("utf-8", errors="replace"))
            raise PlatformError("GIT_ERROR", errors.read(8000).decode("utf-8", errors="replace")[:2000])
        data = output.read(64_000_001)
        if len(data) > 64_000_000:
            raise PlatformError("GIT_OUTPUT_LIMIT", "Git 输出超过上限")
        return data


class DeliveryService:
    def __init__(self, store, *, stop_check=None):
        self.store = store
        self.harness = Harness(store)
        self.stop_check = stop_check

    def _check_stop(self):
        if self.stop_check and self.stop_check():
            raise PlatformError("RUN_PAUSED", "交付进程已停止；保留提交、工作区与核对记录")

    @contextlib.contextmanager
    def _locks(self, run_id):
        run = self.store.get("runs", run_id)
        task = self.store.get("tasks", run["task_id"])
        with project_lock(self.store, task["project_id"]), task_lock(self.store, task["id"]):
            self._check_stop()
            if self.store.db.execute("SELECT 1 FROM deliveries WHERE project_id=? AND run_id<>? AND kind='integrate' AND status IN ('prepared','executing')",
                                     (task["project_id"], run_id)).fetchone():
                raise PlatformError("PROJECT_BUSY", "项目仍有其他任务的集成需要核对")
            pending = self.store.db.execute(
                "SELECT 1 FROM operations o JOIN runs r ON r.id=o.run_id JOIN tasks t ON t.id=r.task_id "
                "WHERE t.project_id=? AND o.name='integration_test' AND o.status IN ('prepared','executing','unknown')",
                (task["project_id"],)).fetchone()
            if pending:
                raise PlatformError("UNKNOWN_TOOL_OUTCOME", "集成测试曾中断，请先 recovery-inspect 并人工核对测试进程树")
            yield

    def _binding(self, run):
        from .run_identity import require_run_binding
        try:
            return require_run_binding(self.store, run)
        except PlatformError as error:
            if error.code == 'RUN_BINDING_CHANGED':
                raise PlatformError('APPROVAL_STALE', '任务负责人、批准范围或依赖事实已改变，请重新审阅新尝试') from error
            raise

    def _scope(self, run):
        self._binding(run)
        task = self.store.get("tasks", run["task_id"])
        profile = self.store.db.execute("SELECT data FROM profiles WHERE agent_id=? AND version=?",
                                       (task["agent_id"], run["profile_version"])).fetchone()
        scope = {"task_id": task["id"], "task_version": task["version"], "revision_id": task["revision_id"],
                "goal": task["goal"], "write_paths": json.loads(task["write_paths"]),
                "test_argv": json.loads(task["test_argv"]), "profile_version": run["profile_version"],
                "profile_hash": digest(json.loads(profile[0]))}
        binding = self.harness.policies.binding(task['project_id'], task['agent_id'])
        if binding['project_version'] or binding['agent_version']:
            scope['policy_hash'] = digest(binding)
        return scope

    def _candidate(self, run_id):
        run = self.store.get("runs", run_id)
        self._binding(run)
        task = self.store.get("tasks", run["task_id"])
        if run["state"] != "completed" or task["state"] != "verifying":
            raise PlatformError("INVALID_TRANSITION", "只能审阅已完成独立复验、等待集成的候选代码")
        self.harness._verify_checkpoint(run_id)
        self.harness._assert_workspace(run)
        if self.store.db.execute("SELECT 1 FROM operations WHERE run_id=? AND status IN ('prepared','executing','unknown')", (run_id,)).fetchone():
            raise PlatformError("UNKNOWN_TOOL_OUTCOME", "候选仍有未核对的工具操作")
        evidence = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='verification.completed' ORDER BY sequence DESC LIMIT 1",
                                         (run_id,)).fetchone()
        if evidence is None:
            raise PlatformError("VERIFICATION_REQUIRED", "候选缺少独立复验记录")
        evidence = self.store.load_json(run_id, evidence[0])
        current = json.loads(run["expected_manifest"])
        if (evidence["snapshot"]["files"] != current["files"] or evidence["test"]["exit_code"] != 0 or
                evidence["test"]["timed_out"]):
            raise PlatformError("VERIFICATION_REQUIRED", "复验证据不属于当前候选文件")
        return run, task, current

    def _commit_review(self, run_id):
        run, task, current = self._candidate(run_id)
        self.harness.policies.delivery(run, 'candidate_commit')
        if current["head"] != run["base_head"]:
            raise PlatformError("INVALID_TRANSITION", "候选已经提交；请审阅集成，不重复创建提交")
        workspace = Path(run["workspace"])
        if git(workspace, "write-tree") != git(workspace, "rev-parse", "HEAD^{tree}"):
            raise PlatformError("INDEX_DRIFT", "任务工作区存在外部暂存内容，保留并停止提交")
        first = self.store.db.execute("SELECT data,hash FROM checkpoints WHERE run_id=? ORDER BY sequence LIMIT 1", (run_id,)).fetchone()
        baseline = self.store.load_json(run_id, first["data"])
        if digest(baseline) != first["hash"]:
            raise PlatformError("CHECKPOINT_CORRUPT", "初始文件清单损坏，无法证明提交范围")
        before = json.loads(baseline["expected_manifest"])["files"]
        changed = sorted(path for path in set(before) | set(current["files"]) if before.get(path) != current["files"].get(path))
        if not changed or not set(changed).issubset(json.loads(task["write_paths"])):
            raise PlatformError("FORBIDDEN", "提交必须包含修改且全部位于用户批准的文件清单")
        for path in changed:
            permitted(workspace, path)
        with tempfile.TemporaryDirectory() as directory:
            index = Path(directory) / "index"
            git_data(workspace, "read-tree", run["base_head"], index=index)
            git_data(workspace, "--literal-pathspecs", "add", "--", *changed, index=index)
            tree = git_data(workspace, "write-tree", index=index).decode().strip()
        for path in changed:
            if path in current["files"]:
                blob = git_data(workspace, "cat-file", "blob", f"{tree}:{path}")
                if hashlib.sha256(blob).hexdigest() != current["files"][path]["sha256"]:
                    raise PlatformError("GIT_TRANSFORM", "Git 过滤器改变了被复验的文件，不能沿用旧证据")
        review = {"version": 1, "action": "candidate.commit", "run_id": run_id, "scope": self._scope(run),
                  "manifest": current, "tree": tree, "changed_files": changed,
                  "diff": git(workspace, "diff", "--no-ext-diff", "--no-textconv", run["base_head"], tree)}
        return {**review, "hash": digest(review)}

    def review_commit(self, run_id):
        with self._locks(run_id):
            return self._commit_review(run_id)

    def _load(self, key):
        row = self.store.db.execute("SELECT * FROM deliveries WHERE id=?", (key,)).fetchone()
        if row is None:
            raise PlatformError("NOT_FOUND", "找不到提交或集成记录")
        try:
            args = self.store.load_json(row['run_id'], row["args"])
            intents = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='delivery.intent' AND json_extract(payload,'$.delivery_id')=?",
                                           (row["run_id"], key)).fetchall()
            task = self.store.get("tasks", self.store.get("runs", row["run_id"])["task_id"])
            if (len(intents) != 1 or digest(args) != row["args_hash"] or
                    self.store.load_json(row['run_id'], intents[0][0]) != {"delivery_id": key, "kind": row["kind"], "args_hash": row["args_hash"]} or
                    row["project_id"] != task["project_id"]):
                raise ValueError()
            if row["status"] == "completed":
                completed = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='delivery.completed' AND json_extract(payload,'$.delivery_id')=?",
                                                  (row["run_id"], key)).fetchall()
                if len(completed) != 1 or self.store.load_json(row['run_id'], completed[0][0])["result"] != self.store.load_json(row['run_id'], row["result"]):
                    raise ValueError()
            return row, args
        except (KeyError, TypeError, ValueError):
            raise PlatformError("DELIVERY_CORRUPT", "提交/集成记录与执行意图不一致") from None

    def _intent(self, run, kind, args, request_id, request, key):
        with self.store.transaction():
            previous = self.store.receipt(request_id, request)
            if previous:
                return previous
            if self.store.db.execute("SELECT 1 FROM deliveries WHERE run_id=? AND kind=? AND status IN ('prepared','executing')", (run["id"], kind)).fetchone():
                raise PlatformError("DELIVERY_PENDING", "已有未核对的执行意图，请恢复原提交/集成")
            project = self.store.get("tasks", run["task_id"])["project_id"]
            self.store.db.execute("INSERT INTO deliveries VALUES(?,?,?,?,'prepared',?,?,NULL,?)",
                                  (key, run["id"], project, kind, self.store.save_json(run['id'], args, 'delivery-intent'), digest(args), now()))
            self.store.event(run["id"], "delivery.intent", {"delivery_id": key, "kind": kind, "args_hash": digest(args)})
            self.store.event(run["id"], "delivery.approved", {"delivery_id": key, "review_hash": args["review"]["hash"], "source": "user"})
            if kind == "integrate":
                self.store.transition(run["task_id"], "integration", "user approved exact integration review")
            self.store.remember(request_id, request, key)
            self.store.checkpoint(run["id"])
        return key

    def _commit_object(self, repo, tree, parents, key):
        identity = f"Agent Platform <agent-platform@localhost> {int(time.time())} +0000"
        content = (f"tree {tree}\n" + "".join(f"parent {parent}\n" for parent in parents) +
                   f"author {identity}\ncommitter {identity}\n\nAgent Platform task delivery\n\nOperation-Id: {key}\n")
        commit = git_data(repo, "hash-object", "-t", "commit", "--stdin", content=content.encode()).decode().strip()
        return commit, content

    def commit(self, run_id, review_hash, request_id, *, fault=None):
        request_id = text(request_id, "request_id", 200)
        request = {"command": "candidate.commit", "run_id": run_id, "review_hash": review_hash}
        with self._locks(run_id):
            previous = self.store.receipt(request_id, request)
            if previous:
                return self._commit_pending(previous, fault)
            review = self._commit_review(run_id)
            if review_hash != review["hash"]:
                raise PlatformError("APPROVAL_STALE", "候选代码、身份或授权已改变，请重新审阅")
            run = self.store.get("runs", run_id)
            self._check_stop()
            key = uid()
            commit, content = self._commit_object(Path(run["workspace"]), review["tree"], [review["manifest"]["head"]], key)
            key = self._intent(run, "commit", {"review": review, "commit": commit, "content": content}, request_id, request, key)
            return self._commit_pending(key, fault)

    def _commit_pending(self, key, fault=None):
        row, args = self._load(key)
        if row["kind"] != "commit" or row["status"] == "blocked":
            raise PlatformError("INVALID_TRANSITION", "该执行意图不能作为候选提交恢复")
        if row["status"] == "completed":
            return self.store.load_json(row['run_id'], row["result"])
        run = self.store.get("runs", row["run_id"])
        self.harness._verify_checkpoint(run["id"])
        if self._scope(run) != args["review"]["scope"]:
            raise PlatformError("APPROVAL_STALE", "提交权限、身份或任务版本已改变")
        workspace = Path(run["workspace"])
        actual = manifest(workspace)
        before = args["review"]["manifest"]
        after = {**before, "head": args["commit"]}
        if actual not in (before, after):
            raise PlatformError("WORKSPACE_DRIFT", "提交恢复发现文件或 HEAD 变化，保留现有内容")
        index = git(workspace, "write-tree")
        if index not in {git(workspace, "rev-parse", before["head"] + "^{tree}"), args["review"]["tree"]}:
            raise PlatformError("INDEX_DRIFT", "提交恢复发现外部暂存修改")
        with self.store.transaction():
            self.store.db.execute("UPDATE deliveries SET status='executing' WHERE id=?", (key,))
        if fault == "before_commit":
            os._exit(86)
        self._check_stop()
        observed = git_data(workspace, "hash-object", "-t", "commit", "-w", "--stdin", content=args["content"].encode()).decode().strip()
        if observed != args["commit"]:
            raise PlatformError("DELIVERY_CORRUPT", "提交对象与执行意图不符")
        reconciled = actual == after
        if not reconciled:
            self._check_stop()
            git(workspace, "update-ref", "HEAD", args["commit"], before["head"])
        self._check_stop()
        git(workspace, "read-tree", args["commit"])
        if fault == "after_commit":
            os._exit(86)
        if manifest(workspace) != after:
            raise PlatformError("WORKSPACE_DRIFT", "提交完成后文件状态发生变化")
        result = {"delivery_id": key, "run_id": run["id"], "commit": args["commit"],
                  "tree": args["review"]["tree"], "reconciled": reconciled}
        with self.store.transaction():
            self.store.db.execute("UPDATE runs SET expected_manifest=? WHERE id=?", (canonical(after), run["id"]))
            self._complete(row, result)
        return result

    def _complete(self, row, result):
        self.store.db.execute("UPDATE deliveries SET status='completed',result=? WHERE id=?", (self.store.save_json(row['run_id'], result, 'delivery-result'), row["id"]))
        self.store.event(row["run_id"], "delivery.completed", {"delivery_id": row["id"], "result": result})
        self.store.checkpoint(row["run_id"])

    def _target(self, repo, branch, *, recovering=False):
        branch = text(branch, "target_branch", 200)
        ref = "refs/heads/" + branch
        git(repo, "check-ref-format", ref)
        head = git(repo, "rev-parse", "--verify", ref + "^{commit}")
        workspace = None
        records = git_data(repo, "worktree", "list", "--porcelain", "-z").decode("utf-8").split("\0\0")
        for record in records:
            fields = dict(field.split(" ", 1) for field in record.split("\0") if " " in field)
            if fields.get("branch") == ref:
                workspace = Path(fields["worktree"]).resolve()
        if not recovering and workspace is not None and git(workspace, "status", "--porcelain", "--untracked-files=all"):
            raise PlatformError("TARGET_DIRTY", "目标工作区存在用户修改；不自动暂存、清理或覆盖")
        return {"branch": branch, "ref": ref, "head": head, "workspace": str(workspace) if workspace else None,
                "manifest": manifest(workspace) if workspace else None}

    def _test_tree(self, run, repo, tree_commit, key, phase, tree=None, expected_files=None, fault=None):
        self._check_stop()
        workspace = self.store.root / "integration-checks" / key
        if workspace.exists() and tree is not None:
            raise PlatformError("WORKSPACE_DRIFT", "集成预览目录已存在，保留已有内容")
        if not workspace.exists():
            workspace.parent.mkdir(exist_ok=True)
            git(repo, "worktree", "add", "--detach", str(workspace), tree_commit)
        if tree is not None:
            git(workspace, "read-tree", "--reset", "-u", tree)
        before = manifest(workspace)
        if expected_files is not None and (before["head"] != tree_commit or before["files"] != expected_files):
            raise PlatformError("WORKSPACE_DRIFT", "集成复验工作区与批准的组合提交不一致，保留现场")
        operation = uid()
        args = {"workspace": workspace.relative_to(self.store.root).as_posix(), "phase": phase,
                "test_argv": self._scope(run)["test_argv"]}
        checksum = digest({"name": "integration_test", "args": args})
        with self.store.transaction():
            self.store.db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?,'prepared',?,NULL)",
                (operation, run["id"], "integration-test-" + operation, "integration_test", canonical(args),
                 checksum, run["epoch"], canonical(before)))
            self.store.event(run["id"], "tool.requested", {"operation_id": operation, "name": "integration_test",
                "call_id": "integration-test-" + operation, "args_hash": checksum, "pre_manifest_hash": digest(before)})
            self.store.checkpoint(run["id"])
        with self.store.transaction():
            self.store.db.execute("UPDATE operations SET status='executing' WHERE id=?", (operation,))
        result = run_tests(workspace, args["test_argv"], stop_check=self._check_stop)
        if fault == "after_integration_test":
            os._exit(86)
        if manifest(workspace) != before:
            raise PlatformError("WORKSPACE_DRIFT", "集成测试修改了被测源文件，保留现场并停止")
        with self.store.transaction():
            self.harness._finish_operation(self.store.get("operations", operation), result)
        if result.get("interrupted"):
            raise PlatformError("RUN_PAUSED", "交付测试已中断，进程树已停止；未记录为通过")
        self._check_stop()
        return {"operation_id": operation, "snapshot": before, "result": result}

    def review_integration(self, run_id, target_branch):
        from .integration_queue import require_turn
        with self._locks(run_id):
            require_turn(self.store, run_id, target_branch)
            run, task, current = self._candidate(run_id)
            self.harness.policies.delivery(run, 'workspace_integrate')
            commits = self.store.db.execute("SELECT id FROM deliveries WHERE run_id=? AND kind='commit' AND status='completed'", (run_id,)).fetchall()
            if len(commits) != 1:
                raise PlatformError("COMMIT_REQUIRED", "先审阅并提交当前候选")
            _, committed = self._load(commits[0][0])
            if committed["commit"] != current["head"]:
                raise PlatformError("WORKSPACE_DRIFT", "当前 HEAD 不属于已核对的候选提交")
            repo = Path(self.store.get("projects", task["project_id"])["repo_path"])
            target = self._target(repo, target_branch)
            try:
                merged = git_data(repo, "merge-tree", "--write-tree", "--name-only", target["head"], current["head"], merge=True)
            except PlatformError as exc:
                if exc.code == "INTEGRATION_CONFLICT":
                    with self.store.transaction():
                        self.store.event(run_id, "integration.conflict", {"candidate_commit": current["head"],
                            "target": target, "details": str(exc), "action": "rework"})
                        self.store.transition(task["id"], "ready", "integration conflict; original candidate retained for rework")
                raise
            tree = merged.decode("utf-8").splitlines()[0]
            key = uid()
            checked = self._test_tree(run, repo, target["head"], key, "integration-preview", tree=tree)
            if checked["result"]["exit_code"] != 0 or checked["result"]["timed_out"]:
                with self.store.transaction():
                    self.store.event(run_id, "integration.preview.failed", checked)
                    self.store.transition(task["id"], "ready", "combined candidate failed tests; rework required")
                raise PlatformError("VERIFICATION_FAILED", "组合代码测试未通过，保留候选并进入返工")
            if self._target(repo, target_branch) != target:
                raise PlatformError("APPROVAL_STALE", "审阅测试期间目标分支已改变，请重新审阅")
            review = {"version": 1, "review_id": key, "action": "workspace.integrate", "run_id": run_id,
                      "scope": self._scope(run), "candidate_commit": current["head"], "candidate_manifest": current,
                      "target": target, "tree": tree, "test": checked["result"], "evidence": checked,
                      "diff": git(repo, "diff", "--no-ext-diff", "--no-textconv", target["head"], tree)}
            review["hash"] = digest(review)
            with self.store.transaction():
                self.store.event(run_id, "integration.reviewed", review)
            return review

    def _integration_review(self, run_id, checksum):
        row = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='integration.reviewed' AND json_extract(payload,'$.hash')=? ORDER BY sequence DESC LIMIT 1",
                                    (run_id, checksum)).fetchone()
        if row is None:
            raise PlatformError("APPROVAL_STALE", "找不到属于当前 Run 的集成审阅")
        review = self.store.load_json(run_id, row[0])
        body = {key: value for key, value in review.items() if key != "hash"}
        if digest(body) != checksum:
            raise PlatformError("DELIVERY_CORRUPT", "集成审阅内容校验失败")
        return review

    def integrate(self, run_id, review_hash, request_id, *, fault=None):
        from .integration_queue import require_turn
        request_id = text(request_id, "request_id", 200)
        request = {"command": "workspace.integrate", "run_id": run_id, "review_hash": review_hash}
        with self._locks(run_id):
            previous = self.store.receipt(request_id, request)
            if previous:
                return self._integrate_pending(previous, fault)
            review = self._integration_review(run_id, review_hash)
            require_turn(self.store, run_id, review['target']['branch'])
            run, task, current = self._candidate(run_id)
            self.harness.policies.delivery(run, 'workspace_integrate')
            repo = Path(self.store.get("projects", task["project_id"])["repo_path"])
            if (self._scope(run) != review["scope"] or current != review["candidate_manifest"] or
                    self._target(repo, review["target"]["branch"]) != review["target"]):
                raise PlatformError("APPROVAL_STALE", "目标分支、候选或权限已改变，请重新审阅")
            key = uid()
            parents = [review["target"]["head"], review["candidate_commit"]]
            self._check_stop()
            commit, content = self._commit_object(repo, review["tree"], parents, key)
            key = self._intent(run, "integrate", {"review": review, "commit": commit, "content": content,
                "parents": parents}, request_id, request, key)
            return self._integrate_pending(key, fault)

    def _integrate_pending(self, key, fault=None):
        row, args = self._load(key)
        if row["kind"] != "integrate" or row["status"] == "blocked":
            raise PlatformError("INVALID_TRANSITION", "该集成已进入返工或类型不匹配")
        if row["status"] == "completed":
            return self.store.load_json(row['run_id'], row["result"])
        from .integration_queue import require_turn
        require_turn(self.store, row['run_id'], args['review']['target']['branch'])
        run = self.store.get("runs", row["run_id"])
        task = self.store.get("tasks", run["task_id"])
        self.harness._verify_checkpoint(run["id"])
        self.harness._assert_workspace(run)
        review = args["review"]
        expected_scope = {**review["scope"], "task_version": review["scope"]["task_version"] + 1}
        if self._scope(run) != expected_scope or task["state"] != "integration":
            raise PlatformError("APPROVAL_STALE", "集成任务或权限版本已改变")
        repo = Path(self.store.get("projects", task["project_id"])["repo_path"])
        target = self._target(repo, review["target"]["branch"], recovering=True)
        published = target["head"] == args["commit"]
        if not published and target != review["target"]:
            raise PlatformError("APPROVAL_STALE", "集成目标已改变；保留原执行意图，不自动重放")
        if published:
            if target["workspace"] != review["target"]["workspace"]:
                raise PlatformError("WORKSPACE_DRIFT", "集成目标工作区发生变化")
        expected_target_files = None
        if target["workspace"]:
            tracked = set(git_data(repo, "ls-tree", "-r", "--name-only", "-z", review["target"]["head"]).decode("utf-8").split("\0"))
            expected_target_files = {path: value for path, value in review["target"]["manifest"]["files"].items() if path not in tracked}
            expected_target_files.update(review["evidence"]["snapshot"]["files"])
            actual_files = target["manifest"]["files"]
            if published and actual_files not in (review["target"]["manifest"]["files"], expected_target_files):
                raise PlatformError("WORKSPACE_DRIFT", "已发布目标包含外部或部分文件变化，停止自动恢复")
            index = git(Path(target["workspace"]), "write-tree")
            if index not in {git(repo, "rev-parse", review["target"]["head"] + "^{tree}"), review["tree"]}:
                raise PlatformError("INDEX_DRIFT", "集成目标存在外部暂存内容")
        with self.store.transaction():
            self.store.db.execute("UPDATE deliveries SET status='executing' WHERE id=?", (key,))
        if fault == "before_integration":
            os._exit(86)
        self._check_stop()
        observed = git_data(repo, "hash-object", "-t", "commit", "-w", "--stdin", content=args["content"].encode()).decode().strip()
        if observed != args["commit"]:
            raise PlatformError("DELIVERY_CORRUPT", "集成提交对象与执行意图不符")
        if not published:
            # Compare-and-swap the exact approved ref; checkout is separately reconciled.
            self._check_stop()
            git(repo, "update-ref", target["ref"], args["commit"], target["head"])
        if fault == "after_target_ref":
            os._exit(86)
        if target["workspace"]:
            self._check_stop()
            target_path = Path(target["workspace"])
            if target["manifest"]["files"] != expected_target_files:
                git(target_path, "read-tree", "-u", "-m", review["target"]["head"], args["commit"])
            else:
                git(target_path, "read-tree", args["commit"])
            if manifest(target_path) != {"head": args["commit"], "files": expected_target_files}:
                raise PlatformError("WORKSPACE_DRIFT", "集成目标文件未达到批准的组合状态")
        if fault == "after_integration":
            os._exit(86)
        checked = self._test_tree(run, repo, args["commit"], key, "post-integration",
                                  expected_files=review["evidence"]["snapshot"]["files"], fault=fault)
        if checked["result"]["exit_code"] != 0 or checked["result"]["timed_out"]:
            with self.store.transaction():
                self.store.db.execute("UPDATE deliveries SET status='blocked',result=? WHERE id=?", (self.store.save_json(run['id'], checked, 'delivery-result'), key))
                self.store.event(run["id"], "integration.postcheck.failed", {"delivery_id": key, **checked})
                self.store.transition(task["id"], "ready", "published integration failed postcheck; repair required; no automatic rollback")
            raise PlatformError("VERIFICATION_FAILED", "集成后复验失败，记录已发布提交并返工；未自动回滚")
        observed_target = self._target(repo, review["target"]["branch"])
        if (observed_target["head"] != args["commit"] or
                (expected_target_files is not None and observed_target["manifest"]["files"] != expected_target_files)):
            raise PlatformError("WORKSPACE_DRIFT", "集成复验期间目标 HEAD 再次变化")
        result = {"delivery_id": key, "run_id": run["id"], "commit": args["commit"], "parents": args["parents"],
                  "target_branch": target["branch"], "test": checked["result"], "evidence": checked,
                  "reconciled": published}
        with self.store.transaction():
            self.store.transition(task["id"], "completed", "exact combined commit integrated and independently retested")
            self._complete(row, result)
        return result

    def resume(self, key):
        row, _ = self._load(key)
        with self._locks(row["run_id"]):
            if row["kind"] == "commit":
                return self._commit_pending(key)
            return self._integrate_pending(key)

    def abandon(self, key, request_id, *, reason, processes_stopped):
        reason = text(reason, "reason", 2000)
        request_id = text(request_id, "request_id", 200)
        if processes_stopped is not True:
            raise PlatformError("VALIDATION_ERROR", "必须确认原提交/集成命令及其子进程已停止")
        request = {"command": "delivery.abandon", "delivery_id": key, "reason": reason, "processes_stopped": True}
        row, _ = self._load(key)
        with self._locks(row["run_id"]):
            previous = self.store.receipt(request_id, request)
            if previous:
                return json.loads(previous)
            row, _ = self._load(key)
            if row["status"] == "completed":
                raise PlatformError("INVALID_TRANSITION", "已完成的提交/集成不能放弃或覆盖其结果")
            run = self.store.get("runs", row["run_id"])
            self.harness._verify_checkpoint(run["id"])
            result = {"delivery_id": key, "status": "blocked", "reason": reason, "processes_stopped": True,
                      "outcome": "not_inferred", "action": "abandoned_without_git_changes"}
            with self.store.transaction():
                self.store.db.execute("UPDATE deliveries SET status='blocked',result=? WHERE id=?", (self.store.save_json(row['run_id'], result, 'delivery-result'), key))
                self.store.event(row["run_id"], "delivery.abandoned", result)
                task = self.store.get("tasks", run["task_id"])
                if task["state"] in {"verifying", "integration"}:
                    self.store.transition(task["id"], "ready", "user abandoned prior delivery; retry retains all original artifacts")
                self.store.remember(request_id, request, canonical(result))
                self.store.checkpoint(row["run_id"])
            return result
