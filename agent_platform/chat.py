"""Durable discussion turns. Coding effects remain explicit Harness tasks."""

import contextlib
import json
import sqlite3
import time

from .application import ApplicationService
from .contracts import PlatformError, canonical, digest
from .native import lock_file, unlock_file
from .settings import ModelSettings
from .storage import now, uid


@contextlib.contextmanager
def conversation_lock(store, conversation_id):
    if not store.db.execute("SELECT 1 FROM conversations WHERE id=?", (conversation_id,)).fetchone():
        raise PlatformError("NOT_FOUND", "会话不存在")
    directory = store.root / "locks"
    directory.mkdir(exist_ok=True)
    with (directory / ("conversation-" + conversation_id + ".lock")).open("a+b") as stream:
        try:
            lock_file(stream)
        except BlockingIOError:
            raise PlatformError("CHAT_BUSY", "会话仍在生成回复") from None
        try:
            yield
        finally:
            unlock_file(stream)


class ChatService:
    def __init__(self, store):
        self.store = store
        self.app = ApplicationService(store)

    def _get(self, turn_id, project_id=None):
        row = self.store.db.execute("SELECT * FROM chat_turns WHERE id=?", (turn_id,)).fetchone()
        if row is None:
            raise PlatformError("NOT_FOUND", "回复请求不存在")
        if project_id is not None and row["project_id"] != project_id:
            raise PlatformError("FORBIDDEN", "回复请求不属于当前项目")
        return row

    def _event(self, turn_id, kind, payload):
        sequence = self.store.db.execute("SELECT coalesce(max(sequence),0)+1 FROM chat_events WHERE turn_id=?", (turn_id,)).fetchone()[0]
        self.store.db.execute("INSERT INTO chat_events VALUES(?,?,?,?,?,?)", (uid(), turn_id, sequence, kind, canonical(payload), now()))

    def status(self, project_id, turn_id):
        row = self._get(turn_id, project_id)
        result = {key: row[key] for key in ("id", "project_id", "conversation_id", "user_message_id", "reply_message_id",
                  "state", "attempts", "max_attempts", "elapsed", "max_seconds", "stop_requested", "created_at", "updated_at")}
        result["model_version"] = json.loads(row["model_config"])["version"]
        latest = self.store.db.execute("SELECT type,payload FROM chat_events WHERE turn_id=? ORDER BY sequence DESC LIMIT 1", (turn_id,)).fetchone()
        result["last_event"] = {"type": latest["type"], "payload": json.loads(latest["payload"])} if latest else None
        return result

    def latest(self, project_id, conversation_id):
        self.app._conversation(project_id, conversation_id)
        row = self.store.db.execute("SELECT id FROM chat_turns WHERE conversation_id=? ORDER BY created_at DESC,id DESC LIMIT 1", (conversation_id,)).fetchone()
        return self.status(project_id, row[0]) if row else None

    def prepare(self, project_id, message_id, request_id):
        value = {"command": "chat.prepare", "project_id": project_id, "message_id": message_id}
        with self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return self.status(project_id, previous)
            message = self.store.db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
            if message is None or message["project_id"] != project_id or message["sender"] != "user" or message["task_id"] is not None:
                raise PlatformError("FORBIDDEN", "只能回复当前项目的用户讨论消息")
            existing = self.store.db.execute("SELECT id FROM chat_turns WHERE user_message_id=?", (message_id,)).fetchone()
            if existing:
                self.store.remember(request_id, value, existing[0])
                return self.status(project_id, existing[0])
            conversation = self.app._conversation(project_id, message["conversation_id"])
            agent = self.app.agent(project_id, conversation["agent_id"])
            if agent["status"] != "active":
                raise PlatformError("INVALID_TRANSITION", "已归档 Agent 不能生成回复")
            if self.store.db.execute("SELECT 1 FROM chat_turns WHERE conversation_id=? AND state IN ('queued','running','paused')", (conversation["id"],)).fetchone():
                raise PlatformError("CHAT_BUSY", "先继续或取消本会话尚未结束的回复")
            if self.store.db.execute("SELECT 1 FROM messages WHERE conversation_id=? AND sequence>?", (conversation["id"], message["sequence"])).fetchone():
                raise PlatformError("INVALID_TRANSITION", "请回复会话中的最新消息")
            config = ModelSettings(self.store).snapshot(project_id)
            system = {"role": "system", "content": "你是用户配置的研发协作者。当前是需求讨论，没有工具和文件访问权限。"
                      "仅依据对话提供建议，不声称已读取仓库、修改代码或运行测试。开发执行需要另建明确授权的任务。身份：" + canonical(agent["profile"])}
            rows = self.store.db.execute("SELECT id,sender,content FROM messages WHERE conversation_id=? AND sequence<=? ORDER BY sequence DESC LIMIT 300", (conversation["id"], message["sequence"])).fetchall()
            retained = []
            size = len(canonical([system]))
            for row in rows:
                item = {"role": row["sender"], "content": row["content"]}
                length = len(canonical(item))
                if size + length > 24000:
                    break
                retained.append(row)
                size += length
            retained.reverse()
            # Drop a leading orphan assistant after trimming old context.
            while retained and retained[0]["sender"] != "user":
                retained.pop(0)
            if not retained or retained[-1]["id"] != message_id:
                raise PlatformError("CONTEXT_BUDGET_EXCEEDED", "本次消息与身份配置超过对话预算")
            input_value = {"messages": [system] + [{"role": row["sender"], "content": row["content"]} for row in retained],
                           "message_ids": [row["id"] for row in retained], "profile_version": agent["version"], "model_config": config}
            turn_id = uid()
            self.store.db.execute("INSERT INTO chat_turns(id,project_id,conversation_id,agent_id,user_message_id,profile_version,model_config,input,input_hash,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,'queued',?,?)",
                (turn_id, project_id, conversation["id"], agent["id"], message_id, agent["version"], canonical(config), canonical(input_value), digest(input_value), now(), now()))
            self._event(turn_id, "chat.prepared", {"input_hash": digest(input_value), "retained_message_ids": input_value["message_ids"], "model_version": config["version"], "profile_version": agent["version"]})
            self.store.remember(request_id, value, turn_id)
            return self.status(project_id, turn_id)

    def stop(self, project_id, turn_id, action, request_id):
        if action not in {"pause", "cancel"}:
            raise PlatformError("VALIDATION_ERROR", "回复控制无效")
        value = {"command": "chat.stop", "project_id": project_id, "turn_id": turn_id, "action": action}
        with self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return self.status(project_id, turn_id)
            row = self._get(turn_id, project_id)
            if row["state"] not in {"completed", "cancelled"}:
                # A cancel request is never downgraded by a later window-close pause.
                action = "cancel" if row["stop_requested"] == "cancel" else action
                state = row["state"] if row["state"] == "running" else ("cancelled" if action == "cancel" else "paused")
                self.store.db.execute("UPDATE chat_turns SET stop_requested=?,state=?,updated_at=? WHERE id=?", (action, state, now(), turn_id))
                self._event(turn_id, "chat.stop_requested", {"action": action})
            self.store.remember(request_id, value, turn_id)
            return self.status(project_id, turn_id)

    def queue(self, project_id, turn_id, request_id):
        initial = self._get(turn_id, project_id)
        with conversation_lock(self.store, initial["conversation_id"]), self.store.transaction():
            value = {"command": "chat.queue", "project_id": project_id, "turn_id": turn_id}
            previous = self.store.receipt(request_id, value)
            if previous:
                return self.status(project_id, turn_id)
            row = self._get(turn_id, project_id)
            if row["state"] not in {"queued", "paused", "running"} or row["stop_requested"] == "cancel":
                raise PlatformError("INVALID_TRANSITION", "已结束的回复不能重试")
            if row["attempts"] >= row["max_attempts"] or row["elapsed"] >= row["max_seconds"]:
                raise PlatformError("BUDGET_EXCEEDED", "回复重试次数或时间预算已耗尽")
            if row["state"] == "running":
                self._event(turn_id, "chat.worker_lost", {"usage_status": "unknown", "automatic_retry": False})
            self.store.db.execute("UPDATE chat_turns SET state='queued',stop_requested=NULL,updated_at=? WHERE id=?", (now(), turn_id))
            self._event(turn_id, "chat.queued", {})
            self.store.remember(request_id, value, turn_id)
            return self.status(project_id, turn_id)

    def execute(self, turn_id, adapter, *, stop_check=None):
        initial = self._get(turn_id)
        project = initial["project_id"]
        with conversation_lock(self.store, initial["conversation_id"]):
            initial = self._get(turn_id)
            if initial["state"] == "completed":
                return self.status(project, turn_id)
            if initial["state"] != "queued":
                raise PlatformError("INVALID_TRANSITION", "回复需由用户明确排队后执行")
            payload = json.loads(initial["input"])
            config = ModelSettings(self.store).validate_snapshot(project, json.loads(initial["model_config"]))
            if digest(payload) != initial["input_hash"] or payload["model_config"] != config or payload["profile_version"] != initial["profile_version"]:
                raise PlatformError("CHAT_INPUT_CONFLICT", "回复输入快照校验失败")
            if not hasattr(adapter, "model"):
                raise PlatformError("MODEL_CONFIG_CONFLICT", "回复适配器不能使用已保存的模型")
            adapter.model = config["model"]
            allowance = min(30, initial["max_seconds"] - initial["elapsed"])
            if initial["attempts"] >= initial["max_attempts"] or allowance <= 0:
                raise PlatformError("BUDGET_EXCEEDED", "回复预算已耗尽")
            def check():
                row = self._get(turn_id)
                if row["stop_requested"] == "cancel":
                    raise PlatformError("CHAT_CANCELLED", "回复已取消")
                if row["stop_requested"] == "pause" or (stop_check and stop_check()):
                    raise PlatformError("CHAT_PAUSED", "回复已暂停")
            if hasattr(adapter, "cancel_check"):
                adapter.cancel_check = check
            if hasattr(adapter, "timeout"):
                adapter.timeout = allowance
            if hasattr(adapter, "max_output_tokens"):
                adapter.max_output_tokens = 2000
            started = time.monotonic()
            with self.store.transaction():
                check()
                self.store.db.execute("UPDATE chat_turns SET state='running',attempts=attempts+1,elapsed=elapsed+?,updated_at=? WHERE id=?", (allowance, now(), turn_id))
                self._event(turn_id, "chat.attempt_started", {"input_hash": initial["input_hash"], "reserved_seconds": allowance})
            try:
                check()
                turn = adapter.complete(payload["messages"], [])
                check()
                message = turn.message
                if (not isinstance(message, dict) or message.get("role") != "assistant" or message.get("tool_calls") or
                        not isinstance(message.get("content"), str) or not message["content"].strip() or len(message["content"]) > 100000):
                    raise PlatformError("INVALID_CHAT_REPLY", "讨论回复不完整或包含未授权工具调用")
                with self.store.transaction():
                    check()
                    reply = self.store.message(project, initial["conversation_id"], "assistant", message["content"])
                    self.store.db.execute("UPDATE chat_turns SET state='completed',reply_message_id=?,elapsed=?,updated_at=? WHERE id=?",
                                          (reply, initial["elapsed"] + time.monotonic() - started, now(), turn_id))
                    self._event(turn_id, "chat.completed", {"reply_message_id": reply, "usage": turn.usage})
                return self.status(project, turn_id)
            except (PlatformError, OSError, ValueError, sqlite3.Error, KeyboardInterrupt) as error:
                code = error.code if isinstance(error, PlatformError) else "CHAT_INTERRUPTED"
                with self.store.transaction():
                    cancelled = self._get(turn_id)["stop_requested"] == "cancel"
                    self.store.db.execute("UPDATE chat_turns SET state=?,elapsed=?,updated_at=? WHERE id=?",
                        ("cancelled" if cancelled else "paused", initial["elapsed"] + time.monotonic() - started, now(), turn_id))
                    self._event(turn_id, "chat.cancelled" if cancelled else "chat.paused", {"code": code, "usage": None, "usage_status": "unknown"})
                raise

    def settle(self, project_id, turn_id, reason=None):
        if reason not in {None, "CREDENTIAL_MISSING", "CREDENTIAL_UNAVAILABLE", "WORKER_START_FAILED"}:
            raise PlatformError("VALIDATION_ERROR", "回复核对原因无效")
        initial = self._get(turn_id, project_id)
        # The file lock proves there is no surviving writer; a timeout alone is
        # never evidence that a worker stopped. Unknown provider usage stays charged.
        with conversation_lock(self.store, initial["conversation_id"]), self.store.transaction():
            row = self._get(turn_id, project_id)
            if row["state"] == "running":
                state = "cancelled" if row["stop_requested"] == "cancel" else "paused"
                self.store.db.execute("UPDATE chat_turns SET state=?,updated_at=? WHERE id=?", (state, now(), turn_id))
                self._event(turn_id, "chat.worker_lost", {"usage_status": "unknown", "automatic_retry": False})
            elif row["state"] == "queued" and reason is not None:
                self.store.db.execute("UPDATE chat_turns SET state='paused',updated_at=? WHERE id=?", (now(), turn_id))
                self._event(turn_id, "chat.launch_failed", {"code": reason})
            return self.status(project_id, turn_id)
