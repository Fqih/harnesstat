import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from harnesstat import db, ingest, report


def write_jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = {"CLAUDE_CONFIG_DIR": self.tmp / "claude", "CODEX_HOME": self.tmp / "codex",
                    "XDG_DATA_HOME": self.tmp / "data", "HARNESSTAT_AGY_DIR": self.tmp / "agy",
                    "HARNESSTAT_PRICING": self.tmp / "pricing.toml"}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update({k: str(v) for k, v in self.env.items()})
        self.conn = db.connect(self.tmp / "u.db")

    def tearDown(self):
        self.conn.close()
        for k, v in self.old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def rows(self):
        return self.conn.execute("SELECT tool, msg_id, model, in_tok, out_tok, cache_read, cache_write FROM events ORDER BY msg_id").fetchall()


class ClaudeTest(Base):
    def test_last_streamed_line_wins_and_synthetic_skipped(self):
        def rec(mid, out, model="claude-x"):
            return {"type": "assistant", "timestamp": "2026-01-02T03:04:05Z", "sessionId": "s", "cwd": "/p",
                    "message": {"id": mid, "model": model, "usage": {"input_tokens": 1, "output_tokens": out,
                                "cache_read_input_tokens": 5, "cache_creation_input_tokens": 7}}}
        write_jsonl(self.tmp / "claude/projects/a/s.jsonl", [rec("m1", 2), rec("m1", 9), rec("m2", 1, "<synthetic>")])
        self.assertEqual(ingest.claude.scan(self.conn), 1)
        self.assertEqual(self.rows(), [("claude", "m1", "claude-x", 1, 9, 5, 7)])

    def test_unchanged_file_is_skipped(self):
        write_jsonl(self.tmp / "claude/projects/a/s.jsonl", [])
        ingest.claude.scan(self.conn)
        self.assertEqual(ingest.claude.scan(self.conn), 0)

    def test_missing_source_returns_none(self):
        self.assertIsNone(ingest.claude.scan(self.conn))


class CodexTest(Base):
    def test_cached_split_and_prefers_usage_record_over_legacy(self):
        u = {"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 10, "reasoning_output_tokens": 4}
        write_jsonl(self.tmp / "codex/sessions/2026/01/02/r.jsonl", [
            {"type": "session_meta", "timestamp": "2026-01-02T00:00:00Z", "payload": {"session_id": "S", "cwd": "/w"}},
            {"type": "turn_context", "timestamp": "2026-01-02T00:00:01Z", "payload": {"turn_id": "t", "model": "gpt-x"}},
            {"type": "token_usage_record", "timestamp": "2026-01-02T00:00:02Z", "payload": {"turn_id": "t", "response_id": "r1", "usage": u}},
            {"type": "event_msg", "timestamp": "2026-01-02T00:00:03Z", "payload": {"type": "token_count", "info": {"last_token_usage": u}}},
        ])
        self.assertEqual(ingest.codex.scan(self.conn), 1)
        self.assertEqual(self.rows(), [("codex", "r1", "gpt-x", 40, 10, 60, 0)])

    def test_legacy_token_count_used_when_no_record(self):
        u = {"input_tokens": 10, "output_tokens": 2}
        write_jsonl(self.tmp / "codex/sessions/r.jsonl", [
            {"type": "event_msg", "timestamp": "2026-01-02T00:00:03Z", "payload": {"type": "token_count", "info": {"last_token_usage": u}}}])
        self.assertEqual(ingest.codex.scan(self.conn), 1)


class OpencodeTest(Base):
    def make_db(self):
        p = self.tmp / "data/opencode/opencode.db"
        p.parent.mkdir(parents=True)
        c = sqlite3.connect(p)
        c.executescript("CREATE TABLE session(id text, directory text);"
                        "CREATE TABLE message(id text, session_id text, time_created int, time_updated int, data text);")
        c.execute("INSERT INTO session VALUES ('s','/proj')")
        data = {"role": "assistant", "modelID": "m", "cost": 0.5, "time": {"created": 1767323045000},
                "tokens": {"input": 3, "output": 4, "reasoning": 1, "cache": {"read": 5, "write": 6}}}
        c.execute("INSERT INTO message VALUES ('a','s',1,10,?)", (json.dumps(data),))
        c.execute("INSERT INTO message VALUES ('u','s',1,11,?)", (json.dumps({"role": "user"}),))
        c.commit()
        c.close()

    def test_assistant_tokens_and_watermark(self):
        self.make_db()
        self.assertEqual(ingest.opencode.scan(self.conn), 1)
        self.assertEqual(self.rows(), [("opencode", "a", "m", 3, 4, 5, 6)])
        self.assertEqual(ingest.opencode.scan(self.conn), 0)


class AgyTest(Base):
    def test_user_inputs_counted_as_requests(self):
        write_jsonl(self.tmp / "agy/brain/c1/.system_generated/logs/transcript_full.jsonl", [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-01-02T03:04:05Z"},
            {"step_index": 1, "type": "MODEL_OUTPUT", "created_at": "2026-01-02T03:04:06Z"}])
        self.assertEqual(ingest.agy.scan(self.conn), 1)
        self.assertEqual(self.rows(), [("agy", "0", "agy", 0, 0, 0, 0)])


class ReportTest(Base):
    def test_pricing_and_unpriced(self):
        (self.tmp / "pricing.toml").write_text('[[price]]\nmatch="priced-*"\ninput=2.0\noutput=10.0\n')
        db.upsert(self.conn, [
            dict(tool="t", session_id="s", msg_id="1", ts="2026-01-02 03:00:00", model="priced-a", in_tok=1_000_000, out_tok=100_000),
            dict(tool="t", session_id="s", msg_id="2", ts="2026-01-02 03:00:00", model="other", in_tok=5, out_tok=5),
            dict(tool="o", session_id="s2", msg_id="3", ts="2026-01-02 03:00:00", model="other", in_tok=5, out_tok=5, cost=1.25),
        ])
        s = report.summary(self.conn)
        self.assertAlmostEqual(s["tools"]["t"]["cost"], 3.0)
        self.assertEqual(s["tools"]["t"]["unpriced"], ["other"])
        self.assertAlmostEqual(s["tools"]["o"]["cost"], 1.25)  # reported cost wins
        self.assertEqual(sum(h["n"] for h in s["heat"]), 3)
        self.assertEqual(len(s["sessions"]), 2)


if __name__ == "__main__":
    unittest.main()
