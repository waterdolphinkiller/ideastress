"""Every SQLite connection the stores open must be closed again.

`with sqlite3.connect(path) as conn:` only commits or rolls back; it leaves the connection
open. Leaked connections pile up in long-running MCP/API processes and, on Windows, keep
the database file locked so it cannot be moved or deleted.
"""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ideastress.storage import cache as cache_mod
from ideastress.storage import sqlite_store as store_mod


class _ConnectionTracker:
    def __init__(self) -> None:
        self.opened = []
        self._real_connect = sqlite3.connect

    def __call__(self, *args, **kwargs):
        conn = self._real_connect(*args, **kwargs)
        self.opened.append(conn)
        return conn

    def still_open(self) -> int:
        count = 0
        for conn in self.opened:
            try:
                conn.execute("SELECT 1")
                count += 1
            except sqlite3.ProgrammingError:  # "Cannot operate on a closed database."
                pass
        return count


class TestSQLiteConnectionsClosed(unittest.TestCase):
    def test_signal_cache_closes_its_connections(self) -> None:
        tracker = _ConnectionTracker()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cache_mod.sqlite3, "connect", tracker):
            cache = cache_mod.SQLiteSignalCache(Path(tmp) / "cache.db")
            cache.set("cpc", "accounting software", {"cpc": 8.9})
            payload, _ = cache.get("cpc", "accounting software")
            self.assertEqual(payload, {"cpc": 8.9})
            cache.stats()
            self.assertGreaterEqual(len(tracker.opened), 3)
            self.assertEqual(tracker.still_open(), 0)

    def test_analysis_store_closes_its_connections(self) -> None:
        tracker = _ConnectionTracker()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(store_mod.sqlite3, "connect", tracker):
            store = store_mod.SQLiteAnalysisStore(Path(tmp) / "store.db")
            self.assertIsNone(store.get("missing"))
            store.list_recent()
            self.assertGreaterEqual(len(tracker.opened), 3)
            self.assertEqual(tracker.still_open(), 0)


if __name__ == "__main__":
    unittest.main()
