import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_platform.contracts import PlatformError
from agent_platform.storage import Store


class DurabilityTest(unittest.TestCase):
    def test_every_store_connection_requests_wal_full_sync_and_bounded_wait(self):
        with tempfile.TemporaryDirectory() as directory:
            for _ in range(2):
                store = Store(Path(directory))
                try:
                    self.assertEqual(store.db.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
                    self.assertEqual(store.db.execute('PRAGMA synchronous').fetchone()[0], 2)
                    self.assertEqual(store.db.execute('PRAGMA fullfsync').fetchone()[0], 1)
                    self.assertEqual(store.db.execute('PRAGMA foreign_keys').fetchone()[0], 1)
                    self.assertEqual(store.db.execute('PRAGMA busy_timeout').fetchone()[0], 5000)
                finally:
                    store.close()

    def test_store_refuses_silent_non_wal_fallback_and_closes_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            connection = sqlite3.connect(':memory:', isolation_level=None)
            with patch('agent_platform.storage.sqlite3.connect', return_value=connection):
                with self.assertRaises(PlatformError) as error:
                    Store(Path(directory))
            self.assertEqual(error.exception.code, 'DATABASE_ERROR')
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute('SELECT 1')
