import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from harnesstat import db, report

LEGACY = """
CREATE TABLE events (
  tool TEXT NOT NULL, session_id TEXT NOT NULL, msg_id TEXT NOT NULL,
  ts TEXT NOT NULL, project TEXT, model TEXT,
  in_tok INTEGER NOT NULL DEFAULT 0, out_tok INTEGER NOT NULL DEFAULT 0,
  cache_read INTEGER NOT NULL DEFAULT 0, cache_write INTEGER NOT NULL DEFAULT 0,
  reasoning INTEGER NOT NULL DEFAULT 0, cost REAL,
  PRIMARY KEY (tool, session_id, msg_id)
);
CREATE TABLE files (path TEXT PRIMARY KEY, mtime REAL, size INTEGER);
"""


def legacy_db(tmp, stamps):
    """A database as 0.3.x wrote it: no offset column, no meta table."""
    path = Path(tmp) / "old.db"
    c = sqlite3.connect(path)
    c.executescript(LEGACY)
    c.executemany("INSERT INTO events (tool, session_id, msg_id, ts) VALUES ('t','s',?,?)",
                  [(str(i), ts) for i, ts in enumerate(stamps)])
    c.commit()
    c.close()
    return path


def ev(msg, ts, **kw):
    return {"tool": "t", "session_id": "s", "msg_id": msg, "ts": ts, "model": "m", **kw}


def month_offset(epoch):
    """Stand-in for a northern DST zone: +60 in winter, +120 in summer."""
    return 120 if 4 <= datetime.fromtimestamp(epoch, timezone.utc).month <= 9 else 60


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def open(self, path=None):
        conn = db.connect(path or Path(self.tmp) / "u.db")
        self.addCleanup(conn.close)
        return conn

    def offsets(self, conn):
        return dict(conn.execute("SELECT msg_id, offset_minutes FROM events"))


class EpochTest(unittest.TestCase):
    def test_epoch_of_is_utc(self):
        self.assertEqual(db.epoch_of("1970-01-01 00:00:10"), 10)
        self.assertEqual(db.epoch_of("2026-01-02 03:04:05"), datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc).timestamp())

    def test_offset_for_returns_whole_minutes(self):
        self.assertIsInstance(db.offset_for(1_767_323_045), int)


class MigrationTest(Base):
    def test_backfill_calls_offset_for_once_per_event_with_its_own_timestamp(self):
        stamps = ["2026-01-15 12:00:00", "2026-07-15 12:00:00", "2026-07-15 12:00:01"]
        path = legacy_db(self.tmp, stamps)
        with mock.patch.object(db, "offset_for", side_effect=month_offset) as fake:
            conn = self.open(path)
        self.assertEqual([c.args[0] for c in fake.call_args_list], [db.epoch_of(t) for t in stamps])
        self.assertEqual(self.offsets(conn), {"0": 60, "1": 120, "2": 120})

    def test_migration_runs_once(self):
        path = legacy_db(self.tmp, ["2026-01-15 12:00:00"])
        self.open(path).close()
        with mock.patch.object(db, "offset_for", side_effect=month_offset) as fake:
            self.open(path)
        fake.assert_not_called()

    def test_empty_legacy_db_migrates(self):
        conn = self.open(legacy_db(self.tmp, []))
        self.assertIn("offset_minutes", {r[1] for r in conn.execute("PRAGMA table_info(events)")})


class UpsertTest(Base):
    def test_new_row_gets_offset_at_ingest(self):
        conn = self.open()
        with mock.patch.object(db, "offset_for", return_value=420):
            db.upsert(conn, [ev("1", "2026-03-10 23:30:00")])
        self.assertEqual(self.offsets(conn), {"1": 420})

    def test_reingest_keeps_stored_offset_but_updates_the_rest(self):
        conn = self.open()
        with mock.patch.object(db, "offset_for", return_value=420):
            db.upsert(conn, [ev("1", "2026-03-10 23:30:00", out_tok=5)])
        with mock.patch.object(db, "offset_for", return_value=60):  # user moved
            db.upsert(conn, [ev("1", "2026-03-10 23:30:00", out_tok=9), ev("2", "2026-03-10 23:30:00")])
        self.assertEqual(self.offsets(conn), {"1": 420, "2": 60})
        self.assertEqual(conn.execute("SELECT out_tok FROM events WHERE msg_id='1'").fetchone()[0], 9)

    def test_explicit_offset_is_respected(self):
        conn = self.open()
        db.upsert(conn, [ev("1", "2026-03-10 23:30:00", offset_minutes=-300)])
        self.assertEqual(self.offsets(conn), {"1": -300})

    def test_winter_and_summer_events_get_different_offsets(self):
        conn = self.open()
        with mock.patch.object(db, "offset_for", side_effect=month_offset):
            db.upsert(conn, [ev("w", "2026-01-15 12:00:00"), ev("s", "2026-07-15 12:00:00")])
        self.assertEqual(self.offsets(conn), {"w": 60, "s": 120})


@unittest.skipIf(sys.platform == "win32", "time.tzset is POSIX only")
class RealTimezoneTest(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.get("TZ")
        self.addCleanup(self.restore)

    def restore(self):
        if self.old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old
        time.tzset()

    def test_offset_for_follows_dst_rules(self):
        os.environ["TZ"] = "CET-1CEST,M3.5.0,M10.5.0/3"  # POSIX rule string, no tz database needed
        time.tzset()
        self.assertEqual(db.offset_for(db.epoch_of("2026-01-15 12:00:00")), 60)
        self.assertEqual(db.offset_for(db.epoch_of("2026-07-15 12:00:00")), 120)

    def test_half_hour_zone(self):
        os.environ["TZ"] = "IST-5:30"
        time.tzset()
        self.assertEqual(db.offset_for(db.epoch_of("2026-01-15 12:00:00")), 330)


class LocalDayTest(Base):
    def seed(self):
        conn = self.open()
        db.upsert(conn, [ev("late", "2026-03-10 23:30:00", offset_minutes=420)])
        return conn

    def check(self, conn):
        self.assertEqual([r["day"] for r in report.groups(conn, keys=("day",))], ["2026-03-11"])
        self.assertEqual([r["heat"] for r in report.groups(conn, keys=("heat",))], ["3|06"])  # Wed 06:30 local

    def test_utc_2330_with_plus_420_is_next_local_day(self):
        self.check(self.seed())

    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
    def test_result_does_not_depend_on_process_timezone(self):
        old = os.environ.get("TZ")
        self.addCleanup(lambda: (os.environ.pop("TZ", None) if old is None else os.environ.__setitem__("TZ", old), time.tzset()))
        conn = self.seed()
        for tz in ("UTC0", "PST8PDT,M3.2.0,M11.1.0", "JST-9"):
            os.environ["TZ"] = tz
            time.tzset()
            self.check(conn)

    def test_row_without_offset_falls_back_to_process_timezone(self):
        conn = self.open()
        conn.execute("INSERT INTO events (tool, session_id, msg_id, ts) VALUES ('t','s','x','2026-03-10 23:30:00')")
        want = conn.execute("SELECT date(ts,'localtime') FROM events").fetchone()[0]
        self.assertEqual([r["day"] for r in report.groups(conn, keys=("day",))], [want])


if __name__ == "__main__":
    unittest.main()
