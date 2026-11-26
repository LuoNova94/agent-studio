import json
import unittest
from pathlib import Path

import test_harness as support
from agent_platform.contracts import PlatformError, Turn
from agent_platform.models import ScriptedAdapter


class RunControlTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def test_pause_before_start_preserves_run_and_resume_does_not_repeat_control(self):
        run = self.harness.start(self.task(), 'fake')
        result = self.harness.request_control(run, 'pause', 'pause-once')
        self.assertEqual(result['run_state'], 'paused')
        self.assertFalse(result['control']['pending'])
        self.assertEqual(self.harness.request_control(run, 'pause', 'pause-once')['run_id'], run)
        finished = self.harness.execute(run, ScriptedAdapter())
        self.assertEqual(finished['run_state'], 'completed')
        self.assertEqual(finished['task_state'], 'verifying')

    def test_pause_between_calls_preserves_completed_patch_and_resume_deduplicates(self):
        run = self.harness.start(self.task(), 'fake')
        class PauseAfterPatch(ScriptedAdapter):
            def complete(adapter, messages, tools):
                if len([m for m in messages if m['role'] == 'tool']) == 3:
                    self.harness.request_control(run, 'pause', 'pause-after-patch')
                return super().complete(messages, tools)
        self.assertEqual(self.harness.execute(run, PauseAfterPatch())['run_state'], 'paused')
        patch = self.store.db.execute("SELECT id FROM operations WHERE run_id=? AND name='file_patch'", (run,)).fetchone()[0]
        self.assertEqual(self.harness.execute(run, ScriptedAdapter())['run_state'], 'completed')
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM operations WHERE run_id=? AND name='file_patch'", (run,)).fetchone()[0], 1)
        self.assertEqual(self.store.get('operations', patch)['status'], 'succeeded')

    def test_cancel_during_model_response_does_not_execute_returned_tools(self):
        run = self.harness.start(self.task(), 'fake')
        class Cancel:
            def complete(adapter, messages, tools):
                self.harness.request_control(run, 'cancel', 'cancel-live')
                self.harness.request_control(run, 'pause', 'later-pause')
                return Turn({'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'never', 'function': {'name': 'test_run', 'arguments': '{}'}}]})
        result = self.harness.execute(run, Cancel())
        self.assertEqual(result['run_state'], 'cancelled')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM operations WHERE run_id=?', (run,)).fetchone()[0], 0)

    def test_cancel_never_starts_a_prepared_test(self):
        run = self.harness.start(self.task(), 'fake')
        from unittest.mock import patch
        with patch.object(self.harness, '_execute', side_effect=PlatformError('INJECTED', 'before execution')):
            with self.assertRaises(PlatformError):
                self.harness._tool(self.store.get('runs', run), {'id': 'prepared', 'function': {'name': 'test_run', 'arguments': '{}'}}, None)
        result = self.harness.request_control(run, 'cancel', 'cancel-prepared')
        self.assertEqual(result['run_state'], 'cancelled')
        operation = self.store.db.execute("SELECT * FROM operations WHERE run_id=?", (run,)).fetchone()
        self.assertEqual(operation['status'], 'failed')
        self.assertTrue(json.loads(operation['result'])['interrupted'])
        self.assertIsNone(json.loads(operation['result'])['exit_code'])

    def test_parent_stop_callback_pauses_without_calling_model(self):
        run = self.harness.start(self.task(), 'fake')
        class Never:
            def complete(adapter, messages, tools):
                self.fail('model called after parent pipe closed')
        self.assertEqual(self.harness.execute(run, Never(), stop_check=lambda: True)['run_state'], 'paused')

    def test_control_conflict_and_external_drift_do_not_release_writer(self):
        run = self.harness.start(self.task(), 'fake')
        workspace = Path(self.store.get('runs', run)['workspace'])
        (workspace / 'calculator.py').write_text('# user modification\n')
        result = self.harness.request_control(run, 'cancel', 'cancel-drift')
        self.assertEqual(result['run_state'], 'paused')
        self.assertEqual(result['task_state'], 'blocked')
        self.assertEqual((workspace / 'calculator.py').read_text(), '# user modification\n')
        with self.assertRaises(PlatformError):
            self.harness.request_control(run, 'pause', 'cancel-drift')
