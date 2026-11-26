import json
import unittest
from pathlib import Path
from unittest.mock import patch

import test_harness as support
from agent_platform.contracts import PlatformError, canonical
from agent_platform.models import ScriptedAdapter
from agent_platform.runtime import Harness
from agent_platform.snapshots import SnapshotService
from agent_platform.storage import Store


class CheckpointRecoveryTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task
    cli = support.HarnessTest.cli

    def damage(self, table, statement, args):
        # Simulate damaged storage, deliberately bypassing the production audit guard.
        self.store.db.execute(f'DROP TRIGGER immutable_{table}_update')
        self.store.db.execute(statement, args)

    def paused_run(self):
        run = self.harness.start(self.task(), 'fake')
        class Offline:
            def complete(self, messages, tools):
                raise PlatformError('PROVIDER_ERROR', 'offline')
        with self.assertRaises(PlatformError):
            self.harness.execute(run, Offline())
        return run

    def test_latest_checkpoint_corruption_falls_back_without_resetting_run(self):
        run = self.paused_run()
        before = dict(self.store.get('runs', run))
        self.damage('checkpoints', "UPDATE checkpoints SET data='{' WHERE run_id=? AND sequence=(SELECT max(sequence) FROM checkpoints WHERE run_id=?)", (run, run))
        result = self.harness.execute(run, ScriptedAdapter())
        self.assertEqual(result['run_state'], 'completed')
        self.assertEqual(result['run_id'], run)
        self.assertGreaterEqual(self.store.get('runs', run)['elapsed'], before['elapsed'])
        event = self.store.db.execute("SELECT payload FROM events WHERE type='checkpoint.recovered'").fetchone()
        self.assertIsNotNone(event)
        self.assertGreater(json.loads(event[0])['replayed_states'], 0)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM checkpoints WHERE data='{' AND run_id=?", (run,)).fetchone()[0], 1)

    def test_after_patch_crash_with_damaged_checkpoint_accepts_single_write(self):
        result = self.cli('demo', '--directory', str(self.root / 'crashed'), '--crash', 'after_patch')
        self.assertEqual(result.returncode, 86, result.stderr)
        run = json.loads(result.stdout.splitlines()[0])['run_id']
        self.damage('checkpoints', "UPDATE checkpoints SET hash='bad' WHERE run_id=? AND sequence=(SELECT max(sequence) FROM checkpoints WHERE run_id=?)", (run, run))
        resumed = self.cli('resume', '--run', run)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(json.loads(resumed.stdout)['run_state'], 'completed')
        writes = self.store.db.execute("SELECT result FROM operations WHERE run_id=? AND name='file_patch'", (run,)).fetchall()
        self.assertEqual(len(writes), 1)
        self.assertTrue(json.loads(writes[0][0])['reconciled'])
        self.assertIn('return a - b', (self.root / 'crashed' / 'calculator.py').read_text())

    def test_all_checkpoints_corrupt_stays_stopped_on_repeated_resume(self):
        run = self.paused_run()
        self.damage('checkpoints', "UPDATE checkpoints SET hash='bad' WHERE run_id=?", (run,))
        for _ in range(2):
            with self.assertRaises(PlatformError) as error:
                self.harness.execute(run, ScriptedAdapter())
            self.assertEqual(error.exception.code, 'CHECKPOINT_CORRUPT')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM operations').fetchone()[0], 0)

    def test_damaged_replay_event_is_not_skipped(self):
        run = self.paused_run()
        self.damage('checkpoints', "UPDATE checkpoints SET hash='bad' WHERE run_id=? AND sequence=2", (run,))
        self.damage('events', "UPDATE events SET payload='{}' WHERE run_id=? AND type='run.state.saved' AND sequence=(SELECT max(sequence) FROM events WHERE run_id=? AND type='run.state.saved')", (run, run))
        for _ in range(2):
            with self.assertRaises(PlatformError) as error:
                self.harness.execute(run, ScriptedAdapter())
            self.assertEqual(error.exception.code, 'CHECKPOINT_CORRUPT')

    def test_fallback_does_not_hide_mutated_live_state(self):
        run = self.paused_run()
        self.damage('checkpoints', "UPDATE checkpoints SET hash='bad' WHERE run_id=? AND sequence=2", (run,))
        self.store.db.execute('UPDATE runs SET steps=50 WHERE id=?', (run,))
        for _ in range(2):
            with self.assertRaisesRegex(PlatformError, '检查点不一致'):
                self.harness.execute(run, ScriptedAdapter())
        self.assertEqual(self.store.get('runs', run)['steps'], 50)

    def test_legacy_valid_checkpoint_remains_readable(self):
        original_event = self.store.event
        def legacy_event(run, kind, payload):
            if kind == 'run.state.saved':
                return None
            if kind == 'checkpoint.created':
                payload = {'sequence': payload['sequence']}
            return original_event(run, kind, payload)
        with patch.object(self.store, 'event', side_effect=legacy_event):
            run = self.harness.start(self.task(), 'fake')
        self.assertEqual(self.harness.execute(run, ScriptedAdapter())['run_state'], 'completed')

    def test_missing_checkpoint_row_replays_its_journal(self):
        run = self.paused_run()
        self.store.db.execute('DROP TRIGGER immutable_checkpoints_delete')
        self.store.db.execute('DELETE FROM checkpoints WHERE run_id=? AND sequence=2', (run,))
        self.assertEqual(self.harness.execute(run, ScriptedAdapter())['run_state'], 'completed')

    def test_missing_journal_event_refuses_fallback(self):
        run = self.paused_run()
        self.damage('checkpoints', "UPDATE checkpoints SET hash='bad' WHERE run_id=? AND sequence=2", (run,))
        self.store.db.execute('DROP TRIGGER immutable_events_delete')
        self.store.db.execute("DELETE FROM events WHERE run_id=? AND type='run.state.saved' AND sequence=(SELECT max(sequence) FROM events WHERE run_id=? AND type='run.state.saved')", (run, run))
        with self.assertRaises(PlatformError) as error:
            self.harness.execute(run, ScriptedAdapter())
        self.assertEqual(error.exception.code, 'CHECKPOINT_CORRUPT')

    def test_snapshot_can_archive_fallback_and_replay_relocation(self):
        run = self.paused_run()
        self.damage('checkpoints', "UPDATE checkpoints SET hash='bad' WHERE run_id=? AND sequence=2", (run,))
        snapshot = self.root / 'snapshot'
        SnapshotService(self.store).create(snapshot)
        target = self.root / 'restored'
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            restored.db.execute('DROP TRIGGER IF EXISTS immutable_checkpoints_update')
            restored.db.execute("UPDATE checkpoints SET hash='bad' WHERE run_id=? AND sequence=(SELECT max(sequence) FROM checkpoints WHERE run_id=?)", (run, run))
            status = Harness(restored).execute(run, ScriptedAdapter())
            self.assertEqual(status['run_state'], 'completed')
            self.assertTrue(Path(status['workspace']).is_relative_to(target))
        finally:
            restored.close()

    def test_missing_or_changed_tool_result_reference_stops_recovery(self):
        from agent_platform.orchestration import Orchestrator
        # Preserve both deliberately corrupt Runs; each occupies a reservation.
        Orchestrator(self.store).configure_capacity(self.project, 2, 0, 'two-corrupt-fixtures')
        for damage in ('missing', 'result'):
            with self.subTest(damage=damage):
                run = self.harness.start(self.task(damage), 'fake')
                self.harness._tool(self.store.get('runs', run), {'id': 'read', 'function': {
                    'name': 'file_read', 'arguments': canonical({'path': 'calculator.py'})}}, None)
                if damage == 'missing':
                    self.store.db.execute('DELETE FROM operations WHERE run_id=?', (run,))
                else:
                    self.store.db.execute("UPDATE operations SET result='{}' WHERE run_id=?", (run,))
                for _ in range(2):
                    with self.assertRaises(PlatformError) as error:
                        self.harness.execute(run, ScriptedAdapter())
                    self.assertEqual(error.exception.code, 'CHECKPOINT_CORRUPT')

    def test_cancel_does_not_launder_corrupted_live_counters(self):
        run = self.paused_run()
        self.store.db.execute('UPDATE runs SET steps=50 WHERE id=?', (run,))
        with self.assertRaises(PlatformError) as error:
            self.harness.cancel(run)
        self.assertEqual(error.exception.code, 'CHECKPOINT_CORRUPT')
        self.assertEqual(self.harness.status(run)['run_state'], 'paused')


if __name__ == '__main__':
    unittest.main()
