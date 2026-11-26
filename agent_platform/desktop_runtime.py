"""Project-scoped task and run commands exposed to trusted desktop Main."""

import json
import sys

from .application import ApplicationService, page
from .contracts import PlatformError, digest
from .runtime import Harness, task_lock, project_lock
from .settings import ModelSettings
from .context import DEFAULT_CONTEXT_CHARS
from .models import DEFAULT_MAX_OUTPUT_TOKENS
from .request_schema import RUN_EVENT_DATA


VISIBLE_EVENTS = frozenset(RUN_EVENT_DATA)


def test_summary(value):
    result = {key: value[key] for key in ("exit_code", "timed_out", "interrupted", "processes_stopped", "truncated", "code", "outcome") if key in value}
    if isinstance(value.get("output"), str):
        result["output"] = value["output"][:2000]
        result["output_clipped"] = len(value["output"]) > 2000
    return result


class DesktopRuntime:
    def __init__(self, store):
        self.store = store
        self.harness = Harness(store)
        self.app = ApplicationService(store)

    def _run(self, project_id, run_id):
        run = self.store.get("runs", run_id)
        if self.store.get("tasks", run["task_id"])["project_id"] != project_id:
            raise PlatformError("FORBIDDEN", "运行不属于当前项目")
        return run

    def create_task(self, project_id, agent_id, goal, test_argv, write_paths, request_id):
        return {"task_id": self.harness.create_task(project_id, agent_id, goal, test_argv, request_id, write_paths)}

    def defaults(self, project_id):
        self.store.get("projects", project_id)
        return {"test_argv": [sys.executable, "-B", "-m", "unittest"], "budget": {
            "max_steps": 12, "max_seconds": 180, "max_context_chars": DEFAULT_CONTEXT_CHARS,
            "max_output_tokens": DEFAULT_MAX_OUTPUT_TOKENS}}

    def start(self, project_id, task_id, model_version, request_id, budget=None):
        task = self.store.get("tasks", task_id)
        if task["project_id"] != project_id:
            raise PlatformError("FORBIDDEN", "任务不属于当前项目")
        budget = {} if budget is None else budget
        if not isinstance(budget, dict) or set(budget) - {"max_steps", "max_seconds", "max_context_chars", "max_output_tokens"}:
            raise PlatformError("VALIDATION_ERROR", "运行预算字段无效")
        config = ModelSettings(self.store).snapshot(project_id, model_version)
        run = self.harness.start(task_id, "deepseek", model_config=config, request_id=request_id, **budget)
        self.harness.queue_execution(run, "execute-" + digest({"request_id": request_id}))
        return self.status(project_id, run)

    def task_decision(self, project_id, task_id, action, expected_version, request_id):
        if action not in {"retry", "cancel"} or type(expected_version) is not int or expected_version < 1:
            raise PlatformError("VALIDATION_ERROR", "任务决策或版本无效")
        task = self.store.get("tasks", task_id)
        if task["project_id"] != project_id:
            raise PlatformError("FORBIDDEN", "任务不属于当前项目")
        value = {"command": "task.decision", "task_id": task_id, "action": action, "expected_version": expected_version}
        with project_lock(self.store, project_id), task_lock(self.store, task_id), self.store.transaction():
            if self.store.receipt(request_id, value):
                return {"task_id": task_id}
            task = self.store.get("tasks", task_id)
            if task["version"] != expected_version:
                raise PlatformError("VERSION_CONFLICT", "任务已经改变，请刷新后再决定")
            if self.store.db.execute("SELECT 1 FROM runs WHERE task_id=? AND state IN ('created','running','recovering','paused')", (task_id,)).fetchone():
                raise PlatformError("RUN_BUSY", "先停止原运行并核对未知结果，再决定任务是否重试或取消")
            if self.store.db.execute("SELECT 1 FROM deliveries d JOIN runs r ON r.id=d.run_id WHERE r.task_id=? AND d.status IN ('prepared','executing')", (task_id,)).fetchone():
                raise PlatformError("PROJECT_BUSY", "先核对尚未结束的提交或集成")
            if action == "retry":
                if task["state"] not in {"paused", "blocked", "failed", "verifying"} or self.store.get("agents", task["agent_id"])["status"] != "active":
                    raise PlatformError("INVALID_TRANSITION", "需要已停止且负责人仍活动的任务，才能明确批准新尝试")
                self.store.transition(task_id, "ready", "user approved a new attempt with existing scope")
            else:
                if task["state"] not in {"ready", "paused", "blocked", "failed", "verifying"}:
                    raise PlatformError("INVALID_TRANSITION", "当前任务不能取消")
                self.store.transition(task_id, "cancelled", "user cancelled business task")
            self.store.remember(request_id, value, task_id)
            return {"task_id": task_id}

    def resume(self, project_id, run_id, request_id):
        self._run(project_id, run_id)
        self.harness.queue_execution(run_id, request_id)
        return self.status(project_id, run_id)

    def status(self, project_id, run_id):
        self._run(project_id, run_id)
        result = self.harness.status(run_id)
        config = self.harness.model_config(run_id)
        result["model_version"] = config["version"] if config else None
        return result

    def config(self, project_id, run_id):
        self._run(project_id, run_id)
        return self.harness.model_config(run_id)  # Private Main-to-vault lookup, never returned by Preload.

    def control(self, project_id, run_id, action, request_id):
        self._run(project_id, run_id)
        self.harness.request_control(run_id, action, request_id)
        return self.status(project_id, run_id)

    def settle(self, project_id, run_id, reason="WORKER_STOPPED"):
        self._run(project_id, run_id)
        self.harness.settle(run_id, reason)
        return self.status(project_id, run_id)

    def bind_model(self, project_id, run_id, model_version, request_id):
        initial = self._run(project_id, run_id)
        config = ModelSettings(self.store).snapshot(project_id, model_version)
        value = {"command": "run.bind_model", "run_id": run_id, "model_config": config}
        with task_lock(self.store, initial["task_id"]), self.store.transaction():
            if self.store.receipt(request_id, value):
                return self.status(project_id, run_id)
            run = self._run(project_id, run_id)
            if run["state"] not in {"created", "paused"} or run["adapter"] != "deepseek" or self.harness.model_config(run_id) is not None:
                raise PlatformError("INVALID_TRANSITION", "只能为安全边界上尚未固定模型的旧 DeepSeek 运行绑定配置")
            self.harness._verify_checkpoint(run_id)
            self.store.event(run_id, "model.configured", config)
            self.store.event(run_id, "model.binding.approved", {"source": "user", "model_version": model_version})
            self.store.remember(request_id, value, run_id)
            self.store.checkpoint(run_id)
            return self.status(project_id, run_id)

    def recovery(self, project_id, run_id):
        self._run(project_id, run_id)
        return self.harness.inspect_recovery(run_id)

    def resolve_test(self, project_id, run_id, operation_id, expected_workspace_hash, processes_stopped, reason, request_id):
        self._run(project_id, run_id)
        return self.harness.resolve_test(run_id, operation_id, expected_workspace_hash,
            processes_stopped=processes_stopped, reason=reason, request_id=request_id)

    def events(self, project_id, run_id, after=0, limit=30):
        self._run(project_id, run_id)
        page(after, limit)
        kinds = sorted(VISIBLE_EVENTS)
        rows = self.store.db.execute("SELECT * FROM events WHERE run_id=? AND sequence>? AND type IN (" +
            ",".join("?" for _ in kinds) + ") ORDER BY sequence LIMIT ?", (run_id, after, *kinds, limit + 1)).fetchall()
        events = []
        for row in rows[:limit]:
            payload = self.store.load_json(run_id, row["payload"])
            data = {key: payload[key] for key in ("code", "name", "action", "operation_id", "status", "request_id", "execution_id", "task_state") if key in payload}
            if isinstance(payload.get("message"), str):
                data["message"] = payload["message"][:1000]
            if row["type"] == "tool.completed":
                data["result"] = test_summary(payload["result"])
            elif row["type"] == "model.turn.completed":
                content = payload.get("message", {}).get("content")
                data["text"] = content[:4000] if isinstance(content, str) else ""
                usage = payload.get("usage") or {}
                data["usage"] = {key: value for key, value in usage.items() if type(value) is int and value >= 0}
            elif row["type"] == "verification.completed":
                data["test"] = test_summary(payload["test"])
                data["integration"] = payload["integration"]
            events.append({"sequence": row["sequence"], "type": row["type"], "created_at": row["created_at"], "data": data})
        return {"events": events, "has_more": len(rows) > limit, "next_after": events[-1]["sequence"] if events else after}
