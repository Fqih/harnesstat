import contextlib
import errno
import gc
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from harnesstat import brief, cli, db, ingest, ledger
from tests.test_brief import NOW, Base, ev, path_violations
from tests.test_cli import Isolated
from tests.test_ingest import write_jsonl

DASH = "\N{EM DASH}"
LOCATIONS = {"claude": ["~/.claude/projects"], "codex": ["~/.codex/sessions"], "opencode": ["~/.local/share/opencode/opencode.db"],
             "agy": ["~/.gemini/antigravity-cli"]}


def tool(requests, tokens):
    return {"requests": requests, "tokens_in_out": tokens, "tokens_share": 0.0}


def snapshot_doc(**over):
    return {"v": 1, "status": "ok", "period": {"days": 7, "from": "2026-12-12", "to": "2026-12-18"},
            "ingest": {"last_ingest": "2026-12-18T05:00:00Z", "failures": []}, "coverage": {"claude": {}},
            "tools": {"claude": tool(123456789, 600_000_000), "codex": tool(349, 250_000_000), "opencode": tool(83, 70_000_000)},
            "requests_by_tool": {"agy": 58, "claude": 123456789, "codex": 349, "opencode": 83}, "requests_only": {"agy": 58},
            "cost": {"status": "unpriced", "usd": None}, "unpriced_models": ["m"], "answer": "", **over}


SNAPSHOT = """\
harnesstat  2026-12-12 to 2026-12-18  (7 days, today included)

requests   123,457,279
tokens     920.0M in+out

claude     65%   600.0M   123,456,789 req
codex      27%   250.0M           349 req
opencode    8%    70.0M            83 req
agy          {d}        {d}            58 req   tokens not recorded

cost       {d}   no price for recorded models (~/.config/harnesstat/pricing.toml)

Tokens are input+output from local logs; cache not counted. Shares exclude agy.
Next: harnesstat serve
"""


class Stream(io.StringIO):
    """A stand-in for sys.stdout with a chosen encoding, tty-ness and failure mode."""

    def __init__(self, tty=False, encoding="utf-8", write_error=None, flush_error=None):
        super().__init__()
        self._tty, self._encoding, self.write_error, self.flush_error = tty, encoding, write_error, flush_error

    encoding = property(lambda self: self._encoding)

    def isatty(self):
        return self._tty

    def write(self, text):
        if self.write_error:
            raise self.write_error
        return super().write(text)

    def flush(self):
        if self.flush_error:
            raise self.flush_error


class RenderTest(unittest.TestCase):
    now = datetime(2026, 12, 18, 6, tzinfo=timezone.utc)

    def setUp(self):  # the default pricing location, under a pretend home folder
        self.home = Path(tempfile.mkdtemp())
        env = {k: v for k, v in os.environ.items() if k not in ("HARNESSTAT_PRICING", "XDG_CONFIG_HOME")}
        for patcher in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(Path, "home", return_value=self.home)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_hint_follows_the_pricing_file_in_use(self):
        self.assertEqual(ledger.pricing_hint(), "~/.config/harnesstat/pricing.toml")
        with mock.patch.dict(os.environ, {"HARNESSTAT_PRICING": str(self.home / "custom" / "p.toml")}):
            self.assertEqual(ledger.pricing_hint(), "~/custom/p.toml")
            self.assertIn("(~/custom/p.toml)\n", ledger.render(snapshot_doc(), self.now, "utf-8")[0])
        outside = str(Path(tempfile.mkdtemp()) / "p.toml")
        with mock.patch.dict(os.environ, {"HARNESSTAT_PRICING": outside}):
            self.assertEqual(ledger.pricing_hint(), outside)

    def test_layout_snapshot_with_nine_digit_numbers_and_the_longest_name(self):
        text, shown = ledger.render(snapshot_doc(), self.now, "utf-8")
        self.assertEqual(text, SNAPSHOT.format(d=DASH))
        self.assertFalse(shown)

    def test_stream_that_cannot_show_the_dash_gets_a_hyphen(self):
        text, _ = ledger.render(snapshot_doc(), self.now, "cp932")
        self.assertEqual(text, SNAPSHOT.format(d="-"))
        self.assertNotIn(DASH, text)

    def test_first_run_line_sits_above_next(self):
        text, shown = ledger.render(snapshot_doc(), self.now, "utf-8", first_run=True)
        self.assertTrue(shown)
        self.assertIn(f"{ledger.FIRST_RUN}\nNext: harnesstat serve\n", text)

    def test_short_numbers(self):
        self.assertEqual([ledger.short(n) for n in (0, 999, 1000, 1234, 999_949, 999_950, 1_800_000, 2_600_000_000)],
                         ["0", "999", "1.0K", "1.2K", "999.9K", "1.0M", "1.8M", "2.6B"])

    def test_dash_does_not_touch_the_stream(self):
        self.assertEqual((ledger.dash("utf-8"), ledger.dash("cp932"), ledger.dash(None), ledger.dash("nope")), (DASH, "-", "-", "-"))

    def test_cost_line_comes_only_from_cost_status(self):
        cases = {("priced", 12.5): "cost       $12.50", ("partial", None): f"cost       {DASH}   (some models unpriced)",
                 ("unpriced", None): f"cost       {DASH}   no price for recorded models (~/.config/harnesstat/pricing.toml)"}
        for status in ("ok", "partial", "stale"):  # the top-level status must not change the cost line
            for (cost_status, usd), line in cases.items():
                with self.subTest(status=status, cost=cost_status):
                    doc = snapshot_doc(status=status, cost={"status": cost_status, "usd": usd})
                    self.assertIn(line + "\n", ledger.render(doc, self.now, "utf-8")[0])

    def test_no_tokens_recorded_shows_dashes_and_no_percentages(self):
        doc = snapshot_doc(tools={"claude": tool(4, 0)}, requests_by_tool={"claude": 4}, requests_only={})
        text, _ = ledger.render(doc, self.now, "utf-8")
        self.assertNotIn("%", text)
        self.assertIn(f"tokens     {DASH}\n", text)
        self.assertIn(f"\nclaude     {DASH}   {DASH}   4 req\n", text)
        self.assertNotIn("Shares exclude", text)

    def test_empty_states_never_ask_for_locations_unless_there_are_no_logs(self):
        boom = mock.Mock(side_effect=AssertionError("locations must not be read here"))
        for doc in (snapshot_doc(requests_by_tool={}, tools={}, requests_only={}),
                    {"v": 1, "status": "not_initialized", "answer": "ingest failed: claude, codex"}):
            ledger.render(doc, self.now, "utf-8", locations=boom)
            ledger.render(snapshot_doc(), self.now, "utf-8", locations=boom)
        boom.assert_not_called()


class StatusLineTest(Base):
    def lines(self, now=NOW):
        out = brief.build(self.conn, 7, now)
        return ledger.render(out, now, "utf-8")[0].splitlines()

    def test_ok_has_no_status_line(self):
        self.seed([ev("claude", "1", in_tok=5)])
        self.assertEqual(self.lines()[1], "")

    def test_partial_stale_and_both(self):
        self.seed([ev("claude", "1", in_tok=5)], results={"claude": "ok", "agy": "err"})
        self.assertEqual(self.lines()[1], "partial: agy failed")
        self.assertEqual(self.lines(NOW + timedelta(hours=8))[1], "partial: agy failed; data 9h old")
        self.conn.execute("DELETE FROM meta WHERE key LIKE 'err:%'")
        self.conn.commit()
        self.assertEqual(self.lines(NOW + timedelta(hours=8))[1], "data 9h old")

    def test_percents_match_the_brief_answer(self):
        self.seed([ev("claude", "1", in_tok=2500), ev("codex", "1", in_tok=17500)])  # 12.5% and 87.5%
        out = brief.build(self.conn, 7, NOW)
        text = ledger.render(out, NOW, "utf-8")[0]
        shown = dict(re.findall(r"^(\w+)\s+(\d+)%", text, re.M))
        said = dict((t, p) for t, p in re.findall(r"(\w+) (\d+)%", out["answer"]))
        self.assertEqual(shown, said)
        self.assertEqual(shown, {"codex": "88", "claude": "13"})  # half up; round() would say 12

    def test_ledger_has_no_paths_or_names_except_the_pricing_hint(self):
        secrets = ("/home/x/secret", "C:\\Users\\x", "sess-key-123")
        self.seed([ev("claude", "1", in_tok=5, project=secrets[0], session_id=secrets[2]), ev("codex", "1", in_tok=7, project=secrets[1]),
                   ev("agy", "1", project=secrets[0])])
        text = ledger.render(brief.build(self.conn, 7, NOW), NOW, "utf-8")[0]
        for secret in secrets:
            self.assertNotIn(secret, text)
        marked = [line for line in text.splitlines() if "/" in line or "~" in line or "\\" in line]
        self.assertEqual(len(marked), 1)
        self.assertTrue(marked[0].endswith(f"({ledger.pricing_hint()})"))
        self.assertEqual(path_violations({"x": text.replace(ledger.pricing_hint(), "")}), [])

    def test_empty_window_with_history_prints_the_status_line_then_one_message(self):
        self.seed([ev("claude", "1", ts="2025-06-01 10:00:00", in_tok=5)], results={"claude": "ok", "agy": "err"})
        out = brief.build(self.conn, 7, NOW)
        text = ledger.render(out, NOW, "utf-8", locations=mock.Mock(side_effect=AssertionError))[0]
        self.assertEqual(text, "partial: agy failed\nNo recorded activity in the last 7 days.\n")

    def test_empty_window_without_problems_is_one_line(self):
        self.seed([ev("claude", "1", ts="2025-06-01 10:00:00", in_tok=5)])
        text = ledger.render(brief.build(self.conn, 7, NOW), NOW, "utf-8")[0]
        self.assertEqual(text, "No recorded activity in the last 7 days.\n")

    def test_zero_logs_after_a_successful_ingest_lists_where_it_looked(self):
        db.record_run(self.conn, {"claude": "ok"}, now=NOW)
        self.conn.commit()
        text = ledger.render(brief.build(self.conn, 7, NOW), NOW, "utf-8", locations=lambda: LOCATIONS)[0]
        lines = text.splitlines()
        self.assertEqual(lines[0], "No supported logs found. Run a supported CLI, then retry.")
        self.assertEqual(lines[1:], ["  claude    ~/.claude/projects", "  codex     ~/.codex/sessions",
                                     "  opencode  ~/.local/share/opencode/opencode.db", "  agy       ~/.gemini/antigravity-cli"])
        self.assertNotIn("Next:", text)

    def test_no_event_screens_show_no_age_whatever_the_last_run_says(self):
        old = NOW - timedelta(hours=10)
        for results in ({"claude": "unused"}, {"claude": "ok", "codex": "err"}, {"claude": "err"}):
            with self.subTest(results=results):
                self.conn.execute("DELETE FROM meta")
                db.record_run(self.conn, results, now=old)
                self.conn.commit()
                text = ledger.render(brief.build(self.conn, 7, NOW), NOW, "utf-8", locations=lambda: LOCATIONS)[0]
                self.assertNotIn("old", text)
                self.assertNotIn("never ingested", text)

    def test_events_with_no_last_ingest_show_unknown_age(self):
        self.seed([ev("claude", "1", in_tok=5)], ingested=None)
        self.assertEqual(self.lines()[1], "data age unknown")

    def test_all_sources_failed_prints_the_answer_not_the_no_logs_message(self):
        db.record_run(self.conn, {"claude": "err", "codex": "err"}, now=NOW)
        self.conn.commit()
        text = ledger.render(brief.build(self.conn, 7, NOW), NOW, "utf-8", locations=lambda: LOCATIONS)[0]
        self.assertEqual(text, "ingest failed: claude, codex\n")


class CliBase(Isolated):
    def setUp(self):
        super().setUp()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rec = {"type": "assistant", "timestamp": now, "sessionId": "s", "cwd": "/p",
               "message": {"id": "m1", "model": "x", "usage": {"input_tokens": 3, "output_tokens": 4}}}
        write_jsonl(self.tmp / "claude/projects/a/s.jsonl", [rec])  # inside the 7-day window, unlike Isolated's own log

    def go(self, *args, **stream):
        out, err = Stream(**stream), io.StringIO()
        code = None
        with mock.patch("sys.stdout", out), contextlib.redirect_stderr(err):
            try:
                cli.main(list(args))
            except SystemExit as exc:
                code = exc.code
        return out.getvalue(), err.getvalue(), code

    def onboarded(self):
        if not db.db_path().exists():
            return None
        conn = sqlite3.connect(db.db_path())
        try:
            return conn.execute("SELECT value FROM meta WHERE key='onboarded'").fetchone()
        finally:
            conn.close()


class DispatchTest(CliBase):
    def test_no_arguments_print_the_ledger(self):
        out, err, code = self.go()
        self.assertTrue(out.startswith("harnesstat  "), out)
        self.assertIn("claude", out)
        self.assertEqual((err, code), ("", None))

    def test_profile_still_prints_the_character_card(self):
        with mock.patch.object(cli, "run_ledger") as run_ledger:
            out, _, _ = self.go("profile", "--no-ingest")
        run_ledger.assert_not_called()
        self.assertFalse(out.startswith("harnesstat  "))

    def test_no_arguments_go_through_run_ledger(self):
        with mock.patch.object(cli, "run_ledger") as run_ledger:
            self.go()
        run_ledger.assert_called_once()

    def test_top_level_no_ingest_applies_to_other_commands_too(self):
        with mock.patch.object(cli.ingest, "run_all") as run_all:
            self.go("--no-ingest", "week", "--json")
        run_all.assert_not_called()

    def test_ledger_ingests_like_every_command(self):
        with mock.patch.object(cli.ingest, "run_all", wraps=ingest.run_all) as spy:
            self.go()
        self.assertEqual(spy.call_count, 1)
        self.assertIn("last_ingest", self.meta())

    def test_no_ingest_with_no_database_creates_nothing_and_says_so(self):
        out, err, code = self.go("--no-ingest", tty=True)
        self.assertEqual((out, err, code), ("Not initialized. Run harnesstat ingest.\n", "", None))
        self.assertEqual(list(self.tmp.glob("u.db*")), [])

    def test_failing_source_reports_only_its_type(self):
        def scan(conn):
            raise PermissionError(13, "denied", "/home/x/secret")
        with mock.patch.dict(ingest.SOURCES, {"claude": types.SimpleNamespace(scan=scan)}, clear=True):
            out, err, _ = self.go()
        self.assertEqual((out, err), ("ingest failed: claude\n", "claude: PermissionError\n"))

    def test_all_sources_failing_is_not_the_no_logs_screen(self):
        def scan(conn):
            raise OSError("x")
        failing = types.SimpleNamespace(scan=scan)
        with mock.patch.dict(ingest.SOURCES, {"claude": failing, "codex": failing}, clear=True):
            out, _, code = self.go()
        self.assertEqual((out, code), ("ingest failed: claude, codex\n", None))
        self.assertNotIn("No supported logs found", out)

    def test_zero_logs_everywhere_lists_each_source_and_has_no_next_line(self):
        (self.tmp / "claude/projects/a/s.jsonl").unlink()  # a claude folder that exists but is empty: ingest ok, no events
        out, _, code = self.go()
        self.assertEqual(code, None)
        self.assertTrue(out.startswith("No supported logs found. Run a supported CLI, then retry.\n"), out)
        for name, mod in ingest.SOURCES.items():
            self.assertIn(f"{name}", out)
            self.assertIn(mod.locations()[0], out)
        self.assertNotIn("Next:", out)

    def test_fresh_machine_with_no_logs_at_all_gets_the_locations_screen(self):
        shutil.rmtree(self.tmp / "claude")  # nothing exists anywhere: every source is unused
        out, err, code = self.go()
        self.assertEqual((err, code), ("", None))
        self.assertTrue(out.startswith("No supported logs found. Run a supported CLI, then retry.\n"), out)
        self.assertNotIn("Not initialized", out)
        self.assertNotIn("Next:", out)
        for mod in ingest.SOURCES.values():
            self.assertIn(mod.locations()[0], out)

    def test_events_and_a_run_where_everything_failed_still_show_the_data(self):
        self.go()

        def scan(conn):
            raise OSError("x")
        with mock.patch.dict(ingest.SOURCES, {"claude": types.SimpleNamespace(scan=scan)}, clear=True):
            out, _, _ = self.go()
        lines = out.splitlines()
        self.assertEqual(lines[1], "partial: claude failed")
        self.assertIn("requests   1", out)
        self.assertIn("Next: harnesstat serve", out)

    def test_unreadable_database_goes_to_stderr_with_exit_1(self):
        db.db_path().write_bytes(b"this is not a sqlite database" * 40)
        for args in ((), ("--no-ingest",)):
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                out, err, code = self.go(*args)
                gc.collect()
            self.assertEqual((out, err, code), ("", "Database unreadable (DatabaseError).\n", 1))
            self.assertEqual([w for w in caught if issubclass(w.category, ResourceWarning)], [])

    def test_no_projects_or_paths_in_the_ledger(self):
        out, _, _ = self.go()
        self.assertNotIn("/p", out.replace(ledger.pricing_hint(), ""))
        self.assertEqual([line for line in out.splitlines() if "/" in line or "~" in line], [
            f"cost       {DASH}   no price for recorded models ({ledger.pricing_hint()})"])


class FirstRunTest(CliBase):
    def test_pipe_never_sets_onboarded_and_omits_the_line(self):
        out, _, _ = self.go(tty=False)
        self.assertNotIn(ledger.FIRST_RUN, out)
        self.assertIsNone(self.onboarded())

    def test_terminal_prints_once_and_remembers(self):
        out, _, _ = self.go(tty=True)
        self.assertIn(f"{ledger.FIRST_RUN}\nNext: harnesstat serve\n", out)
        self.assertEqual(self.onboarded(), ("1",))
        again, _, _ = self.go(tty=True)
        self.assertNotIn(ledger.FIRST_RUN, again)
        self.assertIn("Next: harnesstat serve", again)

    def test_a_crash_while_printing_does_not_set_it(self):
        with self.assertRaises(RuntimeError):
            self.go(tty=True, write_error=RuntimeError("boom"))
        self.assertIsNone(self.onboarded())

    def test_broken_pipe_on_flush_does_not_set_it(self):
        out, err, code = self.go(tty=True, flush_error=BrokenPipeError())
        self.assertEqual((err, code), ("", 0))
        self.assertIsNone(self.onboarded())

    def test_no_ingest_prints_the_line_but_stays_read_only(self):
        self.go()  # a database with data, not onboarded (a pipe does not count)
        before = (db.db_path().read_bytes(), db.db_path().stat().st_mtime_ns)
        out, _, _ = self.go("--no-ingest", tty=True)
        self.assertIn(ledger.FIRST_RUN, out)
        self.assertIsNone(self.onboarded())
        self.assertEqual((db.db_path().read_bytes(), db.db_path().stat().st_mtime_ns), before)

    def test_empty_states_never_set_it(self):
        def scan(conn):
            raise OSError("x")
        with mock.patch.dict(ingest.SOURCES, {"claude": types.SimpleNamespace(scan=scan)}, clear=True):
            out, _, _ = self.go(tty=True)  # not_initialized, database exists
        self.assertNotIn(ledger.FIRST_RUN, out)
        self.assertIsNone(self.onboarded())
        (self.tmp / "claude/projects/a/s.jsonl").unlink()
        out, _, _ = self.go(tty=True)  # no logs anywhere
        self.assertNotIn(ledger.FIRST_RUN, out)
        self.assertIsNone(self.onboarded())

    def test_window_without_activity_never_sets_it(self):
        self.go()
        conn = db.connect()
        conn.execute("UPDATE events SET ts='2020-01-01 00:00:00', offset_minutes=0")
        conn.commit()
        conn.close()
        out, _, _ = self.go("--no-ingest", tty=True)
        self.assertEqual(out, "No recorded activity in the last 7 days.\n")
        self.go(tty=True)
        self.assertIsNone(self.onboarded())

    def test_remembering_does_not_depend_on_the_output_encoding(self):
        out, _, _ = self.go(tty=True, encoding="cp932")
        self.assertIn(ledger.FIRST_RUN, out)
        self.assertNotIn(DASH, out)
        self.assertEqual(self.onboarded(), ("1",))


ROOT = Path(__file__).resolve().parent.parent
CHILD = "import sys; sys.stdin.readline(); from harnesstat import cli; cli.main([])"


class BrokenPipeTest(CliBase):
    def run_child(self, code=CHILD):
        proc = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        proc.stdout.close()  # the reader leaves first; the child is still waiting on stdin, so it cannot write before this
        proc.stdin.write(b"\n")
        proc.stdin.close()
        err = proc.stderr.read()
        proc.stderr.close()
        return proc.wait(timeout=120), err.decode(errors="replace")

    def test_reader_that_left_is_not_an_error(self):
        self.assertEqual(self.run_child(), (0, ""))

    def test_without_redirecting_fd_1_python_complains(self):  # proves the child really hits the broken pipe
        code = CHILD.replace("cli.main([])", "cli.drop_stdout = lambda: None; cli.main([])")
        status, err = self.run_child(code)
        self.assertTrue(status != 0 or "BrokenPipeError" in err or "Errno" in err, (status, err))

    def test_brief_reader_that_left_is_not_an_error_either(self):
        for args in ("['brief', '--json']", "['brief']"):
            with self.subTest(args=args):
                code = CHILD.replace("cli.main([])", f"cli.main({args})")
                self.assertEqual(self.run_child(code), (0, ""))

    def test_brief_without_redirecting_fd_1_python_complains(self):
        code = CHILD.replace("cli.main([])", "cli.drop_stdout = lambda: None; cli.main(['brief'])")
        status, err = self.run_child(code)
        self.assertTrue(status != 0 or "Errno" in err or "BrokenPipeError" in err, (status, err))

    def test_stdout_object_is_left_alone(self):
        for args in ([], ["brief", "--json"]):
            out = Stream(tty=False, flush_error=BrokenPipeError())
            with mock.patch("sys.stdout", out), mock.patch.object(cli.os, "dup2") as dup2, self.assertRaises(SystemExit) as ctx:
                cli.main(args)
            self.assertEqual(ctx.exception.code, 0)
            dup2.assert_not_called()  # a stand-in stream has no file descriptor to redirect

    def test_windows_einval_exits_quietly_for_ledger_and_brief_but_posix_einval_is_an_error(self):
        for args in ([], ["brief", "--json"]):
            with self.subTest(args=args):
                with mock.patch.object(cli, "ON_WINDOWS", True):
                    out, err, code = self.go(*args, flush_error=OSError(errno.EINVAL, "Invalid argument"))
                self.assertEqual((err, code), ("", 0))
                with mock.patch.object(cli, "ON_WINDOWS", False), self.assertRaises(OSError):
                    self.go(*args, flush_error=OSError(errno.EINVAL, "Invalid argument"))

    def test_other_os_errors_are_not_swallowed(self):
        for args in ([], ["brief"]):
            with self.assertRaises(OSError):
                self.go(*args, flush_error=PermissionError(errno.EACCES, "no"))

    def test_windows_style_einval_counts_only_on_windows(self):
        exc = OSError(errno.EINVAL, "Invalid argument")
        with mock.patch.object(cli, "ON_WINDOWS", True):
            self.assertTrue(cli.broken_pipe(exc))
        with mock.patch.object(cli, "ON_WINDOWS", False):
            self.assertFalse(cli.broken_pipe(exc))
        self.assertTrue(cli.broken_pipe(BrokenPipeError()))
        self.assertFalse(cli.broken_pipe(PermissionError(errno.EACCES, "no")))


if __name__ == "__main__":
    unittest.main()
