import contextlib
import gc
import io
import json
import re
import socket
import tempfile
import types
import unittest
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from harnesstat import brief, cli, db, ingest
from tests.test_cli import Isolated

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
STAMP = "%Y-%m-%dT%H:%M:%SZ"
FULL = {"v": int, "status": str, "period": dict, "ingest": dict, "coverage": dict, "tools": dict,
        "requests_by_tool": dict, "requests_only": dict, "cost": dict, "unpriced_models": list, "answer": str}
SHORT = {"v": int, "status": str, "answer": str}
NESTED = {
    "period": {"days": int, "from": str, "to": str},
    "ingest": {"last_ingest": (str, type(None)), "failures": list},
    "cost": {"status": str, "usd": (float, type(None))},
}
PER = {"coverage": {"first_log": str, "days_with_logs": int, "days_in_period": int},
       "tools": {"requests": int, "tokens_in_out": int, "tokens_share": float}}


def shape(case, doc, spec):
    case.assertEqual(set(doc), set(spec))
    for key, kind in spec.items():
        case.assertIsInstance(doc[key], kind, key)
        case.assertIsNot(type(doc[key]), bool)


def validate(case, doc):
    """Hand-written schema check: exact key sets and types, for every status."""
    case.assertIn(doc["status"], {"error", "not_initialized", "partial", "stale", "ok"})
    if doc["status"] in ("error", "not_initialized"):
        return shape(case, doc, SHORT)
    shape(case, doc, FULL)
    for key, spec in NESTED.items():
        case.assertEqual(set(doc[key]), set(spec))
        for k, kind in spec.items():
            case.assertIsInstance(doc[key][k], kind, f"{key}.{k}")
    for key, spec in PER.items():
        for tool, entry in doc[key].items():
            case.assertEqual(set(entry), set(spec), tool)
            for k, kind in spec.items():
                case.assertIsInstance(entry[k], kind, f"{key}.{tool}.{k}")
    for key in ("requests_by_tool", "requests_only"):
        case.assertTrue(all(isinstance(v, int) for v in doc[key].values()))
    case.assertIn(doc["cost"]["status"], {"unpriced", "partial", "priced"})
    if doc["cost"]["status"] != "priced":
        case.assertIsNone(doc["cost"]["usd"])


def ev(tool, msg, ts="2026-01-09 10:00:00", **kw):
    return {"tool": tool, "session_id": "s", "msg_id": msg, "ts": ts, "model": "m-a", "offset_minutes": 0, **kw}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conn = db.connect(self.tmp / "u.db")
        self.addCleanup(self.conn.close)
        for patcher in (mock.patch("harnesstat.db.offset_for", return_value=0),
                        mock.patch.dict("os.environ", {"HARNESSTAT_PRICING": str(self.tmp / "pricing.toml")})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def seed(self, rows, ingested=NOW - timedelta(hours=1), results=None):
        db.upsert(self.conn, rows)
        if ingested:
            db.record_run(self.conn, results or {"claude": "ok"}, now=ingested)
        self.conn.commit()

    def build(self, days=7, now=NOW):
        out = brief.build(self.conn, days, now)
        validate(self, out)
        return out

    def prices(self, text):
        (self.tmp / "pricing.toml").write_text(text)


class StatusTest(Base):
    def test_every_status_has_the_exact_schema(self):
        self.assertEqual(brief.build(None, 7, NOW)["status"], "not_initialized")
        validate(self, brief.build(None, 7, NOW))
        self.seed([ev("claude", "1", in_tok=5)])
        self.assertEqual(self.build()["status"], "ok")
        self.assertEqual(self.build(now=NOW + timedelta(hours=9))["status"], "stale")
        db.record_run(self.conn, {"agy": "err"}, now=NOW)
        self.conn.commit()
        self.assertEqual(self.build()["status"], "partial")

    def test_no_database_or_empty_never_ingested_is_not_initialized(self):
        for conn in (None, self.conn):
            out = brief.build(conn, 7, NOW)
            self.assertEqual(out["status"], "not_initialized")
            self.assertEqual(set(out), {"v", "status", "answer"})

    def test_ingested_but_no_events_is_ok_with_its_own_answer(self):
        db.record_run(self.conn, {"claude": "ok"}, now=NOW - timedelta(hours=1))
        self.conn.commit()
        out = self.build()
        self.assertEqual((out["status"], out["answer"]), ("ok", "No supported logs found."))

    def test_stale_boundary_is_strictly_older_than_six_hours(self):
        self.seed([ev("claude", "1", in_tok=5)], ingested=NOW - brief.STALE_AFTER)
        self.assertEqual(self.build()["status"], "ok")
        db.record_run(self.conn, {"claude": "ok"}, now=NOW - brief.STALE_AFTER - timedelta(seconds=1))
        self.conn.commit()
        out = self.build()
        self.assertEqual(out["status"], "stale")
        self.assertTrue(out["answer"].endswith(
            "Data is stale (last ingest 2026-01-10T05:59:59Z); run harnesstat brief --refresh."))

    def test_events_with_no_last_ingest_are_stale(self):
        self.seed([ev("claude", "1", in_tok=5)], ingested=None)
        out = self.build()
        self.assertEqual((out["status"], out["ingest"]["last_ingest"]), ("stale", None))

    def test_partial_and_stale_are_both_in_the_answer(self):
        self.seed([ev("claude", "1", in_tok=5)], ingested=NOW - timedelta(hours=9), results={"claude": "ok", "agy": "err"})
        out = self.build()
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["ingest"]["failures"], ["agy"])
        self.assertTrue(out["answer"].startswith("partial: agy failed; data 9h old. claude 100% (recorded tokens)"))

    def test_partial_alone_does_not_claim_stale(self):
        self.seed([ev("claude", "1", in_tok=5)], results={"claude": "ok", "agy": "err"})
        self.assertEqual(self.build()["answer"], "partial: agy failed. claude 100% (recorded tokens)")


class UnitsTest(Base):
    def test_agy_is_requests_only_and_never_in_token_shares(self):
        self.seed([ev("claude", "1", in_tok=2000, out_tok=1000, cache_read=999999), ev("codex", "1", in_tok=500, out_tok=500),
                   *[ev("agy", str(i)) for i in range(58)]])
        out = self.build()
        self.assertEqual(sorted(out["tools"]), ["claude", "codex"])
        self.assertEqual(out["tools"]["claude"], {"requests": 1, "tokens_in_out": 3000, "tokens_share": 0.75})
        self.assertEqual(out["tools"]["codex"]["tokens_share"], 0.25)
        self.assertEqual(out["requests_only"], {"agy": 58})
        self.assertEqual(out["requests_by_tool"], {"agy": 58, "claude": 1, "codex": 1})
        self.assertEqual(out["answer"], "claude 75%, codex 25% (recorded tokens); agy 58 req, tokens unavailable")

    def test_only_agy_has_no_percentages(self):
        self.seed([ev("agy", "1"), ev("agy", "2")])
        self.assertEqual(self.build()["answer"], "agy 2 req, tokens unavailable")

    def test_ties_sort_by_name_and_percents_round_half_up(self):
        self.seed([ev("opencode", "1", in_tok=5), ev("codex", "1", in_tok=5)])
        self.assertEqual(self.build()["answer"], "codex 50%, opencode 50% (recorded tokens)")
        db_rows = [ev("claude", "2", in_tok=1), ev("codex", "2", in_tok=7)]  # 12.5% and 87.5%, not forced to 100
        self.conn.execute("DELETE FROM events")
        self.seed(db_rows)
        self.assertEqual(self.build()["answer"], "codex 88%, claude 13% (recorded tokens)")

    def test_no_activity_in_window(self):
        self.seed([ev("claude", "1", ts="2025-06-01 10:00:00", in_tok=5)])
        out = self.build()
        self.assertEqual((out["answer"], out["tools"], out["requests_by_tool"]), ("No activity in the last 7 days.", {}, {}))
        self.assertEqual(out["coverage"]["claude"]["days_with_logs"], 0)


class PercentTest(Base):
    def test_pct_rounds_half_up_from_integers(self):
        self.assertEqual([brief.pct(1, 3), brief.pct(2, 3), brief.pct(2499, 20000), brief.pct(2500, 20000)], [33, 67, 12, 13])

    def test_answer_uses_raw_counts_not_the_rounded_share(self):
        self.seed([ev("claude", "1", in_tok=2499), ev("codex", "1", in_tok=17501)])
        out = self.build()
        self.assertEqual(out["tools"]["claude"]["tokens_share"], 0.125)  # rounded to 4 decimals; a percent taken from this would be 13
        self.assertEqual(out["answer"], "codex 88%, claude 12% (recorded tokens)")

    def test_requests_without_any_tokens_have_no_percentages(self):
        self.seed([ev("claude", "1"), ev("claude", "2"), ev("codex", "1")])
        out = self.build()
        self.assertEqual(out["answer"], "claude 2 req, codex 1 req, tokens unavailable")
        self.assertEqual([t["tokens_share"] for t in out["tools"].values()], [0.0, 0.0])
        self.assertNotIn("%", out["answer"])

    def test_zero_token_tool_next_to_agy_has_no_percentages(self):
        self.seed([ev("claude", "1"), ev("agy", "1")])
        self.assertEqual(self.build()["answer"], "agy 1 req, claude 1 req, tokens unavailable")


class LastRunTest(Base):
    def test_fresh_machine_where_nothing_exists_is_ok_not_uninitialized(self):
        db.record_run(self.conn, {"claude": "unused", "codex": "unused", "opencode": "unused", "agy": "unused"}, now=NOW)
        self.conn.commit()
        out = self.build()
        self.assertEqual((out["status"], out["answer"], out["ingest"]), ("ok", "No supported logs found.", {"last_ingest": None, "failures": []}))

    def test_no_events_and_never_ran_is_not_initialized(self):
        self.assertEqual(self.build()["status"], "not_initialized")

    def test_no_events_and_every_source_failed_names_the_tools(self):
        db.record_run(self.conn, {"claude": "err", "codex": "err", "agy": "unused"}, now=NOW)
        self.conn.commit()
        self.assertEqual(self.build()["answer"], "ingest failed: claude, codex")

    def test_no_events_with_one_failure_and_one_success_is_partial(self):
        db.record_run(self.conn, {"claude": "ok", "codex": "err"}, now=NOW)
        self.conn.commit()
        out = self.build()
        self.assertEqual((out["status"], out["answer"]), ("partial", "partial: codex failed. No supported logs found."))
        db.record_run(self.conn, {"claude": "err", "codex": "err"}, now=NOW + timedelta(minutes=1))  # the other form: every source failed
        self.conn.commit()
        out = self.build()
        self.assertEqual((out["status"], out["answer"]), ("not_initialized", "ingest failed: claude, codex"))

    def test_events_and_latest_run_failed_everywhere_is_partial_never_not_initialized(self):
        self.seed([ev("claude", "1", in_tok=5)], ingested=NOW - timedelta(hours=1))
        db.record_run(self.conn, {"claude": "err", "codex": "err"}, now=NOW)
        self.conn.commit()
        out = self.build()
        self.assertEqual((out["status"], out["tools"]["claude"]["tokens_in_out"]), ("partial", 5))
        self.assertEqual(out["answer"], "partial: claude, codex failed. claude 100% (recorded tokens)")
        old = self.build(now=NOW + timedelta(hours=8))
        self.assertTrue(old["answer"].startswith("partial: claude, codex failed; data 9h old. claude 100%"))

    def test_legacy_database_with_events_and_no_run_is_stale(self):
        self.seed([ev("claude", "1", in_tok=5)], ingested=None)
        self.assertIsNone(db.last_run(self.conn))
        self.assertEqual(self.build()["status"], "stale")

    def test_no_events_never_age_the_data_whatever_the_last_run_says(self):
        old = NOW - timedelta(hours=10)
        for results, status, answer in (({"claude": "unused"}, "ok", "No supported logs found."),
                                        ({"claude": "ok", "codex": "err"}, "partial", "partial: codex failed. No supported logs found."),
                                        ({"claude": "err", "codex": "err"}, "not_initialized", "ingest failed: claude, codex")):
            with self.subTest(results=results):
                self.conn.execute("DELETE FROM meta")
                db.record_run(self.conn, results, now=old)
                self.conn.commit()
                out = self.build()
                self.assertEqual((out["status"], out["answer"]), (status, answer))
                self.assertNotIn("old", out["answer"])
                self.assertNotIn("stale", out["answer"].lower())

    def test_events_with_no_last_ingest_say_the_age_is_unknown_and_invent_none(self):
        self.seed([ev("claude", "1", in_tok=5)], ingested=None)
        out = self.build()
        self.assertEqual((out["status"], out["answer"]), ("stale", "claude 100% (recorded tokens). Data age unknown; run harnesstat brief --refresh."))
        db.record_run(self.conn, {"claude": "unused", "agy": "err"}, now=NOW)  # a run happened, but no success to date the data by
        self.conn.commit()
        out = self.build()
        self.assertEqual(out["answer"], "partial: agy failed; data age unknown. claude 100% (recorded tokens). Run harnesstat brief --refresh.")
        self.assertNotIn("never", out["answer"])

    def test_events_age_comes_from_last_ingest_only(self):
        self.seed([ev("claude", "1", in_tok=5)], ingested=NOW - timedelta(hours=9), results={"claude": "ok", "agy": "err"})
        db.record_run(self.conn, {"agy": "err"}, now=NOW)  # a fresh run that succeeded nowhere must not make the data look new
        self.conn.commit()
        self.assertEqual(self.build()["answer"], "partial: agy failed; data 9h old. claude 100% (recorded tokens). Run harnesstat brief --refresh.")

    def test_last_run_is_never_in_the_output(self):
        self.seed([ev("claude", "1", in_tok=5)])
        db.record_run(self.conn, {"claude": "ok"}, now=NOW)
        self.conn.commit()
        out = self.build()
        self.assertNotIn("last_run", json.dumps(out))
        self.assertEqual(set(out), set(FULL))


class AllFailedTest(Base):
    def test_first_ingest_failing_everywhere_names_the_tools_only(self):
        db.record_run(self.conn, {"claude": "err", "codex": "err", "agy": "unused"}, now=NOW)
        self.conn.commit()
        out = self.build()
        self.assertEqual(out, {"v": 1, "status": "not_initialized", "answer": "ingest failed: claude, codex"})

    def test_one_source_ok_with_no_events_is_not_all_failed(self):
        db.record_run(self.conn, {"claude": "ok", "codex": "err"}, now=NOW)
        self.conn.commit()
        out = self.build(now=NOW)
        self.assertEqual((out["status"], out["answer"]), ("partial", "partial: codex failed. No supported logs found."))


class CostTest(Base):
    def setUp(self):
        super().setUp()
        self.seed([ev("claude", "1", in_tok=1_000_000), ev("claude", "2", in_tok=1_000_000, model="m-b")])

    def test_unpriced_when_no_price_matches(self):
        out = self.build()
        self.assertEqual((out["cost"], out["unpriced_models"]), ({"status": "unpriced", "usd": None}, ["m-a", "m-b"]))

    def test_partial_keeps_usd_null(self):
        self.prices('[[price]]\nmatch = "m-a"\ninput = 3.0\n')
        out = self.build()
        self.assertEqual((out["cost"], out["unpriced_models"]), ({"status": "partial", "usd": None}, ["m-b"]))

    def test_priced_reports_usd(self):
        self.prices('[[price]]\nmatch = "m-*"\ninput = 3.0\n')
        out = self.build()
        self.assertEqual((out["cost"], out["unpriced_models"]), ({"status": "priced", "usd": 6.0}, []))

    def test_cost_reported_by_the_harness_counts_as_priced(self):
        self.conn.execute("DELETE FROM events")
        self.seed([ev("opencode", "1", in_tok=10, cost=0.5)])
        self.assertEqual(self.build()["cost"], {"status": "priced", "usd": 0.5})


class WindowTest(Base):
    def test_days_in_period_counts_only_days_since_first_log(self):
        self.seed([ev("claude", "1", ts="2026-01-08 10:00:00", in_tok=1), ev("claude", "2", ts="2026-01-09 10:00:00", in_tok=1),
                   ev("codex", "1", ts="2025-12-01 10:00:00", in_tok=1), ev("codex", "2", ts="2026-01-05 10:00:00", in_tok=1)])
        out = self.build(days=7)  # window 2026-01-04 .. 2026-01-10
        self.assertEqual(out["period"], {"days": 7, "from": "2026-01-04", "to": "2026-01-10"})
        self.assertEqual(out["coverage"]["claude"], {"first_log": "2026-01-08", "days_with_logs": 2, "days_in_period": 3})
        self.assertEqual(out["coverage"]["codex"], {"first_log": "2025-12-01", "days_with_logs": 1, "days_in_period": 7})

    def test_window_is_trailing_calendar_days_including_today(self):
        self.seed([ev("claude", "1", ts="2026-01-09 10:00:00", in_tok=1), ev("claude", "2", ts="2026-01-08 10:00:00", in_tok=1)])
        self.assertEqual(self.build(days=1)["requests_by_tool"], {})
        self.assertEqual(self.build(days=2)["requests_by_tool"], {"claude": 1})
        self.assertEqual(self.build(days=3)["requests_by_tool"], {"claude": 2})

    def test_days_are_bounds_checked(self):
        for bad in (0, -1, brief.MAX_DAYS + 1):
            with self.assertRaises(ValueError):
                brief.build(self.conn, bad, NOW)
        self.seed([ev("claude", "1", in_tok=1)])
        self.assertEqual(self.build(days=brief.MAX_DAYS)["period"]["days"], brief.MAX_DAYS)

    def test_stored_offset_decides_the_local_day(self):
        # 2026-01-09 23:30 UTC with +420 stored is 2026-01-10 06:30 local; with 0 stored it is still the 9th
        self.seed([ev("claude", "far", ts="2026-01-09 23:30:00", offset_minutes=420, in_tok=1),
                   ev("claude", "utc", ts="2026-01-09 23:30:00", offset_minutes=0, in_tok=1)])
        now = datetime(2026, 1, 9, 20, 0, tzinfo=timezone.utc)  # 2026-01-10 03:00 where the offset is +420
        with mock.patch("harnesstat.db.offset_for", return_value=420):
            out = self.build(days=1, now=now)
        self.assertEqual((out["period"]["to"], out["requests_by_tool"]), ("2026-01-10", {"claude": 1}))
        out = self.build(days=1, now=now)  # offset 0 now: today is the 9th, so only the offset-0 row counts
        self.assertEqual((out["period"]["to"], out["requests_by_tool"]), ("2026-01-09", {"claude": 1}))


DRIVE = re.compile(r"^[A-Za-z]:\\")


def strings(node, field=""):
    """Every string in a JSON-like value with the top-level field it sits under (dict keys included)."""
    if isinstance(node, str):
        yield field, node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from strings(k, field or k)
            yield from strings(v, field or k)
    elif isinstance(node, list):
        for v in node:
            yield from strings(v, field)


def path_violations(doc, seeds=()):
    """Strings that look like a path, home folder, seeded secret or hostname, judged per value.

    A model name such as 'cc/claude-sonnet-5-5' may contain '/', but only inside unpriced_models.
    """
    bad = []
    for field, value in strings(doc):
        pathlike = value.startswith(("/", "~", "\\\\")) or bool(DRIVE.match(value)) or "~" in value
        seeded = any(seed in value for seed in seeds)
        slashes = ("/" in value or "\\" in value) and field != "unpriced_models"
        if pathlike or seeded or slashes:
            bad.append(value)
    return bad


class PrivacyTest(Base):
    def test_nothing_identifying_reaches_the_output(self):
        secrets = ("/home/x/secret", "C:\\Users\\x", "sess-key-123", "devbox.local")
        with mock.patch.object(socket, "gethostname", return_value="devbox.local"):
            self.seed([ev("claude", "m-123", project=secrets[0], in_tok=5, session_id=secrets[2]),
                       ev("codex", "m-456", project=secrets[1], in_tok=7, session_id="devbox.local"),
                       ev("agy", "m-789", project="devbox.local:" + secrets[0])],
                      ingested=NOW - timedelta(hours=9), results={"claude": "ok", "agy": "err"})
            out = self.build()
        self.assertEqual(path_violations(out, secrets), [])
        self.assertIn("answer", {f for f, _ in strings(out)})  # the checker does walk the answer text

    def test_model_names_with_a_slash_are_kept_verbatim(self):
        self.seed([ev("opencode", "1", in_tok=5, model="cc/claude-sonnet-5-5")])
        out = self.build()
        self.assertEqual(out["unpriced_models"], ["cc/claude-sonnet-5-5"])
        self.assertEqual(path_violations(out), [])

    def test_checker_rejects_paths_even_inside_unpriced_models(self):
        doc = {"unpriced_models": ["cc/claude-sonnet-5-5", "/x", "~/x", "C:\\x", "\\\\host\\share", "a~b"]}
        self.assertEqual(path_violations(doc), ["/x", "~/x", "C:\\x", "\\\\host\\share", "a~b"])

    def test_checker_rejects_slashes_outside_unpriced_models_and_seeds(self):
        self.assertEqual(path_violations({"answer": "see a/b", "tools": {"x/y": 1}}), ["see a/b", "x/y"])
        self.assertEqual(path_violations({"answer": "box devbox.local"}, ("devbox.local",)), ["box devbox.local"])
        self.assertEqual(path_violations({"answer": "claude 100% (recorded tokens)", "x": ["2026-01-10"]}), [])


class CliTest(Isolated):
    def brief(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = None
            try:
                cli.main(["brief", *args])
            except SystemExit as exc:
                code = exc.code
        return out.getvalue(), err.getvalue(), code

    def test_missing_database_is_not_initialized_and_nothing_is_created(self):
        out, err, _ = self.brief()
        doc = json.loads(out)
        validate(self, doc)
        self.assertEqual(set(doc), {"v", "status", "answer"})
        self.assertFalse(db.db_path().exists())
        self.assertEqual(list(self.tmp.glob("u.db*")), [])
        self.assertEqual(err, "")

    def test_default_reads_the_snapshot_and_never_ingests(self):
        with mock.patch.object(cli.ingest, "run_all") as run_all:
            self.brief()
            self.brief("--json", "--days", "3")
        run_all.assert_not_called()

    def test_refresh_ingests_first_and_prints_exactly_one_json_document(self):
        out, err, _ = self.brief("--refresh", "--json", "--days", "30")
        doc = json.loads(out)  # raises if there is more than one document or any stray text
        validate(self, doc)
        self.assertEqual(doc["coverage"]["claude"]["first_log"], "2026-01-02")  # read from the log just ingested
        self.assertEqual(err, "")

    def test_refresh_calls_ingest_once(self):
        with mock.patch.object(cli.ingest, "run_all") as run_all:
            self.brief("--refresh")
        self.assertEqual(run_all.call_count, 1)

    def test_failing_source_prints_only_tool_and_type_on_stderr(self):
        def scan(conn):
            raise PermissionError(13, "denied", "/home/x/secret")
        failing = types.SimpleNamespace(scan=scan)
        with mock.patch.dict(ingest.SOURCES, {"claude": failing}, clear=True):
            out, err, _ = self.brief("--refresh")
        self.assertEqual(err, "claude: PermissionError\n")
        self.assertNotIn("/home/x/secret", out)
        self.assertEqual(json.loads(out)["status"], "not_initialized")

    def test_bad_days_are_rejected(self):
        for bad in ("0", "-3", str(brief.MAX_DAYS + 1), "x", "2.5"):
            out, err, code = self.brief("--days", bad)
            self.assertEqual((out, code), ("", 2), bad)

    def test_brief_never_asks_a_source_where_it_looks(self):
        boom = mock.Mock(side_effect=AssertionError("brief must not touch source locations"))
        with contextlib.ExitStack() as stack:
            for mod in ingest.SOURCES.values():
                for name in ("locations", "root", "db_file"):
                    if hasattr(mod, name):
                        stack.enter_context(mock.patch.object(mod, name, boom))
            self.brief()
            ingest_conn = db.connect()
            self.addCleanup(ingest_conn.close)
            db.upsert(ingest_conn, [ev("claude", "1", in_tok=1)])
            db.record_run(ingest_conn, {"claude": "ok"})
            ingest_conn.commit()
            out, err, _ = self.brief()
        boom.assert_not_called()
        self.assertEqual(err, "")
        validate(self, json.loads(out))

    def test_unreadable_database_is_one_error_document_and_exit_1(self):
        db.db_path().parent.mkdir(parents=True, exist_ok=True)
        db.db_path().write_bytes(b"this is not a sqlite database" * 40)
        for args in ((), ("--refresh",)):
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                out, err, code = self.brief(*args)
                gc.collect()
            doc = json.loads(out)
            validate(self, doc)
            self.assertEqual(doc, {"v": 1, "status": "error", "answer": "Database unreadable (DatabaseError)."})
            self.assertEqual((err, code), ("", 1))
            self.assertEqual([w for w in caught if issubclass(w.category, ResourceWarning)], [])


if __name__ == "__main__":
    unittest.main()
