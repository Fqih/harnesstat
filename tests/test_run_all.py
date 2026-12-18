import contextlib
import gc
import io
import os
import re
import sqlite3
import sys
import tempfile
import types
import unittest
import warnings
from pathlib import Path
from unittest import mock

from harnesstat import db, ingest
from harnesstat.ingest import agy, claude, codex, opencode
from tests.test_ingest import write_jsonl

ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SENTINEL = "2000-01-01T00:00:00Z"


def row(tool, msg, **kw):
    return {"tool": tool, "session_id": "s", "msg_id": msg, "ts": "2026-01-02 03:04:05", "model": "m", **kw}


def source(tool, n=0, raises=None, result="n"):
    """A fake source: writes n rows plus a files marker, then raises or returns."""
    def scan(conn):
        db.upsert(conn, [row(tool, f"new{i}", out_tok=1) for i in range(n)])
        conn.execute("INSERT OR REPLACE INTO files VALUES (?,1,1)", (f"{tool}-file",))
        if raises:
            raise raises
        return n if result == "n" else result
    return types.SimpleNamespace(scan=scan)


def absent():
    return types.SimpleNamespace(scan=lambda conn: None)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conn = db.connect(self.tmp / "u.db")
        self.addCleanup(self.conn.close)

    def run_all(self, sources, quiet=True):
        with mock.patch.dict(ingest.SOURCES, sources, clear=True), contextlib.redirect_stderr(io.StringIO()) as err:
            self.err = err
            return ingest.run_all(self.conn, quiet=quiet)

    def committed(self, sql, args=()):
        """Read through a separate connection, so only durably committed state is visible."""
        other = sqlite3.connect(self.tmp / "u.db")
        try:
            return other.execute(sql, args).fetchall()
        finally:
            other.close()

    def rows(self, tool):
        return self.committed("SELECT msg_id, out_tok FROM events WHERE tool=? ORDER BY msg_id", (tool,))

    def meta(self):
        return dict(self.committed("SELECT key, value FROM meta"))


class RollbackTest(Base):
    def test_failing_source_leaves_nothing_half_written(self):
        db.upsert(self.conn, [row("a", "old1", out_tok=7), row("a", "old2", out_tok=8)])
        self.conn.commit()

        def scan_a(conn):
            db.upsert(conn, [row("a", "old1", out_tok=999), row("a", "new1", out_tok=1)])  # overwrite + add
            conn.execute("INSERT OR REPLACE INTO files VALUES ('a-file',1,1)")
            raise RuntimeError("boom /home/secret/path")

        results = self.run_all({"a": types.SimpleNamespace(scan=scan_a), "b": source("b", 2)})
        self.assertEqual(results, {"a": "err", "b": "ok"})
        self.assertEqual(self.rows("a"), [("old1", 7), ("old2", 8)])  # previous rows exactly as before
        self.assertEqual(len(self.rows("b")), 2)  # the other source kept its data
        self.assertEqual(self.committed("SELECT 1 FROM files WHERE path='a-file'"), [])
        meta = self.meta()
        self.assertRegex(meta["err:a"], ISO)  # recorded after the rollback, so it survived
        self.assertRegex(meta["ok:b"], ISO)
        self.assertFalse([v for v in meta.values() if "boom" in v or "secret" in v or "/" in v])
        self.assertEqual("a: RuntimeError\n", self.err.getvalue())

    def test_real_parser_helpers_do_not_commit_so_rollback_is_real(self):
        base = self.tmp / "claude"
        rec = {"type": "assistant", "timestamp": "2026-01-02T03:04:05Z", "sessionId": "s", "cwd": "/p",
               "message": {"id": "m1", "model": "x", "usage": {"input_tokens": 1, "output_tokens": 2}}}
        write_jsonl(base / "projects/a/1.jsonl", [rec])
        write_jsonl(base / "projects/a/2.jsonl", [{**rec, "message": {**rec["message"], "id": "m2"}}])
        calls = []

        def flaky_mark(conn, path):
            calls.append(path)
            if len(calls) == 2:
                raise OSError("disk went away")
            db.mark(conn, path)

        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(base)}), mock.patch.object(claude, "mark", flaky_mark):
            results = self.run_all({"claude": claude})
        self.assertEqual(len(calls), 2)  # file 1 was fully processed before file 2 failed
        self.assertEqual(results, {"claude": "err"})
        self.assertEqual(self.rows("claude"), [])
        self.assertEqual(self.committed("SELECT count(*) FROM files"), [(0,)])
        self.assertIn("err:claude", self.meta())

    def test_keyboard_interrupt_propagates_and_rolls_back(self):
        sources = {"a": source("a", 1), "b": source("b", 2, raises=KeyboardInterrupt())}
        with self.assertRaises(KeyboardInterrupt):
            self.run_all(sources)
        self.assertEqual(len(self.rows("a")), 1)  # finished before the interrupt: committed
        self.assertEqual(self.rows("b"), [])  # interrupted: nothing half-written
        self.assertFalse(self.conn.in_transaction)


class LastRunTest(Base):
    def test_every_normal_finish_stamps_last_run_even_when_all_unused(self):
        self.run_all({"a": absent(), "b": absent()})
        self.assertEqual(len(self.committed("SELECT value FROM meta WHERE key='last_run'")), 1)
        self.assertEqual(self.committed("SELECT 1 FROM meta WHERE key='last_ingest'"), [])

    def test_quiet_runs_stamp_it_too(self):
        self.run_all({"a": source("a", n=1)}, quiet=True)
        self.assertEqual(len(self.committed("SELECT 1 FROM meta WHERE key='last_run'")), 1)

    def test_keyboard_interrupt_leaves_it_unset(self):
        with self.assertRaises(KeyboardInterrupt):
            self.run_all({"a": source("a", n=1), "b": source("b", raises=KeyboardInterrupt())})
        self.assertEqual(self.committed("SELECT 1 FROM meta WHERE key='last_run'"), [])


class LastIngestTest(Base):
    def advanced(self, sources):
        db.meta_set(self.conn, "last_ingest", SENTINEL)
        self.conn.commit()
        self.run_all(sources)
        value = self.meta().get("last_ingest")
        if value != SENTINEL:
            self.assertRegex(value, ISO)
        return value != SENTINEL

    def test_matrix(self):
        boom = RuntimeError("x")
        cases = [
            ("ok + err", {"a": source("a", 1), "b": source("b", raises=boom)}, True),
            ("ok + unused", {"a": source("a", 1), "b": absent()}, True),
            ("all err", {"a": source("a", raises=boom), "b": source("b", raises=boom)}, False),
            ("all unused", {"a": absent(), "b": absent()}, False),
            ("err + unused", {"a": source("a", raises=boom), "b": absent()}, False),
            ("available but zero events", {"a": source("a", 0)}, True),
        ]
        for name, sources, want in cases:
            with self.subTest(name):
                self.assertEqual(self.advanced(sources), want)

    def test_outcomes_per_source(self):
        results = self.run_all({"a": source("a", 0), "b": absent(), "c": source("c", raises=ValueError())})
        self.assertEqual(results, {"a": "ok", "b": "unused", "c": "err"})


class RealSourcesTest(Base):
    def env(self, **dirs):
        names = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "data": "XDG_DATA_HOME", "agy": "HARNESSTAT_AGY_DIR"}
        return mock.patch.dict(os.environ, {names[k]: str(self.tmp / v) for k, v in dirs.items()})

    def test_existing_empty_location_is_ok_not_unused(self):
        (self.tmp / "claude/projects").mkdir(parents=True)
        with self.env(claude="claude"):
            self.assertEqual(self.run_all({"claude": claude}), {"claude": "ok"})
        self.assertIsNotNone(db.last_ingest(self.conn))
        self.assertIn("ok:claude", self.meta())

    def test_missing_location_is_unused_and_clears_old_status(self):
        db.record_run(self.conn, {"claude": "err"})
        db.record_run(self.conn, {"claude": "ok"})
        db.record_run(self.conn, {"claude": "err"})
        self.conn.commit()
        with self.env(claude="nope"):
            self.assertEqual(self.run_all({"claude": claude}), {"claude": "unused"})
        self.assertNotIn("ok:claude", self.meta())
        self.assertNotIn("err:claude", self.meta())

    def test_existing_but_unreadable_database_is_err_not_unused(self):
        path = self.tmp / "data/opencode/opencode.db"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"this is not a sqlite database")
        with self.env(data="data"):
            results = self.run_all({"opencode": opencode})
        self.assertEqual(results, {"opencode": "err"})
        self.assertIn("err:opencode", self.meta())
        self.assertNotIn("ok:opencode", self.meta())

    @unittest.skipIf(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs POSIX permissions, not root")
    def test_permission_denied_database_is_err(self):
        path = self.tmp / "data/opencode/opencode.db"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"")
        path.chmod(0)
        self.addCleanup(path.chmod, 0o600)
        with self.env(data="data"):
            self.assertEqual(self.run_all({"opencode": opencode}), {"opencode": "err"})

    @unittest.skipIf(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs POSIX permissions, not root")
    def test_permission_denied_root_is_err(self):
        root = self.tmp / "claude/projects"
        root.mkdir(parents=True)
        root.chmod(0)
        self.addCleanup(root.chmod, 0o700)
        with self.env(claude="claude"):
            self.assertEqual(self.run_all({"claude": claude}), {"claude": "err"})
        self.assertIn("err:claude", self.meta())
        self.assertNotIn("ok:claude", self.meta())

    def test_wrong_type_root_is_err(self):
        (self.tmp / "codex").mkdir()
        (self.tmp / "codex/sessions").write_text("a file, not a directory")
        with self.env(codex="codex"):
            self.assertEqual(self.run_all({"codex": codex}), {"codex": "err"})

    def test_wrong_type_database_is_err(self):
        (self.tmp / "data/opencode/opencode.db").mkdir(parents=True)
        with self.env(data="data"):
            self.assertEqual(self.run_all({"opencode": opencode}), {"opencode": "err"})

    def test_missing_database_and_agy_root_are_unused(self):
        with self.env(data="nope", agy="nope"):
            self.assertEqual(self.run_all({"opencode": opencode, "agy": agy}), {"opencode": "unused", "agy": "unused"})

    def test_opencode_closes_its_connection_when_the_query_fails(self):
        path = self.tmp / "data/opencode/opencode.db"
        path.parent.mkdir(parents=True)
        sqlite3.connect(path).close()  # valid database without the message table, so the query raises
        opened = []
        real = sqlite3.connect

        def spy(*a, **kw):
            opened.append(real(*a, **kw))
            return opened[-1]

        with self.env(data="data"), mock.patch.object(opencode.sqlite3, "connect", spy), \
                warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.assertEqual(self.run_all({"opencode": opencode}), {"opencode": "err"})
            gc.collect()
        self.assertEqual(len(opened), 1)
        with self.assertRaises(sqlite3.ProgrammingError):  # closed connections refuse to run anything
            opened[0].execute("SELECT 1")
        self.assertEqual([w for w in caught if issubclass(w.category, ResourceWarning)], [])


class RedactionTest(Base):
    def test_stderr_has_only_tool_and_exception_type(self):
        secrets = ("/home/x/secret", "C:\\Users\\x")
        for secret in secrets:
            with self.subTest(secret=secret):
                self.run_all({"claude": source("claude", raises=PermissionError(13, "denied", secret)),
                              "codex": source("codex", raises=ValueError(f"bad {secret}"))})
                self.assertEqual(self.err.getvalue(), "claude: PermissionError\ncodex: ValueError\n")


class NormalizationTest(Base):
    def test_missing_counters_are_stored_as_zero(self):
        """Locks what INSERT OR REPLACE used to do for NOT NULL columns. Says nothing about parsers."""
        db.upsert(self.conn, [{"tool": "t", "session_id": "s", "msg_id": "1", "ts": "2026-01-02 03:04:05", "in_tok": None}])
        got = self.conn.execute("SELECT in_tok, out_tok, cache_read, cache_write, reasoning, cost, project, model FROM events").fetchone()
        self.assertEqual(got, (0, 0, 0, 0, 0, None, None, None))


class SourceInfoTest(unittest.TestCase):
    def test_has_tokens(self):
        self.assertEqual({k: m.HAS_TOKENS for k, m in ingest.SOURCES.items()},
                         {"claude": True, "codex": True, "opencode": True, "agy": False})

    def test_tilde(self):
        home = Path(tempfile.mkdtemp())
        with mock.patch.object(Path, "home", return_value=home):
            self.assertEqual(db.tilde(home / "a" / "b"), "~/a/b")
            self.assertEqual(db.tilde(home), "~")
            outside = Path(tempfile.mkdtemp())
            self.assertEqual(db.tilde(outside), str(outside))

    def test_default_locations_use_tilde(self):
        with mock.patch.dict(os.environ):
            for k in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_DATA_HOME", "HARNESSTAT_AGY_DIR"):
                os.environ.pop(k, None)
            with mock.patch.object(Path, "home", return_value=Path(tempfile.mkdtemp())):
                got = {k: m.locations() for k, m in ingest.SOURCES.items()}
        self.assertEqual(got, {"claude": ["~/.claude/projects"], "codex": ["~/.codex/sessions"],
                               "opencode": ["~/.local/share/opencode/opencode.db"], "agy": ["~/.gemini/antigravity-cli"]})

    def test_locations_do_not_touch_the_filesystem(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/definitely/not/here"}):
            self.assertEqual(claude.locations(), [str(Path("/definitely/not/here/projects"))])


if __name__ == "__main__":
    unittest.main()
