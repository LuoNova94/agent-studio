import json
import os
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import test_harness as support
from agent_platform.contracts import PlatformError, canonical
from agent_platform.models import DeepSeekAdapter, ScriptedAdapter
from agent_platform.workspace import manifest


class StreamRecoveryTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def test_rate_limit_http_error_and_timeout_pause_without_retry_or_writes(self):
        for index, fault in enumerate((429, 503, 'timeout')):
            with self.subTest(fault=fault):
                run = self.harness.start(self.task('network-' + str(index)), 'deepseek')
                before = manifest(Path(self.store.get('runs', run)['workspace']))
                calls = []
                def failing_transport(request, **kwargs):
                    calls.append(request)
                    if fault == 'timeout':
                        raise TimeoutError('secret-provider-details')
                    raise urllib.error.HTTPError(request.full_url, fault, 'secret-provider-details',
                                                 {'Authorization': 'secret-provider-details'}, None)
                with patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'test', 'DEEPSEEK_MODEL': 'test'}):
                    client = DeepSeekAdapter(transport=failing_transport)
                with self.assertRaises(PlatformError) as error:
                    self.harness.execute(run, client)
                self.assertEqual(error.exception.code, 'PROVIDER_ERROR')
                self.assertNotIn('secret-provider-details', str(error.exception))
                self.assertEqual(len(calls), 1)
                row = self.store.get('runs', run)
                self.assertEqual(row['state'], 'paused')
                self.assertEqual(row['steps'], 0)
                self.assertEqual(manifest(Path(row['workspace'])), before)
                failure = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='model.turn.failed'", (run,)).fetchone()[0]
                self.assertIsNone(json.loads(failure)['usage'])
                self.assertNotIn('secret-provider-details', failure)
                self.assertEqual(self.store.db.execute('SELECT count(*) FROM operations WHERE run_id=?', (run,)).fetchone()[0], 0)
                self.assertEqual(self.harness.execute(run, ScriptedAdapter())['run_state'], 'completed')

    def test_disconnect_during_tool_stream_has_no_side_effect_and_can_resume(self):
        run = self.harness.start(self.task(), "deepseek")
        workspace = Path(self.store.get("runs", run)["workspace"])
        original = manifest(workspace)
        args = canonical({"path": "calculator.py", "before": "old", "after": "new"})
        chunk = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "interrupted-patch",
                 "function": {"name": "file_patch", "arguments": args}}]}, "finish_reason": "tool_calls"}]}
        class DisconnectedResponse:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                pass
            def __iter__(self):
                yield b"data: " + json.dumps(chunk).encode() + b"\n\n"
                raise ConnectionResetError("controlled stream disconnect before DONE")
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test", "DEEPSEEK_MODEL": "test"}):
            adapter = DeepSeekAdapter(transport=lambda *a, **kw: DisconnectedResponse())
        with self.assertRaisesRegex(PlatformError, "ConnectionResetError"):
            self.harness.execute(run, adapter)
        self.assertEqual(manifest(workspace), original)
        row = self.store.get("runs", run)
        self.assertEqual(row["steps"], 0)
        self.assertEqual(json.loads(row["transcript"]), [])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM operations WHERE run_id=?", (run,)).fetchone()[0], 0)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM events WHERE type='model.turn.completed'").fetchone()[0], 0)
        failed = json.loads(self.store.db.execute("SELECT payload FROM events WHERE type='model.turn.failed'").fetchone()[0])
        self.assertIsNone(failed["usage"])
        self.assertEqual(failed["usage_status"], "unknown")
        self.assertEqual(failed["code"], "PROVIDER_ERROR")
        self.assertEqual(row["state"], "paused")
        self.assertEqual(self.harness.execute(run, ScriptedAdapter())["run_state"], "completed")
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM operations WHERE name='file_patch'").fetchone()[0], 1)
