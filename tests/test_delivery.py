import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_harness as support
from agent_platform.contracts import PlatformError
from agent_platform.models import ScriptedAdapter
from agent_platform.workspace import git, manifest
from agent_platform.snapshots import SnapshotService
from agent_platform.storage import Store
from agent_platform.runtime import Harness


class DeliveryTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task
    cli = support.HarnessTest.cli

    def candidate(self):
        from agent_platform.integration import DeliveryService
        run = self.harness.start(self.task(), "fake")
        self.harness.execute(run, ScriptedAdapter())
        return run, DeliveryService(self.store)

    def test_review_and_commit_are_exact_and_idempotent(self):
        run, service = self.candidate()
        source = manifest(self.repo)
        review = service.review_commit(run)
        self.assertIn("return a + b", review["diff"])
        self.assertEqual(review["changed_files"], ["calculator.py"])
        result = service.commit(run, review["hash"], "approved-commit")
        self.assertEqual(service.commit(run, review["hash"], "approved-commit"), result)
        self.assertEqual(manifest(self.repo), source)
        workspace = Path(self.store.get("runs", run)["workspace"])
        self.assertEqual(git(workspace, "rev-parse", "HEAD"), result["commit"])
        self.assertEqual(git(workspace, "status", "--porcelain"), "")
        self.assertEqual(git(workspace, "rev-list", "--count", self.store.get("runs", run)["base_head"] + "..HEAD"), "1")
        self.assertEqual(self.harness.status(run)["task_state"], "verifying")
        self.harness._verify_checkpoint(run)

    def test_changed_candidate_or_staged_index_rejects_review_approval(self):
        run, service = self.candidate()
        review = service.review_commit(run)
        workspace = Path(self.store.get("runs", run)["workspace"])
        (workspace / "calculator.py").write_text("# outside edit\n", encoding="utf-8")
        with self.assertRaises(PlatformError):
            service.commit(run, review["hash"], "stale-commit")
        self.assertEqual(git(workspace, "rev-parse", "HEAD"), self.store.get("runs", run)["base_head"])

    def test_after_commit_crash_reconciles_existing_commit(self):
        run, service = self.candidate()
        review = service.review_commit(run)
        program = """
import sys
from pathlib import Path
from agent_platform.storage import Store
from agent_platform.integration import DeliveryService
s=Store(Path(sys.argv[1]))
DeliveryService(s).commit(sys.argv[2], sys.argv[3], 'crash-commit', fault='after_commit')
"""
        result = subprocess.run([sys.executable, "-B", "-c", program, str(self.store.root), run, review["hash"]],
                                cwd=support.ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 86, result.stderr)
        workspace = Path(self.store.get("runs", run)["workspace"])
        existing = git(workspace, "rev-parse", "HEAD")
        resumed = service.commit(run, review["hash"], "crash-commit")
        self.assertEqual(resumed["commit"], existing)
        self.assertTrue(resumed["reconciled"])
        self.assertEqual(git(workspace, "rev-list", "--count", self.store.get("runs", run)["base_head"] + "..HEAD"), "1")
        self.harness._verify_checkpoint(run)

    def committed(self):
        run, service = self.candidate()
        review = service.review_commit(run)
        result = service.commit(run, review["hash"], "commit-for-integration")
        return run, service, result

    def test_controlled_integration_completes_task_and_retests_combined_commit(self):
        run, service, candidate = self.committed()
        review = service.review_integration(run, "fixture-base")
        self.assertEqual(review["candidate_commit"], candidate["commit"])
        self.assertEqual(review["test"]["exit_code"], 0)
        before = git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), before)
        result = service.integrate(run, review["hash"], "approved-integration")
        self.assertEqual(self.harness.status(run)["task_state"], "completed")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), result["commit"])
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(result["test"]["exit_code"], 0)
        self.assertEqual(result["parents"], [before, candidate["commit"]])
        self.assertEqual(service.integrate(run, review["hash"], "approved-integration"), result)

    def test_target_change_invalidates_approval_and_new_review_merges_compatible_change(self):
        run, service, candidate = self.committed()
        review = service.review_integration(run, "fixture-base")
        (self.repo / "notes.txt").write_text("other accepted change\n", encoding="utf-8")
        git(self.repo, "add", "notes.txt")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-m", "parallel change")
        changed_head = git(self.repo, "rev-parse", "HEAD")
        with self.assertRaises(PlatformError) as error:
            service.integrate(run, review["hash"], "stale-integration")
        self.assertEqual(error.exception.code, "APPROVAL_STALE")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), changed_head)
        fresh = service.review_integration(run, "fixture-base")
        result = service.integrate(run, fresh["hash"], "fresh-integration")
        self.assertEqual(result["parents"], [changed_head, candidate["commit"]])
        self.assertEqual((self.repo / "notes.txt").read_text(), "other accepted change\n")
        self.assertIn("return a + b", (self.repo / "calculator.py").read_text())

    def test_conflict_and_dirty_source_preserve_both_sides(self):
        run, service, candidate = self.committed()
        (self.repo / "calculator.py").write_text("def add(a, b):\n    return 0\n", encoding="utf-8")
        with self.assertRaises(PlatformError) as error:
            service.review_integration(run, "fixture-base")
        self.assertEqual(error.exception.code, "TARGET_DIRTY")
        git(self.repo, "add", "calculator.py")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-m", "conflicting change")
        before = manifest(self.repo)
        with self.assertRaises(PlatformError) as error:
            service.review_integration(run, "fixture-base")
        self.assertEqual(error.exception.code, "INTEGRATION_CONFLICT")
        self.assertEqual(manifest(self.repo), before)
        self.assertEqual(git(Path(self.store.get("runs", run)["workspace"]), "rev-parse", "HEAD"), candidate["commit"])
        self.assertEqual(self.harness.status(run)["task_state"], "ready")
        self.assertIsNotNone(self.store.db.execute("SELECT 1 FROM events WHERE type='integration.conflict'").fetchone())

    def integration_crash(self, fault):
        run, service, candidate = self.committed()
        review = service.review_integration(run, "fixture-base")
        program = """
import sys
from pathlib import Path
from agent_platform.storage import Store
from agent_platform.integration import DeliveryService
s=Store(Path(sys.argv[1]))
DeliveryService(s).integrate(sys.argv[2], sys.argv[3], 'crash-integrate', fault=sys.argv[4])
"""
        result = subprocess.run([sys.executable, "-B", "-c", program, str(self.store.root), run, review["hash"], fault],
                                cwd=support.ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 86, result.stderr)
        self.assertEqual(self.harness.status(run)["task_state"], "integration")
        return run, service, review

    def test_after_target_ref_crash_checks_out_only_proven_before_state(self):
        run, service, review = self.integration_crash("after_target_ref")
        existing = git(self.repo, "rev-parse", "HEAD")
        self.assertIn("return a - b", (self.repo / "calculator.py").read_text())
        result = service.integrate(run, review["hash"], "crash-integrate")
        self.assertEqual(result["commit"], existing)
        self.assertTrue(result["reconciled"])
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(self.harness.status(run)["task_state"], "completed")

    def test_after_integration_crash_keeps_exact_single_merge(self):
        run, service, review = self.integration_crash("after_integration")
        existing = git(self.repo, "rev-parse", "HEAD")
        result = service.integrate(run, review["hash"], "crash-integrate")
        self.assertEqual(result["commit"], existing)
        self.assertTrue(result["reconciled"])
        self.assertEqual(git(self.repo, "rev-list", "--count", "--merges", self.store.get("runs", run)["base_head"] + "..HEAD"), "1")

    def test_interrupted_postcheck_requires_process_confirmation_then_new_evidence(self):
        run, service, review = self.integration_crash("after_integration_test")
        with self.assertRaises(PlatformError) as error:
            service.integrate(run, review["hash"], "crash-integrate")
        self.assertEqual(error.exception.code, "UNKNOWN_TOOL_OUTCOME")
        pending = self.harness.inspect_recovery(run)["operations"]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["tool"], "integration_test")
        resolved = self.harness.resolve_test(run, pending[0]["operation_id"], pending[0]["workspace_hash"],
            processes_stopped=True, reason="故障点位于测试进程树退出之后，已核对", request_id="resolve-integration-test")
        self.assertIsNone(resolved["result"]["exit_code"])
        result = service.integrate(run, review["hash"], "crash-integrate")
        self.assertEqual(result["test"]["exit_code"], 0)
        self.assertNotEqual(result["evidence"]["operation_id"], pending[0]["operation_id"])
        self.assertEqual(self.harness.status(run)["task_state"], "completed")

    def test_combined_regression_rejected_before_target_update(self):
        run, service, _ = self.committed()
        path = self.repo / "test_calculator.py"
        path.write_text(path.read_text().replace("add(2, 3), 5", "add(2, 3), 999"), encoding="utf-8")
        git(self.repo, "add", "test_calculator.py")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-m", "regression fixture")
        before = git(self.repo, "rev-parse", "HEAD")
        with self.assertRaises(PlatformError) as error:
            service.review_integration(run, "fixture-base")
        self.assertEqual(error.exception.code, "VERIFICATION_FAILED")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), before)
        self.assertEqual(self.harness.status(run)["task_state"], "ready")

    def test_cli_review_commit_integration_and_history(self):
        run, _ = self.candidate()
        review = self.cli("candidate-review", "--run", run)
        self.assertEqual(review.returncode, 0, review.stderr)
        committed = self.cli("candidate-commit", "--run", run, "--review-hash", json.loads(review.stdout)["hash"], "--request-id", "cli-commit")
        self.assertEqual(committed.returncode, 0, committed.stderr)
        review = self.cli("integration-review", "--run", run, "--target-branch", "fixture-base")
        self.assertEqual(review.returncode, 0, review.stderr)
        integrated = self.cli("integrate", "--run", run, "--review-hash", json.loads(review.stdout)["hash"], "--request-id", "cli-integrate")
        self.assertEqual(integrated.returncode, 0, integrated.stderr)
        history = self.cli("deliveries", "--run", run)
        self.assertEqual([row["status"] for row in json.loads(history.stdout)], ["completed", "completed"])

    def test_external_staged_change_is_preserved(self):
        run, service = self.candidate()
        workspace = Path(self.store.get("runs", run)["workspace"])
        git(workspace, "add", "calculator.py")
        index = git(workspace, "write-tree")
        with self.assertRaises(PlatformError) as error:
            service.review_commit(run)
        self.assertEqual(error.exception.code, "INDEX_DRIFT")
        self.assertEqual(git(workspace, "write-tree"), index)

    def test_ignored_user_file_survives_publishing(self):
        run, service, _ = self.committed()
        git(self.repo, "config", "core.excludesfile", str(self.root / "excludes"))
        (self.root / "excludes").write_text("local-settings.txt\n", encoding="utf-8")
        settings = self.repo / "local-settings.txt"
        settings.write_text("user settings\n", encoding="utf-8")
        review = service.review_integration(run, "fixture-base")
        service.integrate(run, review["hash"], "preserve-ignored")
        self.assertEqual(settings.read_text(), "user settings\n")
        self.assertEqual(self.harness.status(run)["task_state"], "completed")

    def test_changed_permissions_invalidate_integration_approval(self):
        run, service, _ = self.committed()
        review = service.review_integration(run, "fixture-base")
        self.store.db.execute("UPDATE tasks SET write_paths='[\"test_calculator.py\"]',version=version+1 WHERE id=?",
                              (self.store.get("runs", run)["task_id"],))
        before = git(self.repo, "rev-parse", "HEAD")
        with self.assertRaises(PlatformError) as error:
            service.integrate(run, review["hash"], "changed-policy")
        self.assertEqual(error.exception.code, "APPROVAL_STALE")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), before)

    def test_postcheck_failure_never_completes_task_or_silently_rolls_back(self):
        run, service, _ = self.committed()
        review = service.review_integration(run, "fixture-base")
        before = git(self.repo, "rev-parse", "HEAD")
        with patch("agent_platform.integration.run_tests", return_value={"exit_code": 1, "timed_out": False, "output": "postcheck regression"}):
            with self.assertRaises(PlatformError) as error:
                service.integrate(run, review["hash"], "failed-postcheck")
        self.assertEqual(error.exception.code, "VERIFICATION_FAILED")
        self.assertNotEqual(git(self.repo, "rev-parse", "HEAD"), before)
        self.assertEqual(self.harness.status(run)["task_state"], "ready")
        row = self.store.db.execute("SELECT status FROM deliveries WHERE kind='integrate'").fetchone()
        self.assertEqual(row[0], "blocked")

    def test_completed_delivery_survives_snapshot_restore(self):
        run, service, _ = self.committed()
        review = service.review_integration(run, "fixture-base")
        result = service.integrate(run, review["hash"], "snapshot-integration")
        snapshot = self.root / "delivery-snapshot"
        SnapshotService(self.store).create(snapshot)
        target = self.root / "delivery-restored"
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            from agent_platform.integration import DeliveryService
            self.assertEqual(Harness(restored).status(run)["task_state"], "completed")
            self.assertEqual(DeliveryService(restored).resume(result["delivery_id"]), result)
            self.assertEqual(restored.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        finally:
            restored.close()

    def test_stale_pending_approval_can_be_abandoned_without_overwriting_target(self):
        run, service, review = self.integration_crash("before_integration")
        (self.repo / "notes.txt").write_text("parallel accepted work\n", encoding="utf-8")
        git(self.repo, "add", "notes.txt")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-m", "new head")
        before = manifest(self.repo)
        with self.assertRaises(PlatformError) as error:
            service.integrate(run, review["hash"], "crash-integrate")
        self.assertEqual(error.exception.code, "APPROVAL_STALE")
        key = self.store.db.execute("SELECT id FROM deliveries WHERE run_id=? AND kind='integrate'", (run,)).fetchone()[0]
        result = service.abandon(key, "abandon-stale", reason="已核对执行者停止，按新目标重新执行", processes_stopped=True)
        self.assertEqual(service.abandon(key, "abandon-stale", reason="已核对执行者停止，按新目标重新执行", processes_stopped=True), result)
        self.assertEqual(manifest(self.repo), before)
        self.assertEqual(self.harness.status(run)["task_state"], "ready")
        with self.assertRaises(PlatformError):
            service.resume(key)
