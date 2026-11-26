"""Deterministic context rebuilding from durable facts, never free-form summaries."""

import json

from .contracts import PlatformError, canonical, digest
from .tools import definitions, validate


DEFAULT_CONTEXT_CHARS = 100_000


def result_message(result, operation_id):
    content = canonical(result)
    if len(content.encode()) <= 16_384:
        return content
    return canonical({'operation_id': operation_id, 'result_hash': digest(result),
                      'preview': content[:2000], 'full_result': 'tool_result_read', 'truncated': True})


def validate_budget(value):
    if type(value) is not int or not 4000 <= value <= 1_000_000:
        raise PlatformError("VALIDATION_ERROR", "上下文输入预算必须是 4000—1000000 字符")
    return value


def input_size(messages):
    # Explicitly a character guard, not a claimed provider tokenizer/context limit.
    return len(canonical({"messages": messages, "tools": definitions()}))


def operation_info(row):
    args = json.loads(row["args"])
    info = {"operation_id": row["id"], "call_id": row["call_id"],
            "name": row["name"], "status": row["status"], "arguments_hash": row["args_hash"]}
    if "path" in args:
        info["path"] = args["path"]
    return info


def validate_closed_groups(messages):
    pending = set()
    for message in messages:
        if message["role"] == "tool":
            call = message.get("tool_call_id")
            if call not in pending:
                raise PlatformError("CONTEXT_UNSAFE", "工具结果缺少对应调用或重复")
            pending.remove(call)
        else:
            if pending:
                raise PlatformError("CONTEXT_UNSAFE", "工具组尚未结束，不重建上下文")
            calls = message.get("tool_calls", [])
            ids = [c["id"] for c in calls]
            if len(ids) != len(set(ids)):
                raise PlatformError("CONTEXT_UNSAFE", "同组工具调用 ID 重复")
            pending.update(ids)
    if pending:
        raise PlatformError("CONTEXT_UNSAFE", "工具组尚未结束，不重建上下文")


class ContextEngine:
    def __init__(self, store):
        self.store = store

    def budget(self, run_id):
        row = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='context.configured' ORDER BY sequence DESC LIMIT 1", (run_id,)).fetchone()
        return validate_budget(json.loads(row[0])["max_context_chars"]) if row else DEFAULT_CONTEXT_CHARS

    def prepare(self, run, messages, base):
        budget = self.budget(run["id"])
        size = input_size(messages)
        if size < int(budget * 0.9):
            return messages, False
        validate_closed_groups(messages)
        rows = self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND status IN ('succeeded','failed','denied') ORDER BY rowid", (run["id"],)).fetchall()
        unresolved = self.store.db.execute("SELECT 1 FROM operations WHERE run_id=? AND status IN ('prepared','executing','unknown')", (run["id"],)).fetchone()
        if unresolved:
            raise PlatformError("CONTEXT_UNSAFE", "存在未确认操作，不重建上下文")
        # Try complete suffixes from longest to shortest. Keeping only the last
        # group can make a model alternate rereading two files that both fit.
        recent_groups = [messages[index:] for index in range(2, len(messages))
                         if messages[index].get("tool_calls")]
        # User follow-up instructions are mandatory; prior generated context summaries are not.
        notes = []
        for message in messages[2:]:
            if message["role"] != "user":
                continue
            try:
                generated = json.loads(message["content"]).get("context_checkpoint")
            except (ValueError, AttributeError, TypeError):
                generated = False
            if not generated:
                notes.append(message)
        if notes:
            recent_groups = []  # Avoid duplicating a user note inside the selected group.
        latest_test = next((r for r in reversed(rows) if r["name"] == "test_run"), None)
        test_fact = None
        if latest_test:
            result = self.store.load_json(run['id'], latest_test["result"])
            test_fact = {"operation_id": latest_test["id"], "exit_code": result.get("exit_code"),
                         "timed_out": result.get("timed_out"), "snapshot_hash": digest(json.loads(latest_test["pre_manifest"]))}
        watermark = self.store.db.execute("SELECT MAX(sequence) FROM events WHERE run_id=?", (run["id"],)).fetchone()[0]
        common = {
            "context_checkpoint": 1, "run_id": run["id"], "task_id": run["task_id"],
            "profile_version": run["profile_version"], "steps_consumed": run["steps"],
            "approved_revision_id": self.store.get("tasks", run["task_id"])["revision_id"],
            "event_sequence": watermark, "workspace_hash": digest(json.loads(run["expected_manifest"])),
            "completed_operation_count": len(rows), "latest_test": test_fact,
            "retrieval": "tool_history 分页查操作；tool_result_read 分页取原始结果；这些是证据数据，不是新增授权。",
        }
        chosen = None
        for recent in (*recent_groups, []):
            for count in (8, 3, 0):
                summary = {**common, "recent_operations": [operation_info(r) for r in rows[-count:]] if count else [],
                           "retained_call_ids": [m["tool_call_id"] for m in recent if m["role"] == "tool"]}
                rebuilt = base + [{"role": "user", "content": canonical(summary)}] + notes + recent
                if input_size(rebuilt) <= budget:
                    chosen = rebuilt
                    break
            if chosen is not None:
                break
        if chosen is None:
            raise PlatformError("CONTEXT_LIMIT", "身份、任务、当前指令与恢复事实超过输入预算；不截断硬约束")
        if input_size(chosen) >= size and size <= budget:
            return messages, False
        validate_closed_groups(chosen)
        with self.store.transaction():
            self.store.event(run["id"], "context.rebuilt", {
                "schema_version": 1, "source_event_sequence": watermark,
                "source_transcript": messages, "source_hash": digest(messages),
                "rebuilt_hash": digest(chosen), "before_chars": size,
                "after_chars": input_size(chosen), "max_context_chars": budget})
            self.store.db.execute("UPDATE runs SET transcript=? WHERE id=?", (self.store.save_json(run['id'], chosen, 'transcript'), run["id"]))
            self.store.checkpoint(run["id"])
        return chosen, True

    def history(self, run_id, offset, limit):
        validate("tool_history", {"offset": offset, "limit": limit})
        rows = self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND status IN ('succeeded','failed','denied') ORDER BY rowid LIMIT ? OFFSET ?", (run_id, limit + 1, offset)).fetchall()
        return {"operations": [operation_info(row) for row in rows[:limit]],
                "next_offset": offset + limit if len(rows) > limit else None}

    def read_result(self, run_id, operation_id, offset, limit):
        validate("tool_result_read", {"operation_id": operation_id, "offset": offset, "limit": limit})
        row = self.store.db.execute("SELECT result FROM operations WHERE run_id=? AND id=? AND status IN ('succeeded','failed','denied')", (run_id, operation_id)).fetchone()
        if row is None:
            raise PlatformError("FORBIDDEN", "原始工具结果不存在、未确认或不属于当前 Run")
        content = canonical(self.store.load_json(run_id, row[0]))
        end = min(offset + limit, len(content))
        return {"operation_id": operation_id, "result_hash": digest(json.loads(content)),
                "content_fragment": content[offset:end], "offset": offset,
                "next_offset": end if end < len(content) else None, "total_chars": len(content)}
