import json
import subprocess
import sys
import unittest
from pathlib import Path

import test_harness as support
from agent_platform.contracts import PlatformError, Turn, canonical
from agent_platform.workspace import git, manifest
from agent_platform.snapshots import SnapshotService
from agent_platform.storage import Store
from agent_platform.runtime import Harness
from agent_platform import tools


class FileEditTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def call(self, run, before="return a - b", after="return a + b", key="edit", path="calculator.py", fault=None):
        return self.harness._tool(self.store.get("runs", run), {"id": key, "function": {
            "name": "file_edit", "arguments": canonical({"path": path, "before": before, "after": after})}}, fault)

    def test_unique_edit_and_repeated_call_are_idempotent(self):
        run = self.harness.start(self.task(), "fake")
        result = self.call(run)
        self.assertEqual(result["patched"], "calculator.py")
        after = manifest(Path(self.store.get("runs", run)["workspace"]))
        self.assertEqual(self.call(run), result)
        self.assertEqual(manifest(Path(self.store.get("runs", run)["workspace"])), after)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM operations").fetchone()[0], 1)
        with self.assertRaisesRegex(PlatformError, "参数发生变化"):
            self.call(run, after="return 0")

    def test_missing_or_ambiguous_match_fails_without_writes(self):
        run = self.harness.start(self.task(), "fake")
        before = manifest(Path(self.store.get("runs", run)["workspace"]))
        for index, text in enumerate(("not present", "a")):
            result = self.call(run, before=text, after="replacement", key=str(index))
            self.assertFalse(result["ok"])
            self.assertEqual(result["code"], "EDIT_CONFLICT")
        self.assertEqual(manifest(Path(self.store.get("runs", run)["workspace"])), before)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM operations WHERE status='failed'").fetchone()[0], 2)

    def test_edit_preserves_untouched_bytes_and_line_endings(self):
        original = b"# untouched\r\n\r\ndef add(a, b):\r\n    return a - b\r\n# tail\n"
        (self.repo / "calculator.py").write_bytes(original)
        git(self.repo, "add", "calculator.py")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-m", "mixed newline fixture")
        run = self.harness.start(self.task(), "fake")
        self.call(run, before="def add(a, b):\n    return a - b", after="def add(a, b):\n    return a + b")
        path = Path(self.store.get("runs", run)["workspace"]) / "calculator.py"
        self.assertEqual(path.read_bytes(), original.replace(b"return a - b", b"return a + b"))

    def test_empty_pattern_and_unauthorized_path_rejected(self):
        run = self.harness.start(self.task(), "fake")
        for kwargs in ({"before": ""}, {"path": "test_calculator.py"}, {"path": "../outside"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(PlatformError):
                self.call(run, **kwargs)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM operations").fetchone()[0], 0)

    def test_overlapping_matches_are_ambiguous(self):
        path = self.repo / "calculator.py"
        path.write_text("# aaa\n", encoding="utf-8")
        with self.assertRaisesRegex(PlatformError, "恰好匹配一处"):
            tools.prepare_edit(self.repo, {"path": "calculator.py", "before": "aa", "after": "b"})
        self.assertEqual(path.read_text(), "# aaa\n")

    def test_deletion_and_unicode_leave_other_bytes_unchanged(self):
        path = self.repo / "calculator.py"
        original = "# 中文前缀\r\n# 删除这行\r\ndef add(a, b):\n    return a - b\n"
        path.write_bytes(original.encode("utf-8"))
        prepared = tools.prepare_edit(self.repo, {"path": "calculator.py", "before": "# 删除这行\n", "after": ""})
        self.assertEqual(prepared["after"].encode("utf-8"), original.replace("# 删除这行\r\n", "").encode("utf-8"))

    def crash(self, run, fault):
        call = {"id": "crash-edit", "function": {"name": "file_edit", "arguments": canonical(
            {"path": "calculator.py", "before": "return a - b", "after": "return a + b"})}}
        message = {"role": "assistant", "content": None, "tool_calls": [call]}
        code = ("from pathlib import Path; from types import SimpleNamespace; "
                "from agent_platform.storage import Store; from agent_platform.runtime import Harness; "
                "from agent_platform.contracts import Turn; "
                f"store=Store(Path({str(self.store.root)!r})); "
                f"adapter=SimpleNamespace(complete=lambda *args: Turn({message!r})); "
                f"Harness(store).execute({run!r}, adapter, fault={fault!r})")
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=support.ROOT,
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 86, result.stderr)

    def test_crash_before_and_after_edit_resume_without_duplicate_write(self):
        for fault in ("before_patch", "after_patch"):
            with self.subTest(fault=fault):
                run = self.harness.start(self.task(request=fault), "fake")
                self.crash(run, fault)
                plan = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='tool.edit.prepared'", (run,)).fetchone()
                self.assertIsNotNone(plan)
                class Finish:
                    def complete(self, *args):
                        return Turn({"role": "assistant", "content": "done"})
                status = self.harness.execute(run, Finish())
                self.assertEqual(status["run_state"], "completed")
                rows = self.store.db.execute("SELECT status,result FROM operations WHERE run_id=? AND name='file_edit'", (run,)).fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["status"], "succeeded")
                if fault == "after_patch":
                    self.assertTrue(json.loads(rows[0]["result"])["reconciled"])

    def test_external_change_after_edit_stops_recovery(self):
        run = self.harness.start(self.task(), "fake")
        self.crash(run, "after_patch")
        path = Path(self.store.get("runs", run)["workspace"]) / "calculator.py"
        path.write_text("user content", encoding="utf-8")
        with self.assertRaisesRegex(PlatformError, "前后快照"):
            self.harness.execute(run, None)
        self.assertEqual(path.read_text(), "user content")

    def test_corrupt_edit_plan_is_not_used(self):
        run = self.harness.start(self.task(), "fake")
        self.crash(run, "before_patch")
        row = self.store.db.execute("SELECT id,payload FROM events WHERE run_id=? AND type='tool.edit.prepared'", (run,)).fetchone()
        plan = json.loads(row["payload"])
        plan["after_sha256"] = "0" * 64
        self.store.db.execute("DROP TRIGGER immutable_events_update")
        self.store.db.execute("UPDATE events SET payload=? WHERE id=?", (canonical(plan), row["id"]))
        before = manifest(Path(self.store.get("runs", run)["workspace"]))
        with self.assertRaisesRegex(PlatformError, "编辑计划"):
            self.harness.execute(run, None)
        self.assertEqual(manifest(Path(self.store.get("runs", run)["workspace"])), before)

    def test_snapshot_retains_pending_edit_plan_and_resumes(self):
        run = self.harness.start(self.task(), "fake")
        self.crash(run, "after_patch")
        snapshot = self.root / "edit-snapshot"
        SnapshotService(self.store).create(snapshot)
        target = self.root / "edit-restored"
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            class Finish:
                def complete(self, *args):
                    return Turn({"role": "assistant", "content": "done"})
            status = Harness(restored).execute(run, Finish())
            self.assertEqual(status["run_state"], "completed")
            self.assertEqual(restored.db.execute("SELECT count(*) FROM operations WHERE name='file_edit'").fetchone()[0], 1)
        finally:
            restored.close()
