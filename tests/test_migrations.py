import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_platform.contracts import ARCHITECT, BACKEND_EXAMPLE, PlatformError, canonical, digest
from agent_platform.storage import SCHEMA, Store


class MigrationTest(unittest.TestCase):
    def test_policy_upgrade_failure_rolls_back_and_preserves_version_five_data(self):
        from agent_platform import storage
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'state'
            db = self.version_two(root)
            db.execute("INSERT INTO projects VALUES('p','repo','time')")
            db.commit()
            for number, source in ((3, storage.MIGRATION_3), (4, storage.MIGRATION_4), (5, storage.MIGRATION_5)):
                db.executescript(source)
                db.execute('INSERT INTO schema_migrations VALUES(?,?)', (number, digest(source)))
                db.commit()
            db.execute("INSERT INTO model_configs VALUES('p',1,'deepseek','saved-model',?,'time')", ('a' * 32,))
            db.commit(); db.close()
            with patch.object(storage, 'MIGRATION_6', storage.MIGRATION_6 + '\nINVALID SQL;\n'):
                with self.assertRaises(sqlite3.Error):
                    Store(root)
            db = sqlite3.connect(root / 'state.sqlite')
            self.assertEqual(db.execute('SELECT max(version) FROM schema_migrations').fetchone()[0], 5)
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='project_tool_policies'").fetchone())
            self.assertEqual(db.execute('SELECT model FROM model_configs').fetchone()[0], 'saved-model')
            db.close()
            store = Store(root)
            try:
                self.assertEqual(store.db.execute('SELECT max(version) FROM schema_migrations').fetchone()[0], 15)
                self.assertEqual(store.db.execute('SELECT model FROM model_configs').fetchone()[0], 'saved-model')
            finally:
                store.close()

    def legacy(self, root):
        root.mkdir()
        db = sqlite3.connect(root / "state.sqlite")
        db.executescript(SCHEMA)
        db.execute("INSERT INTO schema_migrations VALUES(1,?)", (digest(SCHEMA),))
        db.commit()
        db.close()

    def test_upgrade_has_consistent_backup_and_preserves_foreign_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            self.legacy(root)
            store = Store(root)
            try:
                self.assertEqual([row[0] for row in store.db.execute("SELECT version FROM schema_migrations ORDER BY version")], list(range(1, 16)))
                self.assertEqual(store.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertFalse(store.db.execute("PRAGMA foreign_key_check").fetchall())
                backup = next((root / "migration-backups").glob("pre-v15-*.sqlite"))
                db = sqlite3.connect(backup)
                try:
                    self.assertEqual(db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], 1)
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                finally:
                    db.close()
            finally:
                store.close()
            reopened = Store(root)
            reopened.close()
            self.assertEqual(len(list((root / "migration-backups").glob("*.sqlite"))), 1)

    def test_failed_migration_rolls_back_entire_table_rebuild(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            self.legacy(root)
            from agent_platform import storage
            with patch.object(storage, "MIGRATION_2", storage.MIGRATION_2 + "\nINVALID SQL;\n"):
                with self.assertRaises(sqlite3.Error):
                    Store(root)
            db = sqlite3.connect(root / "state.sqlite")
            try:
                self.assertEqual(db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], 1)
                self.assertIsNotNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='tasks'").fetchone())
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='tasks_v2'").fetchone())
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='deliveries'").fetchone())
            finally:
                db.close()
            store = Store(root)
            store.close()

    def test_modified_migration_checksum_is_rejected_before_upgrade(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            self.legacy(root)
            db = sqlite3.connect(root / "state.sqlite")
            db.execute("UPDATE schema_migrations SET checksum='wrong'")
            db.commit()
            db.close()
            with self.assertRaises(PlatformError) as error:
                Store(root)
            self.assertEqual(error.exception.code, "MIGRATION_CONFLICT")
            self.assertFalse((root / "migration-backups").exists())

    def test_upgrade_keeps_existing_tasks_runs_and_audit_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            self.legacy(root)
            db = sqlite3.connect(root / "state.sqlite")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("INSERT INTO projects VALUES('p','repo','time')")
            db.execute("INSERT INTO agents VALUES('a','p','architect',1)")
            db.execute("INSERT INTO profiles VALUES('a',1,'{}')")
            db.execute("INSERT INTO revisions VALUES('v','p','goal','time')")
            db.execute("INSERT INTO tasks VALUES('t','p','a','v','goal','[]','[]','verifying',2,'time')")
            db.execute("INSERT INTO runs VALUES('r','t',1,'completed','fake','workspace','head','{}','[]',1,12,1,180,0,'time')")
            db.execute("INSERT INTO task_events VALUES('t',2,'running','verifying','tested')")
            db.commit()
            db.close()
            store = Store(root)
            try:
                self.assertEqual(store.get("runs", "r")["task_id"], "t")
                self.assertEqual(store.get("tasks", "t")["state"], "verifying")
                with store.transaction():
                    store.transition("t", "integration", "approved")
                    store.transition("t", "completed", "integrated")
                self.assertEqual(store.get("tasks", "t")["version"], 4)
                self.assertEqual(store.db.execute("SELECT count(*) FROM task_events").fetchone()[0], 3)
                self.assertEqual(store.db.execute("PRAGMA foreign_key_check").fetchall(), [])
                with self.assertRaises(sqlite3.IntegrityError):
                    store.db.execute("UPDATE task_events SET reason='changed'")
            finally:
                store.close()

    def version_two(self, root):
        self.legacy(root)
        from agent_platform.storage import MIGRATION_2
        db = sqlite3.connect(root / 'state.sqlite')
        db.executescript(MIGRATION_2)
        db.execute('INSERT INTO schema_migrations VALUES(2,?)', (digest(MIGRATION_2),))
        db.commit()
        return db

    def test_version_two_imports_existing_conversation_sources_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'state'
            db = self.version_two(root)
            db.execute("INSERT INTO projects VALUES('p','repo','2026-01-01T00:00:00+00:00')")
            db.execute("INSERT INTO agents VALUES('architect','p','architect',1)")
            db.execute("INSERT INTO profiles VALUES('architect',1,?)", (canonical(ARCHITECT),))
            db.execute("INSERT INTO agents VALUES('a','p','specialist',1)")
            db.execute("INSERT INTO profiles VALUES('a',1,?)", (canonical(BACKEND_EXAMPLE),))
            db.execute("INSERT INTO revisions VALUES('v','p','旧目标','time')")
            db.execute("INSERT INTO tasks VALUES('t','p','a','v','旧目标','[]','[]','verifying',2,'2026-01-01T00:00:01+00:00')")
            db.execute("INSERT INTO runs VALUES('r','t',1,'completed','fake','workspace','head','{}','[]',1,12,1,180,0,'time')")
            db.execute("INSERT INTO events VALUES('e','r',1,'model.turn.completed',?,'2026-01-01T00:00:02+00:00')",
                       (canonical({'message': {'role': 'assistant', 'content': '旧的真实记录'}}),))
            db.commit()
            db.close()
            from agent_platform.application import ApplicationService
            store = Store(root)
            try:
                app = ApplicationService(store)
                conversation = app.agent('p', 'a')['conversation_id']
                history = app.history('p', conversation)['messages']
                self.assertEqual([message['content'] for message in history], ['旧目标', '旧的真实记录'])
                self.assertEqual(history[1]['source_event_id'], 'e')
                self.assertEqual(store.db.execute('SELECT count(*) FROM conversations').fetchone()[0], 2)
                backup = next((root / 'migration-backups').glob('pre-v15-*.sqlite'))
                old = sqlite3.connect(backup)
                try:
                    self.assertEqual(old.execute('SELECT max(version) FROM schema_migrations').fetchone()[0], 2)
                finally:
                    old.close()
            finally:
                store.close()
            store = Store(root)
            try:
                self.assertEqual(ApplicationService(store).agent('p', 'a')['conversation_id'], conversation)
                self.assertEqual(store.db.execute('SELECT count(*) FROM messages').fetchone()[0], 2)
            finally:
                store.close()

    def test_failed_version_three_upgrade_rolls_back_added_columns_and_messages(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'state'
            self.version_two(root).close()
            from agent_platform import storage
            with patch.object(storage, 'MIGRATION_3', storage.MIGRATION_3 + '\nINVALID SQL;\n'):
                with self.assertRaises(sqlite3.Error):
                    Store(root)
            db = sqlite3.connect(root / 'state.sqlite')
            try:
                self.assertEqual(db.execute('SELECT max(version) FROM schema_migrations').fetchone()[0], 2)
                self.assertNotIn('name', [row[1] for row in db.execute('PRAGMA table_info(projects)')])
                self.assertNotIn('status', [row[1] for row in db.execute('PRAGMA table_info(agents)')])
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='conversations'").fetchone())
            finally:
                db.close()
            Store(root).close()

    def test_version_four_upgrade_preserves_model_references_and_backs_up_original(self):
        from agent_platform.storage import MIGRATION_3, MIGRATION_4
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'state'
            db = self.version_two(root)
            db.execute("INSERT INTO projects VALUES('p','repo','time')")
            db.commit()
            for number, source in ((3, MIGRATION_3), (4, MIGRATION_4)):
                db.executescript(source)
                db.execute('INSERT INTO schema_migrations VALUES(?,?)', (number, digest(source)))
            db.execute("INSERT INTO model_configs VALUES('p',1,'deepseek','saved-model',?,'time')", ('a' * 32,))
            db.commit(); db.close()
            from agent_platform import storage
            with patch.object(storage, 'MIGRATION_5', storage.MIGRATION_5 + '\nINVALID SQL;\n'):
                with self.assertRaises(sqlite3.Error):
                    Store(root)
            db = sqlite3.connect(root / 'state.sqlite')
            self.assertEqual(db.execute('SELECT max(version) FROM schema_migrations').fetchone()[0], 4)
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='chat_turns'").fetchone())
            db.close()
            store = Store(root)
            try:
                from agent_platform.settings import ModelSettings
                self.assertEqual(ModelSettings(store).snapshot('p')['model'], 'saved-model')
                self.assertEqual(store.db.execute('SELECT max(version) FROM schema_migrations').fetchone()[0], 15)
                self.assertEqual(store.db.execute('PRAGMA foreign_key_check').fetchall(), [])
            finally:
                store.close()
            backups = list((root / 'migration-backups').glob('pre-v15-*.sqlite'))
            self.assertEqual(len(backups), 2)  # Failed upgrade and subsequent explicit reopen.
            for backup in backups:
                db = sqlite3.connect(backup)
                self.assertEqual(db.execute('SELECT max(version) FROM schema_migrations').fetchone()[0], 4)
                db.close()
