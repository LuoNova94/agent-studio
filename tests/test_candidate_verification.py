import json
import os
from pathlib import Path
import sys
import subprocess
import unittest
from unittest.mock import patch

import test_harness as support
from agent_platform.contracts import PlatformError, Turn, canonical, digest
from agent_platform import verification
from agent_platform.runtime import Harness
from agent_platform.storage import Store
from agent_platform.snapshots import SnapshotService
from agent_platform.workspace import manifest
from agent_platform.workspace import git


class Finished:
    def complete(self, messages, tools):
        return Turn({'role': 'assistant', 'content': '离线验收：请求平台独立复验。'})


class CandidateVerificationTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    cli = support.HarnessTest.cli

    def operation(self, run):
        return self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND args=? ORDER BY rowid DESC",
                                     (run, canonical(verification.ARGUMENTS))).fetchone()

    def crash(self, run, fault):
        program = ('import sys; from pathlib import Path; from agent_platform.storage import Store; from agent_platform.runtime import Harness; '
                   'from agent_platform.contracts import Turn; '
                   'adapter=type("Finished", (), {"complete": lambda *args: Turn({"role":"assistant","content":"done"})})(); '
                   'Harness(Store(Path(sys.argv[1]))).execute(sys.argv[2], adapter, fault=sys.argv[3])')
        result = subprocess.run([sys.executable, '-B', '-c', program, str(self.store.root), run, fault],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 86, result.stderr)

    def test_interruption_never_repeats_unknown_test_and_retry_preserves_old_copy(self):
        for fault in ('before_verification_prepare', 'during_verification_prepare',
                      'before_verification_test', 'after_verification_test'):
            with self.subTest(fault=fault):
                # Each subcase uses a separate task, retaining all operation history.
                self.project = self.store.project(self.repo)
                task = self.harness.create_task(self.project, self.agent, 'interrupt verification',
                    [sys.executable, '-B', '-c', "from pathlib import Path; Path('report.txt').write_text('done')"],
                    fault, ['calculator.py'])
                run = self.harness.start(task, 'fake')
                before = manifest(Path(self.store.get('runs', run)['workspace']))
                self.crash(run, fault)
                old = self.operation(run)
                with self.assertRaises(PlatformError) as error:
                    self.harness.execute(run, Finished())
                self.assertEqual(error.exception.code, 'UNKNOWN_TOOL_OUTCOME')
                self.assertEqual(self.operation(run)['id'], old['id'])
                with self.assertRaises(PlatformError):
                    SnapshotService(self.store).create(self.root / ('blocked-' + fault))
                view = self.harness.inspect_recovery(run)['operations'][0]
                old_copy = verification.current(self.store, old)
                self.harness.resolve_test(run, old['id'], view['workspace_hash'], processes_stopped=True,
                    reason='fixture child has exited', request_id='resolve-' + fault)
                self.assertEqual(self.harness.execute(run, Finished())['run_state'], 'completed')
                self.assertNotEqual(self.operation(run)['id'], old['id'])
                self.assertEqual(verification.current(self.store, old), old_copy)
                self.assertEqual(manifest(Path(self.store.get('runs', run)['workspace'])), before)

    def test_recorded_result_survives_restart_without_running_test_again(self):
        count = self.root / 'count.txt'
        program = "from pathlib import Path; p=Path(%r); p.write_text(p.read_text()+'x' if p.exists() else 'x')" % str(count)
        run, _ = self.candidate([sys.executable, '-B', '-c', program])
        self.crash(run, 'after_verification_recorded')
        self.assertEqual(self.harness.execute(run, Finished())['run_state'], 'completed')
        self.assertEqual(count.read_text(), 'x')

    def test_malformed_missing_duplicate_and_tampered_evidence_are_controlled(self):
        run, _ = self.candidate([sys.executable, '-B', '-c', 'pass'])
        self.harness.execute(run, Finished())
        operation = self.operation(run)
        row = self.store.db.execute("SELECT id,payload FROM events WHERE run_id=? AND type='verification.tested'", (run,)).fetchone()
        # Simulate external database corruption only in this disposable fixture.
        self.store.db.execute('DROP TRIGGER immutable_events_update')
        self.store.db.execute('DROP TRIGGER immutable_events_delete')
        valid = json.loads(row['payload'])
        for bad in ('null', '[]', '{}', canonical({**valid, 'observed': None}),
                    canonical({**valid, 'observed': {'head': json.loads(operation['pre_manifest'])['head']}}),
                    canonical({**valid, 'result_hash': '0' * 64})):
            with self.subTest(payload=bad):
                with self.assertRaises(PlatformError) as error:
                    self.store.db.execute('UPDATE events SET payload=? WHERE id=?', (bad, row['id']))
                    verification.evidence(self.store, operation)
                self.assertEqual(error.exception.code, 'OPERATION_CONFLICT')
        self.store.db.execute('UPDATE events SET payload=? WHERE id=?', (row['payload'], row['id']))
        with self.store.transaction():
            self.store.event(run, 'verification.tested', json.loads(row['payload']))
        with self.assertRaises(PlatformError):
            verification.evidence(self.store, operation)
        self.store.db.execute("DELETE FROM events WHERE run_id=? AND type='verification.tested'", (run,))
        with self.assertRaises(PlatformError):
            verification.evidence(self.store, operation)

    def test_snapshot_restores_candidate_and_durable_verification_evidence(self):
        run, candidate = self.candidate([sys.executable, '-B', '-c', 'pass'])
        self.crash(run, 'after_verification_recorded')
        before = manifest(candidate)
        operation = self.operation(run)
        snapshot = self.root / 'snapshot'
        SnapshotService(self.store).create(snapshot)
        target = self.root / 'restored'
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            self.assertEqual(manifest(Path(restored.get('runs', run)['workspace'])), before)
            self.assertEqual(verification.evidence(restored, restored.get('operations', operation['id'])),
                             verification.evidence(self.store, operation))
            self.assertEqual(Harness(restored).execute(run, Finished())['run_state'], 'completed')
        finally:
            restored.close()

    def test_exact_copy_includes_deletions_untracked_unicode_paths_and_modes(self):
        run, candidate = self.candidate([sys.executable, '-B', '-c', 'pass'])
        (candidate / 'test_calculator.py').unlink()
        extra = candidate / '中文目录' / '新 文件.py'
        extra.parent.mkdir()
        extra.write_text('print("copied")', encoding='utf-8')
        extra.chmod(0o755)
        before = manifest(candidate)
        # Fixture represents additional approved edits already recorded by Harness.
        with self.store.transaction():
            self.store.db.execute('UPDATE runs SET expected_manifest=? WHERE id=?', (canonical(before), run))
            self.store.checkpoint(run)
        self.assertEqual(self.harness.execute(run, Finished())['run_state'], 'completed')
        copied = verification.current(self.store, self.operation(run))
        self.assertEqual(copied, before)

    def test_copy_preserves_directory_to_file_and_file_to_directory_changes(self):
        (self.repo / 'directory' / 'nested').mkdir(parents=True)
        (self.repo / 'directory' / 'nested' / 'old.txt').write_text('old')
        (self.repo / 'old-file').write_text('old')
        git(self.repo, 'add', 'directory', 'old-file')
        git(self.repo, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost',
            'commit', '-m', 'fixture path type changes')
        run, candidate = self.candidate([sys.executable, '-B', '-c', 'pass'])
        (candidate / 'directory' / 'nested' / 'old.txt').unlink()
        (candidate / 'directory' / 'nested').rmdir()
        (candidate / 'directory').rmdir()
        (candidate / 'directory').write_text('now a file')
        (candidate / 'old-file').unlink()
        (candidate / 'old-file').mkdir()
        (candidate / 'old-file' / 'new.txt').write_text('now a directory')
        before = manifest(candidate)
        with self.store.transaction():
            self.store.db.execute('UPDATE runs SET expected_manifest=? WHERE id=?', (canonical(before), run))
            self.store.checkpoint(run)
        self.assertEqual(self.harness.execute(run, Finished())['run_state'], 'completed')
        self.assertEqual(verification.current(self.store, self.operation(run)), before)

    def test_candidate_drift_prevents_manual_resolution_even_with_new_fingerprint(self):
        run, candidate = self.candidate([sys.executable, '-B', '-c', 'pass'])
        self.crash(run, 'before_verification_test')
        with self.assertRaises(PlatformError):
            self.harness.execute(run, Finished())
        operation = self.operation(run)
        (candidate / 'calculator.py').write_text('# external changes', encoding='utf-8')
        fingerprint = self.harness.inspect_recovery(run)['operations'][0]['workspace_hash']
        with self.assertRaises(PlatformError) as error:
            self.harness.resolve_test(run, operation['id'], fingerprint, processes_stopped=True,
                reason='fixture stopped', request_id='drift')
        self.assertEqual(error.exception.code, 'WORKSPACE_DRIFT')
        self.assertEqual((candidate / 'calculator.py').read_text(), '# external changes')

    def test_changed_or_missing_copy_can_only_be_abandoned_with_its_current_hash(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                task = self.harness.create_task(self.project, self.agent, 'preserve interrupted copy',
                    [sys.executable, '-B', '-c', 'pass'], 'copy-' + str(missing), ['calculator.py'])
                run = self.harness.start(task, 'fake')
                self.crash(run, 'before_verification_test')
                with self.assertRaises(PlatformError):
                    self.harness.execute(run, Finished())
                operation = self.operation(run)
                target = verification.workspace(self.store, operation)
                stale = digest(verification.current(self.store, operation))
                (target / 'calculator.py').write_text('external change')
                if missing:
                    # Retain the copy under a new name rather than deleting evidence.
                    archived = target.with_name(target.name + '-retained')
                    self.assertTrue(archived.resolve().is_relative_to(self.store.root))
                    self.assertFalse(archived.exists())
                    target.rename(archived)
                with self.assertRaises(PlatformError):
                    self.harness.resolve_test(run, operation['id'], stale, processes_stopped=True,
                        reason='fixture exited', request_id='stale-' + str(missing))
                current = self.harness.inspect_recovery(run)['operations'][0]['workspace_hash']
                self.harness.resolve_test(run, operation['id'], current, processes_stopped=True,
                    reason='fixture exited; abandon altered copy', request_id='current-' + str(missing))
                self.assertEqual(self.harness.execute(run, Finished())['run_state'], 'completed')
                self.assertNotEqual(self.operation(run)['id'], operation['id'])

    def test_legacy_candidate_directory_result_is_not_reused(self):
        run, _ = self.candidate([sys.executable, '-B', '-c', 'pass'])
        self.harness._tool(self.store.get('runs', run), {'id': 'verification-1',
            'function': {'name': 'test_run', 'arguments': '{}'}}, None)
        self.assertEqual(self.harness.execute(run, Finished())['run_state'], 'completed')
        self.assertEqual(self.operation(run)['call_id'], 'isolated-verification-1')

    def test_existing_verification_directory_is_preserved_and_link_escape_rejected(self):
        run, _ = self.candidate([sys.executable, '-B', '-c', 'pass'])
        self.crash(run, 'before_verification_prepare')
        operation = self.operation(run)
        target = verification.workspace(self.store, operation)
        target.mkdir(parents=True)
        (target / 'keep.txt').write_text('original')
        with self.assertRaises(PlatformError):
            verification.prepare(self.store, self.store.get('runs', run), operation)
        self.assertEqual((target / 'keep.txt').read_text(), 'original')
        # Windows directory junctions exercise the same reparse-point boundary
        # without requiring Developer Mode or symlink privileges.
        outside = self.root / 'outside'
        outside.mkdir()
        link = target.parent / ('a' * 32)
        if os.name == 'nt':
            made = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)], capture_output=True)
            self.assertEqual(made.returncode, 0, made.stderr)
        else:
            link.symlink_to(outside, target_is_directory=True)
        try:
            with self.assertRaises(PlatformError) as error:
                verification.workspace(self.store, {**dict(operation), 'id': 'a' * 32})
            self.assertEqual(error.exception.code, 'FORBIDDEN')
        finally:
            if os.name == 'nt':
                link.rmdir()
            else:
                link.unlink()

    def test_link_restored_by_checkout_is_rejected_before_copying_inputs(self):
        run, _ = self.candidate([sys.executable, '-B', '-c', 'pass'])
        self.crash(run, 'before_verification_prepare')
        operation = self.operation(run)
        target = verification.workspace(self.store, operation)
        outside = self.root / 'checkout-link-target'
        outside.mkdir()
        marker = outside / 'calculator.py'
        marker.write_text('preserve outside file')
        link = target / 'calculator.py'

        def checkout_with_link(repo, *args):
            result = git(repo, *args)
            link.unlink()
            if os.name == 'nt':
                made = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)], capture_output=True)
                self.assertEqual(made.returncode, 0, made.stderr)
            else:
                link.symlink_to(outside, target_is_directory=True)
            return result

        try:
            # Inject a baseline link at the Git checkout boundary, using a real
            # reparse point and real file operations to check external integrity.
            with patch('agent_platform.verification.git', side_effect=checkout_with_link):
                with self.assertRaises(PlatformError) as error:
                    verification.prepare(self.store, self.store.get('runs', run), operation)
            self.assertEqual(error.exception.code, 'FORBIDDEN')
            self.assertEqual(marker.read_text(), 'preserve outside file')
        finally:
            if link.is_dir():
                if os.name == 'nt':
                    link.rmdir()
                else:
                    link.unlink()

    def candidate(self, argv):
        task = self.harness.create_task(self.project, self.agent, 'Verify the exact candidate in a separate worktree',
                                       argv, 'verification-task', ['calculator.py'])
        run = self.harness.start(task, 'fake')
        self.harness._tool(self.store.get('runs', run), {'id': 'approved-fix', 'function': {'name': 'file_patch',
            'arguments': canonical({'path': 'calculator.py', 'before': 'def add(a, b):\n    return a - b\n',
                                     'after': 'def add(a, b):\n    return a + b\n'})}}, None)
        return run, Path(self.store.get('runs', run)['workspace'])

    def test_verification_runs_separately_and_generated_report_does_not_modify_candidate(self):
        location = self.root / 'candidate-location.json'
        program = ("import json,sys; from pathlib import Path; "
                   "candidate=json.loads(Path(sys.argv[1]).read_text()); "
                   "assert str(Path.cwd().resolve()) != candidate; "
                   "from calculator import add; assert add(2,3)==5; "
                   "Path('verification-report.txt').write_text('passed'); print(str(Path.cwd()))")
        run, candidate = self.candidate([sys.executable, '-B', '-c', program, str(location)])
        location.write_text(json.dumps(str(candidate.resolve())), encoding='utf-8')
        before = manifest(candidate)
        result = self.harness.execute(run, Finished())
        self.assertEqual(result['run_state'], 'completed')
        self.assertEqual(result['task_state'], 'verifying')
        self.assertEqual(manifest(candidate), before)
        self.assertFalse((candidate / 'verification-report.txt').exists())
        operation = self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND call_id LIKE 'isolated-verification-%'", (run,)).fetchone()
        self.assertIsNotNone(operation)
        workspace = self.store.root / 'verification-checks' / operation['id']
        self.assertEqual((workspace / 'verification-report.txt').read_text(), 'passed')
        self.assertEqual(json.loads(operation['pre_manifest']), before)

    def test_mutating_verification_inputs_fails_even_with_exit_zero_and_preserves_candidate(self):
        program = "from pathlib import Path; Path('calculator.py').write_text('corrupted by test'); print('exit zero is insufficient')"
        run, candidate = self.candidate([sys.executable, '-B', '-c', program])
        before = manifest(candidate)
        with self.assertRaises(PlatformError) as error:
            self.harness.execute(run, Finished())
        self.assertEqual(error.exception.code, 'VERIFICATION_FAILED')
        self.assertEqual(manifest(candidate), before)
        operation = self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND call_id LIKE 'isolated-verification-%'", (run,)).fetchone()
        result = json.loads(operation['result'])
        self.assertEqual(result['exit_code'], 0)
        self.assertEqual(result['code'], 'VERIFICATION_MUTATED')
        self.assertEqual(operation['status'], 'failed')
        from agent_platform.desktop_runtime import DesktopRuntime
        events = DesktopRuntime(self.store).events(self.project, run, limit=100)['events']
        visible = [event['data']['result'] for event in events if event['type'] == 'tool.completed'
                   and event['data']['operation_id'] == operation['id']]
        self.assertEqual(visible[0]['code'], 'VERIFICATION_MUTATED')
        self.assertFalse(self.store.db.execute("SELECT 1 FROM events WHERE run_id=? AND type='verification.completed'", (run,)).fetchone())

    def test_model_cannot_select_internal_verification_arguments(self):
        run, candidate = self.candidate([sys.executable, '-B', '-c', 'pass'])
        with self.assertRaises(PlatformError) as error:
            self.harness._tool(self.store.get('runs', run), {'id':'forged', 'function':{'name':'test_run',
                'arguments':canonical({'verification':'isolated-v1'})}}, None)
        self.assertEqual(error.exception.code, 'VALIDATION_ERROR')
        self.assertFalse((self.store.root / 'verification-checks').exists())

    def test_model_call_id_collision_cannot_supply_the_independent_verification_result(self):
        run, candidate = self.candidate([sys.executable, '-B', '-c', 'pass'])
        self.harness._tool(self.store.get('runs', run), {'id':'isolated-verification-1',
            'function':{'name':'test_run','arguments':'{}'}}, None)
        with self.assertRaises(PlatformError) as error:
            self.harness.execute(run, Finished())
        self.assertEqual(error.exception.code, 'OPERATION_CONFLICT')
        self.assertEqual(self.harness.status(run)['run_state'], 'paused')
