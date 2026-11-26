import json
import unittest
from unittest.mock import patch

import test_harness as support
from agent_platform.contracts import PlatformError, canonical
from agent_platform.models import ScriptedAdapter
from agent_platform.runtime import Harness
from agent_platform.storage import Store


class OutputBudgetTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    cli = support.HarnessTest.cli
    task = support.HarnessTest.task

    def test_custom_budget_survives_pause_and_reopen(self):
        run = self.harness.start(self.task(), "fake", max_output_tokens=8192)
        owner = self

        class Disconnect:
            max_output_tokens = 2000
            def complete(self, messages, tools):
                owner.assertEqual(self.max_output_tokens, 8192)
                raise PlatformError("PROVIDER_ERROR", "controlled disconnect")

        with self.assertRaisesRegex(PlatformError, "controlled disconnect"):
            self.harness.execute(run, Disconnect())
        before = self.harness.status(run)
        self.assertEqual(before["max_output_tokens"], 8192)
        self.store.close()
        self.store = Store(self.root / "state")
        self.harness = Harness(self.store)

        class Checking:
            max_output_tokens = 2000
            def complete(self, messages, tools):
                owner.assertEqual(self.max_output_tokens, 8192)
                return ScriptedAdapter().complete(messages, tools)

        after = self.harness.execute(run, Checking())
        self.assertEqual(after["run_state"], "completed")
        self.assertEqual(after["max_output_tokens"], 8192)
        self.assertGreaterEqual(after["steps"], before["steps"])

    def test_default_budget_overrides_fresh_adapter_configuration(self):
        run = self.harness.start(self.task(), "fake")
        owner = self
        class Checking:
            max_output_tokens = 8192
            def complete(self, messages, tools):
                owner.assertEqual(self.max_output_tokens, 2000)
                return ScriptedAdapter().complete(messages, tools)
        self.assertEqual(self.harness.execute(run, Checking())["max_output_tokens"], 2000)

    def test_legacy_run_without_output_configuration_uses_default(self):
        original_event = self.store.event
        def legacy_event(run, kind, payload):
            if kind in {"workspace.created", "context.configured", "checkpoint.created"}:
                return original_event(run, kind, payload)
        with patch.object(self.store, "event", side_effect=legacy_event):
            run = self.harness.start(self.task(), "fake")
        self.assertEqual(self.harness.status(run)["max_output_tokens"], 2000)
        self.assertEqual(self.harness.execute(run, ScriptedAdapter())["run_state"], "completed")

    def test_invalid_budget_creates_no_run(self):
        task = self.task()
        for value in (True, 0, 32769, "8192", 1.5):
            with self.subTest(value=value), self.assertRaises(PlatformError):
                self.harness.start(task, "fake", max_output_tokens=value)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM runs").fetchone()[0], 0)

    def test_corrupt_saved_budget_is_not_treated_as_legacy_default(self):
        run = self.harness.start(self.task(), "fake", max_output_tokens=8192)
        row = self.store.db.execute("SELECT id FROM events WHERE run_id=? AND type='output.configured'", (run,)).fetchone()
        self.store.db.execute("DROP TRIGGER immutable_events_update")
        self.store.db.execute("UPDATE events SET payload=? WHERE id=?", (canonical({"max_output_tokens": "broken"}), row["id"]))
        with self.assertRaisesRegex(PlatformError, "输出预算配置"):
            self.harness.status(run)

    def test_demo_cli_forwards_budget_and_status_reports_it(self):
        result = self.cli("demo", "--directory", str(self.root / "budget-demo"), "--max-output-tokens", "8192")
        self.assertEqual(result.returncode, 0, result.stderr)
        status = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(status["max_output_tokens"], 8192)
        self.assertEqual(status["run_state"], "completed")

    def test_run_cli_accepts_output_budget(self):
        from agent_platform.cli import parser
        args = parser().parse_args(["run", "--task", "task", "--max-output-tokens", "4096"])
        self.assertEqual(args.max_output_tokens, 4096)
