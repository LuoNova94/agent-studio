import json
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_harness as support
from agent_platform.cli import fixture
from agent_platform.context import ContextEngine, input_size, validate_budget, validate_closed_groups
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError, canonical, digest
from agent_platform.models import ScriptedAdapter


class ContextTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    cli = support.HarnessTest.cli
    task = support.HarnessTest.task

    def pressure_run(self):
        repo = self.root / "pressure"
        fixture(repo, context_pressure=True)
        project = self.store.project(repo)
        agent = self.store.create_agent(project, BACKEND_EXAMPLE, "pressure-agent")
        task = self.harness.create_task(project, agent, "Fix add; preserve tests",
                                        [sys.executable, "-B", "-m", "unittest"], "pressure-task", ["calculator.py"])
        return self.harness.start(task, "fake", max_context_chars=6000)

    def test_rebuild_limits_actual_inputs_and_preserves_calls(self):
        run = self.pressure_run()
        seen = []

        class CheckingAdapter:
            def complete(inner, messages, tools):
                self.assertLessEqual(input_size(messages), 6000)
                validate_closed_groups(messages)
                seen.append(messages)
                return ScriptedAdapter().complete(messages, tools)

        result = self.harness.execute(run, CheckingAdapter())
        self.assertEqual(result["run_state"], "completed")
        self.assertGreater(result["context_rebuilds"], 0)
        self.assertEqual(result["steps"], 5)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM operations WHERE run_id=? AND name='file_patch'", (run,)).fetchone()[0], 1)
        rows = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='context.rebuilt'", (run,)).fetchall()
        for row in rows:
            event = json.loads(row[0])
            self.assertEqual(digest(event["source_transcript"]), event["source_hash"])
            self.assertGreater(event["before_chars"], event["after_chars"])
            self.assertLessEqual(event["after_chars"], 6000)
        summaries = [json.loads(m["content"]) for messages in seen for m in messages if m["role"] == "user" and '"context_checkpoint":1' in m["content"]]
        self.assertTrue(summaries)
        task = self.store.get("tasks", result["task_id"])
        self.assertEqual(summaries[-1]["approved_revision_id"], task["revision_id"])
        for summary in summaries:
            fact = summary["latest_test"]
            if fact:
                operation = self.store.get("operations", fact["operation_id"])
                self.assertEqual(fact["snapshot_hash"], digest(json.loads(operation["pre_manifest"])))

    def test_multiple_rebuilds_then_disconnect_preserve_authorization(self):
        from agent_platform.contracts import PlatformError
        run = self.pressure_run()
        original_task = dict(self.store.get("tasks", self.store.get("runs", run)["task_id"]))
        owner = self
        class DisconnectAfterRebuild:
            def complete(self, messages, tools):
                validate_closed_groups(messages)
                count = owner.store.db.execute("SELECT count(*) FROM events WHERE run_id=? AND type='context.rebuilt'", (run,)).fetchone()[0]
                if count >= 2:
                    raise PlatformError("PROVIDER_ERROR", "disconnect after repeated rebuild")
                return ScriptedAdapter().complete(messages, tools)
        with self.assertRaisesRegex(PlatformError, "repeated rebuild"):
            self.harness.execute(run, DisconnectAfterRebuild())
        before = dict(self.store.get("runs", run))
        operation_ids = [row[0] for row in self.store.db.execute("SELECT id FROM operations WHERE run_id=?", (run,))]
        result = self.harness.execute(run, ScriptedAdapter())
        self.assertEqual(result["run_id"], run)
        self.assertEqual(result["run_state"], "completed")
        self.assertGreaterEqual(result["steps"], before["steps"])
        task = self.store.get("tasks", before["task_id"])
        for field in ("goal", "write_paths", "test_argv", "agent_id", "revision_id"):
            self.assertEqual(task[field], original_task[field])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM operations WHERE run_id=? AND name='file_patch'", (run,)).fetchone()[0], 1)
        for operation_id in operation_ids:
            self.assertIsNotNone(self.store.db.execute("SELECT id FROM operations WHERE id=? AND run_id=?", (operation_id, run)).fetchone())

    def test_rebuild_keeps_two_recent_file_results_when_both_fit(self):
        run = self.harness.start(self.task(), "fake", max_context_chars=24000)
        row = self.store.get("runs", run)
        base = self.harness._messages(row)
        messages = list(base)
        for call_id, content in (("old", "obsolete-" * 2000), ("file-a", "source-a-" * 600), ("file-b", "source-b-" * 600)):
            messages.extend([{"role": "assistant", "content": None, "tool_calls": [
                {"id": call_id, "function": {"name": "file_read", "arguments": canonical({"path": call_id + '.py'})}}]},
                {"role": "tool", "tool_call_id": call_id, "content": content}])
        rebuilt, changed = ContextEngine(self.store).prepare(row, messages, base)
        self.assertTrue(changed)
        self.assertLessEqual(input_size(rebuilt), 24000)
        validate_closed_groups(rebuilt)
        retained = {m["tool_call_id"] for m in rebuilt if m["role"] == "tool"}
        self.assertEqual(retained, {"file-a", "file-b"})

    def test_crash_after_rebuild_resumes_same_operations(self):
        result = self.cli("demo", "--directory", str(self.root / "crash-context"),
                          "--context-pressure", "--max-context-chars", "6000", "--crash", "after_context_rebuild")
        self.assertEqual(result.returncode, 86, result.stderr)
        run = json.loads(result.stdout.splitlines()[0])["run_id"]
        resumed = self.cli("resume", "--run", run)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        status = json.loads(resumed.stdout)
        self.assertEqual(status["run_state"], "completed")
        self.assertEqual(status["max_context_chars"], 6000)
        self.assertGreaterEqual(status["context_rebuilds"], 1)
        calls = self.store.db.execute("SELECT call_id FROM operations WHERE run_id=? AND call_id LIKE 'fixture-%'", (run,)).fetchall()
        self.assertEqual(sorted(r[0] for r in calls), ["fixture-0", "fixture-1", "fixture-2", "fixture-3"])

    def test_large_original_result_can_be_read_in_pages(self):
        run = self.pressure_run()
        self.harness.execute(run, ScriptedAdapter())
        context = ContextEngine(self.store)
        history = context.history(run, 0, 1)
        self.assertEqual(len(history["operations"]), 1)
        self.assertEqual(history["next_offset"], 1)
        key = history["operations"][0]["operation_id"]
        offset = 0
        pieces = []
        while offset is not None:
            result = context.read_result(run, key, offset, 2000)
            self.assertLessEqual(len(result["content_fragment"]), 2000)
            pieces.append(result["content_fragment"])
            offset = result["next_offset"]
        original = self.store.get("operations", key)["result"]
        self.assertEqual("".join(pieces), original)
        self.assertEqual(result["result_hash"], digest(json.loads(original)))

    def test_retrieval_is_available_only_to_own_run(self):
        run = self.pressure_run()
        self.harness.execute(run, ScriptedAdapter())
        key = ContextEngine(self.store).history(run, 0, 1)["operations"][0]["operation_id"]
        other = self.harness.start(self.task(), "fake")
        with self.assertRaisesRegex(PlatformError, "不属于当前 Run"):
            ContextEngine(self.store).read_result(other, key, 0, 100)

    def test_retrieval_tools_use_durable_tool_protocol(self):
        run = self.pressure_run()
        # Pause after first successful tool without making the test result unknown.
        class PausingAdapter:
            def complete(inner, messages, tools):
                if any(m["role"] == "tool" for m in messages) or any('"context_checkpoint":1' in (m.get("content") or "") for m in messages):
                    raise PlatformError("PAUSE_FOR_TEST", "pause")
                return ScriptedAdapter().complete(messages, tools)
        with self.assertRaises(PlatformError):
            self.harness.execute(run, PausingAdapter())
        row = self.store.get("runs", run)
        history = self.harness._tool(row, {"id": "history", "function": {"name": "tool_history", "arguments": '{"offset":0,"limit":1}'}}, None)
        key = history["operations"][0]["operation_id"]
        data = self.harness._tool(self.store.get("runs", run), {"id": "read-result", "function": {
            "name": "tool_result_read", "arguments": canonical({"operation_id": key, "offset": 0, "limit": 2000})}}, None)
        self.assertEqual(data["operation_id"], key)
        self.assertIsNotNone(data["next_offset"])

    def test_pending_group_is_not_compacted(self):
        run = self.harness.start(self.task(), "fake", max_context_chars=6000)
        row = self.store.get("runs", run)
        messages = self.harness._messages(row) + [{"role": "assistant", "content": "x" * 10000,
            "tool_calls": [{"id": "pending", "function": {"name": "file_read", "arguments": "{}"}}]}]
        with self.assertRaisesRegex(PlatformError, "尚未结束"):
            ContextEngine(self.store).prepare(row, messages, self.harness._messages(row))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM events WHERE type='context.rebuilt'").fetchone()[0], 0)

    def test_mandatory_task_is_not_silently_truncated(self):
        task = self.harness.create_task(self.project, self.agent, "must-preserve-" * 700,
                                        [sys.executable, "-B", "-m", "unittest"], "long", ["calculator.py"])
        run = self.harness.start(task, "fake", max_context_chars=6000)
        with self.assertRaisesRegex(PlatformError, "不截断硬约束"):
            self.harness.execute(run, ScriptedAdapter())
        self.assertEqual(self.harness.status(run)["run_state"], "paused")
        self.assertEqual(self.store.get("tasks", task)["goal"], "must-preserve-" * 700)

    def test_existing_run_without_context_event_uses_default(self):
        original = self.store.event
        def legacy_event(run, kind, payload):
            if kind != "context.configured":
                return original(run, kind, payload)
        with patch.object(self.store, "event", side_effect=legacy_event):
            run = self.harness.start(self.task(), "fake")
        self.assertEqual(ContextEngine(self.store).budget(run), 100000)
        self.assertEqual(self.harness.execute(run, ScriptedAdapter())["run_state"], "completed")

    def test_user_can_increase_budget_without_resetting_run(self):
        task = self.harness.create_task(self.project, self.agent, "required-" * 900,
                                        [sys.executable, "-B", "-m", "unittest"], "oversized", ["calculator.py"])
        run = self.harness.start(task, "fake", max_context_chars=6000)
        with self.assertRaises(PlatformError):
            self.harness.execute(run, ScriptedAdapter())
        before = self.harness.status(run)
        result = self.cli("context-budget", "--run", run, "--max-context-chars", "20000")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["max_context_chars"], 20000)
        self.assertEqual(self.harness.status(run)["steps"], before["steps"])
        self.assertEqual(self.harness.execute(run, ScriptedAdapter())["run_state"], "completed")

    def test_completed_run_budget_cannot_change(self):
        run = self.pressure_run()
        self.harness.execute(run, ScriptedAdapter())
        with self.assertRaises(PlatformError):
            self.harness.configure_context(run, 12000)

    def test_invalid_budgets_and_pagination_rejected(self):
        from agent_platform.tools import validate
        for budget in (True, 3999, 1000001, "6000"):
            with self.assertRaises(PlatformError):
                validate_budget(budget)
        for values in ({"offset": -1, "limit": 1}, {"offset": 0, "limit": 21}, {"offset": True, "limit": 1}):
            with self.assertRaises(PlatformError):
                validate("tool_history", values)


if __name__ == "__main__":
    unittest.main()
