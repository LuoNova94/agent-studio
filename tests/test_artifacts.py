import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import hashlib

from agent_platform.contracts import PlatformError
from agent_platform.storage import Store
import sys
import test_harness as support
from agent_platform.contracts import Turn, canonical
from agent_platform.snapshots import SnapshotService, inventory
from agent_platform.workspace import git


class ArtifactTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.store = Store(self.root / 'state')
        self.project = self.store.project(self.root / 'repo')
        self.other = self.store.project(self.root / 'other')

    def tearDown(self):
        self.store.close()
        self.temporary.cleanup()

    def put(self, content=b'original evidence', kind='test-output'):
        with self.store.transaction():
            return self.store.artifacts.put(self.project, kind, content)

    def test_atomic_content_reference_roundtrip_deduplicates_and_scopes_projects(self):
        reference = self.put()
        self.assertEqual(self.store.artifacts.read(self.project, reference), b'original evidence')
        self.assertEqual(self.put(), reference)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM artifacts').fetchone()[0], 1)
        with self.assertRaises(PlatformError):
            self.store.artifacts.read(self.other, reference)
        with self.store.transaction():
            second = self.store.artifacts.put(self.other, 'test-output', b'original evidence')
        self.assertNotEqual(reference['id'], second['id'])
        self.assertEqual(reference['storage_ref'], second['storage_ref'])
        self.assertEqual(self.store.artifacts.read(self.other, second), b'original evidence')

    def test_missing_corrupt_wrong_metadata_or_external_path_never_becomes_valid(self):
        reference = self.put()
        for field, value in (('sha256', '0' * 64), ('size_bytes', 100), ('kind', 'other'),
                             ('storage_ref', '../../outside'), ('project_id', self.other)):
            with self.subTest(field=field), self.assertRaises(PlatformError):
                self.store.artifacts.read(self.project, {**reference, field: value})
        path = self.store.root / reference['storage_ref']
        path.write_bytes(b'corrupted')
        with self.assertRaises(PlatformError):
            self.store.artifacts.read(self.project, reference)
        with self.assertRaises(PlatformError):
            self.put()
        self.assertEqual(path.read_bytes(), b'corrupted')
        path.unlink()
        with self.assertRaises(PlatformError):
            self.store.artifacts.read(self.project, reference)

    def test_failed_database_transaction_leaves_no_published_reference(self):
        with self.assertRaisesRegex(RuntimeError, 'rollback'):
            with self.store.transaction():
                reference = self.store.artifacts.put(self.project, 'test-output', b'uncommitted')
                raise RuntimeError('rollback')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM artifacts').fetchone()[0], 0)
        self.assertTrue((self.store.root / reference['storage_ref']).is_file())
        with self.assertRaises(PlatformError):
            self.store.artifacts.read(self.project, reference)
        self.assertEqual(self.put(b'uncommitted')['sha256'], reference['sha256'])

    def test_metadata_is_immutable_and_writes_require_transaction(self):
        with self.assertRaises(PlatformError):
            self.store.artifacts.put(self.project, 'test-output', b'not reserved')
        reference = self.put()
        for sql in ('DELETE FROM artifacts', "UPDATE artifacts SET kind='forged'"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.db.execute(sql)
        self.assertEqual(self.store.artifacts.read(self.project, reference), b'original evidence')

    def test_user_page_reader_returns_original_text_without_filesystem_paths(self):
        reference = self.put(('中文报告' * 2000).encode(), 'report')
        page = self.store.artifacts.read_page(self.project, reference['id'], 1990, 100)
        self.assertEqual(page['content_fragment'], ('中文报告' * 2000)[1990:2090])
        self.assertEqual(page['next_offset'], 2090)
        self.assertNotIn('storage_ref', page)
        with self.assertRaises(PlatformError):
            self.store.artifacts.read_page(self.other, reference['id'], 0, 100)

    def test_large_json_uses_validated_reference_and_keeps_lookup_identity(self):
        value = {'operation_id': 'op', 'hash': 'review', 'output': '中文证据' * 10000}
        with self.store.transaction():
            packed = self.store.artifacts.pack(self.project, 'event', value)
        encoded = json.loads(packed)
        self.assertLess(len(packed), 2000)
        self.assertEqual(encoded['operation_id'], 'op')
        self.assertEqual(encoded['hash'], 'review')
        self.assertEqual(self.store.artifacts.unpack(self.project, packed), value)
        encoded['operation_id'] = 'forged'
        with self.assertRaises(PlatformError):
            self.store.artifacts.unpack(self.project, json.dumps(encoded))
        self.assertEqual(self.store.artifacts.unpack(self.project, '{"legacy":true}'), {'legacy': True})

    def test_orphan_audit_is_read_only_unless_explicitly_cleaned(self):
        published = self.put()
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                orphan = self.store.artifacts.put(self.project, 'log', b'orphan content')
                raise RuntimeError('rollback')
        report = self.store.artifacts.audit()
        self.assertEqual(report['orphans'], [orphan['storage_ref']])
        self.assertTrue((self.store.root / orphan['storage_ref']).exists())
        cleaned = self.store.artifacts.audit(cleanup=True)
        self.assertEqual(cleaned['removed'], [orphan['storage_ref']])
        self.assertFalse((self.store.root / orphan['storage_ref']).exists())
        self.assertEqual(self.store.artifacts.read(self.project, published), b'original evidence')

    def test_registered_database_backup_protects_content_after_live_database_rollback(self):
        reference = self.put()
        self.store.backup(self.root / 'database-backup.sqlite')
        # Simulate restoring an older database without touching its object directory.
        self.store.db.execute('DROP TRIGGER immutable_artifacts_delete')
        self.store.db.execute('DELETE FROM artifacts')
        self.assertEqual(self.store.artifacts.audit(cleanup=True)['removed'], [])
        self.assertTrue((self.store.root / reference['storage_ref']).exists())


class ArtifactRuntimeTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown

    def test_normal_file_names_matching_encoding_fields_do_not_become_references(self):
        for index, names in enumerate((['_artifact_v1'], ['id','project_id','storage_ref','sha256','size_bytes','kind'])):
            with self.subTest(names=names):
                repo = self.root / ('special-' + str(index))
                repo.mkdir()
                git(repo, 'init')
                for name in names:
                    (repo / name).write_text('ordinary source data')
                git(repo, 'add', '.')
                git(repo, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost', 'commit', '-m', 'fixture')
                project = self.store.project(repo)
                agent = self.store.create_agent(project, support.BACKEND_EXAMPLE, 'special-agent-' + str(index))
                task = self.harness.create_task(project, agent, 'verify ordinary file names',
                    [sys.executable, '-B', '-c', 'pass'], 'special-task-' + str(index), names)
                run = self.harness.start(task, 'fake')
                adapter = type('Done', (), {'complete': lambda *args: Turn({'role':'assistant','content':'done'})})()
                self.harness.execute(run, adapter)
                self.assertEqual(self.store.artifacts.audit()['orphans'], [])
                SnapshotService(self.store).create(self.root / ('special-snapshot-' + str(index)))

    def test_audit_uses_same_strict_envelope_validation_as_normal_read(self):
        task = self.harness.create_task(self.project, self.agent, 'reject malformed reference',
            [sys.executable, '-B', '-c', 'pass'], 'bad-envelope', ['calculator.py'])
        run = self.harness.start(task, 'fake')
        with self.store.transaction():
            self.store.event(run, 'fixture.corrupt', {'_artifact_v1': None, 'unexpected': 'broken envelope'})
        with self.assertRaises(PlatformError):
            self.store.artifacts.audit(cleanup=True)

    def test_snapshot_keeps_migration_backup_only_objects_without_independent_pin(self):
        with self.store.transaction():
            reference = self.store.artifacts.put(self.project, 'retained-log', b'migration-backup-only evidence')
        backups = self.store.root / 'migration-backups'
        backups.mkdir()
        db = sqlite3.connect(backups / 'pre-v9-fixture.sqlite')
        self.store.db.backup(db)
        db.close()
        self.store.db.execute('DROP TRIGGER immutable_artifacts_delete')
        self.store.db.execute('DELETE FROM artifacts')
        snapshot = self.root / 'migration-backup-snapshot'
        SnapshotService(self.store).create(snapshot)
        target = self.root / 'migration-backup-restored'
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            self.assertEqual(restored.artifacts.audit(cleanup=True)['protected_objects'], 1)
            self.assertEqual((target / reference['storage_ref']).read_bytes(), b'migration-backup-only evidence')
            self.assertTrue((target / 'migration-backups' / 'pre-v9-fixture.sqlite').is_file())
        finally:
            restored.close()

    def test_cleanup_refuses_missing_metadata_when_business_records_still_reference_content(self):
        task = self.harness.create_task(self.project, self.agent, 'preserve referenced log',
            [sys.executable, '-B', '-c', "print('evidence'*5000)"], 'metadata-loss', ['calculator.py'])
        run = self.harness.start(task, 'fake')
        adapter = type('Done', (), {'complete': lambda *args: Turn({'role':'assistant','content':'done'})})()
        self.harness.execute(run, adapter)
        references = self.store.artifacts.references()
        self.store.db.execute('DROP TRIGGER immutable_artifacts_delete')
        self.store.db.execute('DELETE FROM artifacts')
        with self.assertRaises(PlatformError):
            self.store.artifacts.audit(cleanup=True)
        self.assertTrue(all((self.store.root / item['storage_ref']).is_file() for item in references))

    def test_snapshot_keeps_backup_only_pins_and_objects_after_database_rollback(self):
        with self.store.transaction():
            reference = self.store.artifacts.put(self.project, 'retained-log', b'backup-only evidence')
        self.store.backup(self.root / 'retained.sqlite')
        self.store.db.execute('DROP TRIGGER immutable_artifacts_delete')
        self.store.db.execute('DELETE FROM artifacts')
        snapshot = self.root / 'pin-snapshot'
        SnapshotService(self.store).create(snapshot)
        target = self.root / 'pin-restored'
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            self.assertEqual(restored.artifacts.references(), [])
            self.assertEqual(restored.artifacts.audit(cleanup=True)['protected_objects'], 1)
            self.assertEqual((target / reference['storage_ref']).read_bytes(), b'backup-only evidence')
        finally:
            restored.close()

    def test_failed_verification_feedback_uses_bounded_preview_with_operation_identity(self):
        task = self.harness.create_task(self.project, self.agent, 'preserve failed log',
            [sys.executable, '-B', '-c', "import sys; print('failure-'*10000); sys.exit(1)"],
            'failed-log', ['calculator.py'])
        run = self.harness.start(task, 'fake')
        adapter = type('Done', (), {'complete': lambda *args: Turn({'role':'assistant','content':'done'})})()
        with self.assertRaises(PlatformError):
            self.harness.execute(run, adapter)
        transcript = self.store.load_json(run, self.store.get('runs', run)['transcript'])
        self.assertLess(len(transcript[-1]['content']), 4000)
        operation = self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND name='test_run'", (run,)).fetchone()
        self.assertIn(operation['id'], transcript[-1]['content'])
        self.assertGreater(len(self.store.load_json(run, operation['result'])['output']), 60000)

    def test_snapshot_invalid_database_returns_controlled_error_after_manifest_check(self):
        snapshot = self.root / 'invalid-database-snapshot'
        SnapshotService(self.store).create(snapshot)
        (snapshot / 'state.sqlite').write_bytes(b'not a SQLite database')
        metadata = json.loads((snapshot / 'manifest.json').read_text(encoding='utf-8'))
        metadata['inventory'] = inventory(snapshot)
        content = canonical(metadata).encode()
        (snapshot / 'manifest.json').write_bytes(content)
        (snapshot / 'manifest.sha256').write_text(hashlib.sha256(content).hexdigest())
        with self.assertRaises(PlatformError):
            SnapshotService.verify(snapshot)

    def test_large_transcript_is_external_and_checkpoint_still_verifies(self):
        task = self.harness.create_task(self.project, self.agent, 'preserve model transcript',
            [sys.executable, '-B', '-c', 'pass'], 'large-transcript', ['calculator.py'])
        run = self.harness.start(task, 'fake')
        message = 'large model notes ' * 3000
        adapter = type('Done', (), {'complete': lambda *args: Turn({'role':'assistant','content':message})})()
        self.harness.execute(run, adapter)
        saved = self.store.get('runs', run)['transcript']
        self.assertTrue('_artifact_v1' in json.loads(saved))
        self.assertEqual(self.store.load_json(run, saved)[-1]['content'], message)
        self.harness._verify_checkpoint(run)

    def test_generated_verification_report_is_bound_and_survives_snapshot(self):
        task = self.harness.create_task(self.project, self.agent, 'retain generated report',
            [sys.executable, '-B', '-c', "from pathlib import Path; Path('report.txt').write_text('report contents')"],
            'report', ['calculator.py'])
        run = self.harness.start(task, 'fake')
        adapter = type('Done', (), {'complete': lambda *args: Turn({'role':'assistant','content':'done'})})()
        self.harness.execute(run, adapter)
        event = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='verification.tested'", (run,)).fetchone()
        evidence = self.store.load_json(run, event[0])
        self.assertEqual(evidence['reports'][0]['path'], 'report.txt')
        reference = evidence['reports'][0]['artifact']
        self.assertEqual(self.store.artifacts.read(self.project, reference), b'report contents')
        snapshot = self.root / 'report-snapshot'
        SnapshotService(self.store).create(snapshot)
        target = self.root / 'report-restored'
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            self.assertFalse((target / 'verification-checks').exists())
            self.assertEqual(restored.artifacts.read(self.project, reference), b'report contents')
        finally:
            restored.close()

    def test_snapshot_restores_external_evidence_without_source_objects(self):
        task = self.harness.create_task(self.project, self.agent, 'restore stored evidence',
            [sys.executable, '-B', '-c', "print('z'*60000+'RESTORED-TAIL')"], 'snapshot-log', ['calculator.py'])
        run = self.harness.start(task, 'fake')
        adapter = type('Done', (), {'complete': lambda *args: Turn({'role':'assistant','content':'done'})})()
        self.harness.execute(run, adapter)
        operation = self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND name='test_run'", (run,)).fetchone()
        original = self.store.load_json(run, operation['result'])
        snapshot = self.root / 'artifact-snapshot'
        SnapshotService(self.store).create(snapshot)
        objects = self.store.root / 'artifacts'
        retained = self.store.root / 'retained-artifacts'
        self.assertTrue(objects.resolve().is_relative_to(self.store.root))
        self.assertFalse(retained.exists())
        objects.rename(retained)
        target = self.root / 'artifact-restored'
        SnapshotService.restore(snapshot, target)
        restored = Store(target)
        try:
            restored_op = restored.get('operations', operation['id'])
            self.assertEqual(restored.load_json(run, restored_op['result']), original)
            from agent_platform.runtime import Harness
            Harness(restored)._verify_checkpoint(run)
        finally:
            restored.close()

    def test_large_tool_log_is_complete_in_objects_and_paging_but_not_copied_to_transcript(self):
        task = self.harness.create_task(self.project, self.agent, 'persist complete bounded log',
            [sys.executable, '-B', '-c', "print('START-' + 'x'*60000 + '-TAIL-EVIDENCE')"], 'large-log', ['calculator.py'])
        run = self.harness.start(task, 'fake')

        class Adapter:
            calls = 0
            def complete(adapter, messages, tools):
                adapter.calls += 1
                if adapter.calls == 1:
                    return Turn({'role':'assistant','content':'run approved test', 'tool_calls':[
                        {'id':'large-test','type':'function','function':{'name':'test_run','arguments':'{}'}}]})
                return Turn({'role':'assistant','content':'done'})

        self.assertEqual(self.harness.execute(run, Adapter())['run_state'], 'completed')
        operation = self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND call_id='large-test'", (run,)).fetchone()
        self.assertTrue('_artifact_v1' in json.loads(operation['result']))
        result = self.store.load_json(run, operation['result'])
        self.assertTrue(result['output'].rstrip('\r\n').endswith('-TAIL-EVIDENCE'))
        self.assertFalse(result['truncated'])
        fragments, offset = [], 0
        while True:
            page = self.harness.context.read_result(run, operation['id'], offset, 2000)
            fragments.append(page['content_fragment'])
            if page['next_offset'] is None:
                break
            offset = page['next_offset']
        self.assertEqual(json.loads(''.join(fragments)), result)
        transcript = self.store.get('runs', run)['transcript']
        self.assertNotIn('x'*10000, transcript)
        for row in self.store.db.execute('SELECT payload FROM events WHERE run_id=?', (run,)):
            self.assertNotIn('x'*10000, row['payload'])
        for row in self.store.db.execute('SELECT data FROM checkpoints WHERE run_id=?', (run,)):
            self.assertNotIn('x'*10000, row['data'])
