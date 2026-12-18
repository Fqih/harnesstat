import re
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from harnesstat import db
from tests.test_offset import legacy_db

ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
NOW = datetime(2026, 12, 18, 3, 4, 5, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 18, 9, 0, 0, tzinfo=timezone.utc)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def open(self, path=None):
        conn = db.connect(path or self.tmp / "u.db")
        self.addCleanup(conn.close)
        return conn


class MetaTest(Base):
    def test_get_set_and_overwrite(self):
        conn = self.open()
        self.assertIsNone(db.meta_get(conn, "k"))
        self.assertEqual(db.meta_get(conn, "k", "d"), "d")
        db.meta_set(conn, "k", "1")
        db.meta_set(conn, "k", "2")
        self.assertEqual(db.meta_get(conn, "k"), "2")

    def test_ok_sets_source_key_and_last_ingest(self):
        conn = self.open()
        db.record_run(conn, {"claude": "ok", "agy": "unused"}, NOW)
        self.assertEqual(db.meta_get(conn, "ok:claude"), "2026-12-18T03:04:05Z")
        self.assertEqual(db.last_ingest(conn), "2026-12-18T03:04:05Z")
        self.assertIsNone(db.meta_get(conn, "ok:agy"))
        self.assertIsNone(db.meta_get(conn, "err:agy"))

    def test_error_is_recorded_and_does_not_advance_last_ingest_alone(self):
        conn = self.open()
        db.record_run(conn, {"claude": "ok"}, NOW)
        db.record_run(conn, {"claude": "err", "codex": "err"}, LATER)
        self.assertEqual(db.last_ingest(conn), "2026-12-18T03:04:05Z")  # nobody succeeded the second time
        self.assertEqual(db.failed_tools(conn), ["claude", "codex"])
        self.assertEqual(db.meta_get(conn, "ok:claude"), "2026-12-18T03:04:05Z")  # last good run is kept

    def test_mixed_run_advances_and_keeps_failure_visible(self):
        conn = self.open()
        db.record_run(conn, {"claude": "ok", "agy": "err"}, NOW)
        self.assertEqual(db.last_ingest(conn), "2026-12-18T03:04:05Z")
        self.assertEqual(db.failed_tools(conn), ["agy"])

    def test_later_success_clears_the_failure(self):
        conn = self.open()
        db.record_run(conn, {"agy": "err"}, NOW)
        db.record_run(conn, {"agy": "ok"}, LATER)
        self.assertEqual(db.failed_tools(conn), [])
        self.assertIsNone(db.meta_get(conn, "err:agy"))

    def test_unused_source_drops_both_keys(self):
        conn = self.open()
        db.record_run(conn, {"opencode": "err"}, NOW)
        db.record_run(conn, {"opencode": "unused"}, LATER)
        self.assertIsNone(db.meta_get(conn, "err:opencode"))
        self.assertIsNone(db.meta_get(conn, "ok:opencode"))

    def test_stored_values_are_timestamps_only(self):
        conn = self.open()
        db.record_run(conn, {"claude": "ok", "codex": "err"})
        for key in ("ok:claude", "err:codex", "last_ingest"):
            self.assertRegex(db.meta_get(conn, key), ISO)


class StateTest(Base):
    """The facts brief will need to tell not_initialized / stale / ok apart."""

    def count(self, conn):
        return conn.execute("SELECT count(*) FROM events").fetchone()[0]

    def test_fresh_db_has_no_events_and_never_ingested(self):
        conn = self.open()
        self.assertEqual((self.count(conn), db.last_ingest(conn)), (0, None))

    def test_ingest_with_zero_events_is_distinguishable(self):
        conn = self.open()
        db.record_run(conn, {"claude": "ok"}, NOW)
        self.assertEqual((self.count(conn), db.last_ingest(conn) is not None), (0, True))

    def test_migrated_db_with_events_keeps_last_ingest_null(self):
        conn = self.open(legacy_db(self.tmp, ["2026-01-15 12:00:00"]))
        self.assertEqual((self.count(conn), db.last_ingest(conn)), (1, None))


class ConnectRoTest(Base):
    def test_missing_file_returns_none_and_creates_nothing(self):
        target = self.tmp / "nested" / "u.db"
        self.assertIsNone(db.connect_ro(target))
        self.assertFalse(target.exists())
        self.assertFalse(target.parent.exists())

    def test_current_db_is_read_only(self):
        path = self.tmp / "u.db"
        w = self.open(path)
        db.upsert(w, [{"tool": "t", "session_id": "s", "msg_id": "1", "ts": "2026-01-15 12:00:00"}])
        w.commit()
        ro = db.connect_ro(path)
        self.addCleanup(ro.close)
        self.assertEqual(ro.execute("SELECT count(*) FROM events").fetchone()[0], 1)
        with self.assertRaises(sqlite3.OperationalError):
            ro.execute("DELETE FROM events")

    def test_old_db_is_migrated_not_replaced(self):
        path = legacy_db(self.tmp, ["2026-01-15 12:00:00"])
        ro = db.connect_ro(path)
        self.addCleanup(ro.close)
        self.assertEqual(ro.execute("SELECT count(*), count(offset_minutes) FROM events").fetchone(), (1, 1))
        self.assertIsNone(db.last_ingest(ro))


if __name__ == "__main__":
    unittest.main()
