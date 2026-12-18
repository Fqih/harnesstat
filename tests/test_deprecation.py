import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harnesstat import cli, db

FIXTURE = Path(__file__).parent / "fixtures" / "profile_json.json"
NOTE = "profile --json is deprecated and will be removed with the RPG profile in a later release.\n"


def seed(conn):
    """Fixed history, far in the past so the 'current streak' (which looks at today) is 0 forever."""
    rows = []
    for i, (tool, model, ts, i_tok, o_tok, cache) in enumerate([
            ("claude", "claude-sonnet-x", "2025-01-06 09:10:00", 1200, 400, 90000),
            ("claude", "claude-sonnet-x", "2025-01-07 23:30:00", 800, 900, 40000),
            ("claude", "claude-opus-x", "2025-01-08 02:00:00", 3000, 1500, 0),
            ("codex", "gpt-x", "2025-01-08 14:45:00", 500, 700, 1000),
            ("codex", "gpt-x", "2025-02-01 20:00:00", 100, 200, 0),
            ("opencode", "oc/model-x", "2025-02-02 11:00:00", 4000, 2500, 5000),
            ("agy", None, "2025-02-03 16:00:00", 0, 0, 0)]):
        rows.append({"tool": tool, "session_id": f"s{i % 3}", "msg_id": str(i), "ts": ts, "model": model, "project": f"/p/{i % 2}",
                     "in_tok": i_tok, "out_tok": o_tok, "cache_read": cache, "offset_minutes": 0})
    db.upsert(conn, rows)
    conn.commit()


class ProfileDeprecationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        env = {"HARNESSTAT_DB": str(self.tmp / "u.db"), "HARNESSTAT_PRICING": str(self.tmp / "none.toml")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        conn = db.connect()
        seed(conn)
        conn.close()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            cli.main(["profile", *args, "--no-ingest"])
        return out.getvalue(), err.getvalue()

    def test_json_output_is_byte_identical_to_the_stored_fixture(self):
        out, _ = self.run_cli("--json")
        self.assertEqual(out.encode(), FIXTURE.read_bytes())

    def test_json_prints_exactly_one_deprecation_line_on_stderr(self):
        _, err = self.run_cli("--json")
        self.assertEqual(err, NOTE)

    def test_plain_profile_is_silent_on_stderr(self):
        out, err = self.run_cli()
        self.assertEqual(err, "")
        self.assertNotEqual(out, "")

    def test_the_note_does_not_name_a_replacement(self):
        self.assertNotIn("brief", NOTE)


if __name__ == "__main__":
    unittest.main()
