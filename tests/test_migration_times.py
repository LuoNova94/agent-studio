import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from agent_platform import storage
from agent_platform.contracts import digest
from agent_platform.snapshots import SnapshotService


class MigrationTimeTest(unittest.TestCase):
    def legacy(self, root, version):
        root.mkdir()
        db = sqlite3.connect(root / 'state.sqlite')
        for number in range(1, version + 1):
            source = storage.SCHEMA if number == 1 else getattr(storage, 'MIGRATION_' + str(number))
            db.executescript(source)
            db.execute('INSERT INTO schema_migrations(version,checksum) VALUES(?,?)', (number, digest(source)))
        db.commit()
        db.close()

    def records(self, store):
        return [tuple(row) for row in store.db.execute(
            'SELECT version,checksum,applied_at FROM schema_migrations ORDER BY version')]

    def assert_times(self, rows, unknown, earliest, latest):
        self.assertEqual([row[0] for row in rows], list(range(1, 16)))
        for number, checksum, applied_at in rows:
            source = storage.SCHEMA if number == 1 else getattr(storage, 'MIGRATION_' + str(number))
            self.assertEqual(checksum, digest(source))
            if number <= unknown:
                self.assertIsNone(applied_at)
            else:
                actual = datetime.fromisoformat(applied_at)
                self.assertEqual(actual.utcoffset().total_seconds(), 0)
                self.assertLessEqual(earliest, actual)
                self.assertLessEqual(actual, latest)

    def test_fresh_database_records_actual_times_and_reopen_preserves_them(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'state'
            start = datetime.now(timezone.utc)
            store = storage.Store(root)
            try:
                rows = self.records(store)
                self.assert_times(rows, 0, start, datetime.now(timezone.utc))
            finally:
                store.close()
            reopened = storage.Store(root)
            try:
                self.assertEqual(self.records(reopened), rows)
                self.assertFalse((root / 'migration-backups').exists())
            finally:
                reopened.close()

    def test_only_migrations_executed_during_upgrade_receive_times(self):
        for old_version in (1, 6):
            with self.subTest(old_version=old_version), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / 'state'
                self.legacy(root, old_version)
                start = datetime.now(timezone.utc)
                store = storage.Store(root)
                try:
                    self.assert_times(self.records(store), old_version, start, datetime.now(timezone.utc))
                    backup = next((root / 'migration-backups').glob('pre-v15-*.sqlite'))
                    old = sqlite3.connect(backup)
                    try:
                        self.assertEqual(old.execute('SELECT max(version) FROM schema_migrations').fetchone()[0], old_version)
                        self.assertNotIn('applied_at', [row[1] for row in old.execute('PRAGMA table_info(schema_migrations)')])
                    finally:
                        old.close()
                finally:
                    store.close()

    def test_failed_timestamp_migration_rolls_back_column_and_version_then_retries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'state'
            self.legacy(root, 6)
            migration = getattr(storage, 'MIGRATION_7', 'ALTER TABLE schema_migrations ADD COLUMN applied_at TEXT;')
            with patch.object(storage, 'MIGRATION_7', migration + '\nINVALID SQL;\n', create=True):
                with self.assertRaises(sqlite3.Error):
                    storage.Store(root)
            db = sqlite3.connect(root / 'state.sqlite')
            try:
                self.assertEqual(db.execute('SELECT max(version) FROM schema_migrations').fetchone()[0], 6)
                self.assertNotIn('applied_at', [row[1] for row in db.execute('PRAGMA table_info(schema_migrations)')])
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            finally:
                db.close()
            store = storage.Store(root)
            try:
                self.assertIsNotNone(self.records(store)[-1][2])
                self.assertTrue(all(row[2] is None for row in self.records(store)[:6]))
                self.assertTrue(all(row[2] is not None for row in self.records(store)[6:]))
            finally:
                store.close()

    def test_snapshot_restore_preserves_recorded_and_unknown_times(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.legacy(root / 'state', 6)
            store = storage.Store(root / 'state')
            try:
                before = self.records(store)
                SnapshotService(store).create(root / 'snapshot')
                SnapshotService.restore(root / 'snapshot', root / 'restored')
                restored = storage.Store(root / 'restored')
                try:
                    self.assertEqual(self.records(restored), before)
                    self.assertIsNone(before[0][2])
                    self.assertIsNotNone(before[-1][2])
                finally:
                    restored.close()
            finally:
                store.close()
