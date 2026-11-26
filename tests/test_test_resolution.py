import json
import unittest
from pathlib import Path

import test_harness as support
from agent_platform.contracts import PlatformError, digest
from agent_platform.runtime import task_lock
from agent_platform.workspace import manifest


class TestResolutionTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task
    cli = support.HarnessTest.cli

    def interrupted(self):
        result = self.cli('demo', '--directory', str(self.root / 'test-crash'), '--crash', 'after_test')
        self.assertEqual(result.returncode, 86, result.stderr)
        run = json.loads(result.stdout.splitlines()[0])['run_id']
        resumed = self.cli('resume', '--run', run)
        self.assertEqual(resumed.returncode, 2, resumed.stderr)
        self.assertIn('UNKNOWN_TOOL_OUTCOME', resumed.stderr)
        operation = self.store.db.execute("SELECT id FROM operations WHERE run_id=? AND name='test_run'", (run,)).fetchone()[0]
        view = self.harness.inspect_recovery(run)
        self.assertEqual(view['operations'][0]['operation_id'], operation)
        return run, operation, view['workspace_hash']

    def resolve(self, run, operation, fingerprint, **changes):
        kwargs = dict(processes_stopped=True, reason='已核对专用验收进程树退出，原测试结果不作为通过证据',
                      request_id='resolve-once')
        kwargs.update(changes)
        return self.harness.resolve_test(run, operation, fingerprint, **kwargs)

    def test_cli_resolution_keeps_unknown_evidence_and_continues_same_run(self):
        run, operation, fingerprint = self.interrupted()
        result = self.cli('test-resolve', '--run', run, '--operation', operation,
                          '--expected-workspace-hash', fingerprint, '--confirm-processes-stopped',
                          '--reason', '已核对 fixture 进程树停止', '--request-id', 'cli-resolution')
        self.assertEqual(result.returncode, 0, result.stderr)
        record = self.store.get('operations', operation)
        evidence = json.loads(record['result'])
        self.assertEqual(record['status'], 'failed')
        self.assertIsNone(evidence['exit_code'])
        self.assertEqual(evidence['outcome'], 'unknown')
        self.assertTrue(evidence['processes_stopped'])
        resumed = self.cli('resume', '--run', run)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(json.loads(resumed.stdout)['run_state'], 'completed')
        self.assertEqual(json.loads(resumed.stdout)['run_id'], run)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM operations WHERE run_id=? AND call_id='fixture-0'", (run,)).fetchone()[0], 1)
        self.assertGreater(self.store.db.execute("SELECT count(*) FROM operations WHERE run_id=? AND name='test_run' AND id<>?", (run, operation)).fetchone()[0], 0)

    def test_confirmation_fingerprint_and_request_deduplication(self):
        run, operation, fingerprint = self.interrupted()
        for changes in ({'processes_stopped': False}, {'processes_stopped': 1}, {'reason': ''}):
            with self.assertRaises(PlatformError):
                self.resolve(run, operation, fingerprint, **changes)
        with self.assertRaises(PlatformError):
            self.resolve(run, operation, '0' * 64)
        first = self.resolve(run, operation, fingerprint)
        self.assertEqual(self.resolve(run, operation, fingerprint), first)
        with self.assertRaises(PlatformError) as error:
            self.resolve(run, operation, fingerprint, reason='different confirmation')
        self.assertEqual(error.exception.code, 'REQUEST_CONFLICT')
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM events WHERE type='tool.test.resolved'").fetchone()[0], 1)

    def test_external_change_is_preserved_and_not_approved_by_new_fingerprint(self):
        run, operation, fingerprint = self.interrupted()
        workspace = Path(self.store.get('runs', run)['workspace'])
        (workspace / 'calculator.py').write_text('# user work\n', encoding='utf-8')
        for value in (fingerprint, digest(manifest(workspace))):
            with self.assertRaises(PlatformError):
                self.resolve(run, operation, value)
        self.assertEqual(self.store.get('operations', operation)['status'], 'unknown')
        self.assertEqual((workspace / 'calculator.py').read_text(), '# user work\n')

    def test_active_writer_and_cross_run_operation_rejected(self):
        run, operation, fingerprint = self.interrupted()
        with task_lock(self.store, self.store.get('runs', run)['task_id']):
            result = self.cli('test-resolve', '--run', run, '--operation', operation,
                              '--expected-workspace-hash', fingerprint, '--confirm-processes-stopped',
                              '--reason', 'fixture stopped', '--request-id', 'busy')
            self.assertEqual(result.returncode, 2)
            self.assertIn('RUN_BUSY', result.stderr)
        other = self.harness.start(self.task('other-task'), 'fake')
        with self.assertRaises(PlatformError):
            self.resolve(other, operation, fingerprint)
        self.assertEqual(self.store.get('operations', operation)['status'], 'unknown')

    def test_resolution_allows_cancel_without_calling_model(self):
        run, operation, fingerprint = self.interrupted()
        steps = self.store.get('runs', run)['steps']
        self.resolve(run, operation, fingerprint)
        self.harness.cancel(run)
        self.assertEqual(self.harness.status(run)['run_state'], 'cancelled')
        self.assertEqual(self.store.get('runs', run)['steps'], steps)


if __name__ == '__main__':
    unittest.main()
