import hashlib
import json
import os
import shutil
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

import test_harness as support
from agent_platform.contracts import PlatformError, canonical, digest
from agent_platform.models import ScriptedAdapter
from agent_platform.runtime import Harness, task_lock
from agent_platform.snapshots import SnapshotService, copy_workspace
from agent_platform.storage import Store
from agent_platform.workspace import git, manifest


class SnapshotTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    cli = support.HarnessTest.cli
    task = support.HarnessTest.task

    def backup(self):
        target = self.root / "snapshot"
        SnapshotService(self.store).create(target)
        return target

    def test_restore_preserves_every_named_branch_for_later_integration(self):
        git(self.repo, "checkout", "-b", "codex/saved-target")
        (self.repo / "notes.txt").write_text("accepted parallel change\n", encoding="utf-8")
        git(self.repo, "add", "notes.txt")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-m", "save target branch")
        target_head = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "fixture-base")
        snapshot = self.backup()
        destination = self.root / "branches-restored"
        SnapshotService.restore(snapshot, destination)
        restored = Store(destination)
        try:
            repo = Path(restored.get("projects", self.project)["repo_path"])
            self.assertEqual(git(repo, "rev-parse", "refs/heads/codex/saved-target"), target_head)
            self.assertEqual(git(repo, "rev-parse", "refs/heads/fixture-base"), git(self.repo, "rev-parse", "HEAD"))
        finally:
            restored.close()

    def test_completed_state_restore_preserves_audit_and_files(self):
        run = self.harness.start(self.task(), "fake")
        status = self.harness.execute(run, ScriptedAdapter())
        old_manifest = manifest(Path(status["workspace"]))
        old_checkpoint = self.store.db.execute("SELECT * FROM checkpoints WHERE run_id=? ORDER BY sequence LIMIT 1", (run,)).fetchone()
        snapshot = self.backup()
        destination = self.root / "restored"
        SnapshotService.restore(snapshot, destination)
        restored = Store(destination)
        try:
            row = restored.get("runs", run)
            self.assertEqual(manifest(Path(row["workspace"])), old_manifest)
            self.assertEqual(row["state"], "completed")
            earliest = restored.db.execute("SELECT * FROM checkpoints WHERE run_id=? ORDER BY sequence LIMIT 1", (run,)).fetchone()
            self.assertEqual(dict(earliest), dict(old_checkpoint))
            self.assertEqual(restored.db.execute("SELECT count(*) FROM events WHERE type='workspace.relocated'").fetchone()[0], 1)
            Harness(restored)._verify_checkpoint(run)
            with self.assertRaises(PlatformError):
                Harness(restored).execute(run, ScriptedAdapter())
        finally:
            restored.close()

    def test_crash_backup_survives_loss_of_original_and_resumes(self):
        crashed = self.cli("demo", "--directory", str(self.root / "crash-repo"), "--crash", "after_patch")
        self.assertEqual(crashed.returncode, 86, crashed.stderr)
        run = json.loads(crashed.stdout.splitlines()[0])["run_id"]
        snapshot = self.backup()
        self.store.close()
        # Simulated source loss applies only to the test-owned temporary repositories/state.
        shutil.rmtree(self.root / "state")
        # Git objects are read-only on Windows; TemporaryDirectory handles their cleanup.
        self.repo.rename(self.root / "lost-repo")
        (self.root / "crash-repo").rename(self.root / "lost-crash-repo")
        target = self.root / "recovered"
        SnapshotService.restore(snapshot, target)
        shutil.rmtree(snapshot)  # The restored Git data must also survive loss of the package.
        self.store = Store(target)
        self.harness = Harness(self.store)
        status = self.harness.execute(run, ScriptedAdapter())
        self.assertEqual(status["run_state"], "completed")
        self.assertEqual(status["task_state"], "verifying")
        patches = self.store.db.execute("SELECT result FROM operations WHERE run_id=? AND name='file_patch'", (run,)).fetchall()
        self.assertEqual(len(patches), 1)
        self.assertTrue(json.loads(patches[0][0])["reconciled"])

    def test_active_task_lock_rejects_backup(self):
        task = self.task()
        self.harness.start(task, "fake")
        with task_lock(self.store, task):
            with self.assertRaisesRegex(PlatformError, "另一进程"):
                self.backup()
        self.assertFalse((self.root / "snapshot").exists())

    def test_unknown_test_rejects_backup(self):
        run = self.harness.start(self.task(), "fake")
        row = self.store.get("runs", run)
        self.store.db.execute("INSERT INTO operations VALUES('unknown',?,'call','test_run','{}',?,0,'unknown',?,NULL)",
                              (run, digest({"name": "test_run", "args": {}}), row["expected_manifest"]))
        with self.assertRaisesRegex(PlatformError, "结果未知"):
            self.backup()

    def test_existing_destinations_not_overwritten(self):
        snapshot = self.backup()
        old = (snapshot / "manifest.json").read_bytes()
        with self.assertRaises(PlatformError):
            SnapshotService(self.store).create(snapshot)
        self.assertEqual((snapshot / "manifest.json").read_bytes(), old)
        target = self.root / "existing"
        target.mkdir()
        (target / "user.txt").write_text("keep")
        with self.assertRaises(PlatformError):
            SnapshotService.restore(snapshot, target)
        self.assertEqual((target / "user.txt").read_text(), "keep")

    def test_corrupted_file_rejected_before_restore(self):
        snapshot = self.backup()
        (snapshot / "state.sqlite").write_bytes(b"corrupt")
        target = self.root / "recovered"
        with self.assertRaisesRegex(PlatformError, "内容/权限改变"):
            SnapshotService.restore(snapshot, target)
        self.assertFalse(target.exists())

    def test_invalid_workspace_rolls_back_restored_git_objects(self):
        self.harness.start(self.task(), "fake")
        snapshot = self.backup()
        data = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
        data["runs"][0]["manifest"]["files"] = {}
        raw = canonical(data).encode()
        (snapshot / "manifest.json").write_bytes(raw)
        (snapshot / "manifest.sha256").write_text(hashlib.sha256(raw).hexdigest())
        target = self.root / "invalid-restored"
        with self.assertRaisesRegex(PlatformError, "文件清单"):
            SnapshotService.restore(snapshot, target)
        self.assertFalse(target.exists())

    def test_missing_and_extra_files_rejected(self):
        snapshot = self.backup()
        (snapshot / "extra").write_text("unexpected")
        with self.assertRaises(PlatformError):
            SnapshotService.verify(snapshot)
        (snapshot / "extra").unlink()
        (snapshot / "state.sqlite").unlink()
        with self.assertRaises(PlatformError):
            SnapshotService.verify(snapshot)

    def test_manifest_path_escape_rejected(self):
        snapshot = self.backup()
        data = json.loads((snapshot / "manifest.json").read_text())
        data["inventory"]["../outside"] = {}
        raw = canonical(data).encode()
        (snapshot / "manifest.json").write_bytes(raw)
        (snapshot / "manifest.sha256").write_text(hashlib.sha256(raw).hexdigest())
        with self.assertRaisesRegex(PlatformError, "越界"):
            SnapshotService.verify(snapshot)

    def test_symlink_rejected_without_publishing_partial_backup(self):
        run = self.harness.start(self.task(), "fake")
        workspace = Path(self.store.get("runs", run)["workspace"])
        try:
            (workspace / "escape").symlink_to(self.root, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows 未授予创建符号链接权限")
            raise
        with self.assertRaisesRegex(PlatformError, "符号链接"):
            self.backup()
        self.assertFalse((self.root / "snapshot").exists())

    def test_changes_during_copy_abort(self):
        run = self.harness.start(self.task(), "fake")
        def changing(source, target):
            copy_workspace(source, target)
            (source / "calculator.py").write_text("external change")
        with patch("agent_platform.snapshots.copy_workspace", side_effect=changing):
            with self.assertRaisesRegex(PlatformError, "工作区发生变化"):
                self.backup()
        self.assertFalse((self.root / "snapshot").exists())

    def test_untracked_and_deleted_files_and_modes_restored(self):
        run = self.harness.start(self.task(), "fake")
        workspace = Path(self.store.get("runs", run)["workspace"])
        (workspace / "test_calculator.py").unlink()
        (workspace / "manifest.json").write_text("user file, not snapshot metadata")
        script = workspace / "script.sh"
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
        snapshot = self.backup()
        target = self.root / "restored"
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            new_workspace = Path(restored.get("runs", run)["workspace"])
            self.assertEqual(manifest(new_workspace), manifest(workspace))
            self.assertFalse((new_workspace / "test_calculator.py").exists())
            expected_mode = script.stat().st_mode & 0o777 if os.name == "nt" else 0o755
            self.assertEqual((new_workspace / "script.sh").stat().st_mode & 0o777, expected_mode)
            with self.assertRaisesRegex(PlatformError, "HEAD"):
                Harness(restored).execute(run, ScriptedAdapter())
        finally:
            restored.close()

    def test_app_credentials_not_included(self):
        (self.store.root / ".env").write_text("DEEPSEEK_API_KEY=test-not-a-real-key")
        snapshot = self.backup()
        self.assertFalse((snapshot / ".env").exists())
        self.assertFalse(any(p.name == ".env" for p in snapshot.rglob('*')))

    def test_restore_and_verify_cli_do_not_create_default_state(self):
        snapshot = self.backup()
        target = self.root / "restored-cli"
        unused = self.root / "unused-state"
        result = self.cli("--state", str(unused), "snapshot-verify", "--snapshot", str(snapshot))
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("--state", str(unused), "snapshot-restore", "--snapshot", str(snapshot), "--target", str(target))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((target / "state.sqlite").exists())
        self.assertFalse(unused.exists())


if __name__ == "__main__":
    unittest.main()
