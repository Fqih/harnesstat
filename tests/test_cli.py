import contextlib
import inspect
import io
import json
import os
import socket
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest import mock

from harnesstat import cli, db, ingest, server
from tests.test_ingest import write_jsonl

FAKE_PORT = 18787  # the handler only compares the Host header against this number


class Isolated(unittest.TestCase):
    """Every path a command can read or write points into a temp folder, never at real data."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        env = {"HARNESSTAT_DB": self.tmp / "u.db", "CLAUDE_CONFIG_DIR": self.tmp / "claude",
               "CODEX_HOME": self.tmp / "codex", "XDG_DATA_HOME": self.tmp / "data",
               "HARNESSTAT_AGY_DIR": self.tmp / "agy", "HARNESSTAT_PRICING": self.tmp / "pricing.toml"}
        patcher = mock.patch.dict(os.environ, {k: str(v) for k, v in env.items()})
        patcher.start()
        self.addCleanup(patcher.stop)
        for p in (db.db_path(), ingest.claude.root(), ingest.codex.root(), ingest.opencode.db_file(), ingest.agy.root()):
            self.assertTrue(self.tmp in Path(p).parents, f"{p} escapes the temp folder")  # fail before touching real data
        rec = {"type": "assistant", "timestamp": "2026-01-02T03:04:05Z", "sessionId": "s", "cwd": "/p",
               "message": {"id": "m1", "model": "x", "usage": {"input_tokens": 3, "output_tokens": 4}}}
        write_jsonl(self.tmp / "claude/projects/a/s.jsonl", [rec])

    def meta(self):
        conn = db.connect()
        self.addCleanup(conn.close)
        return dict(conn.execute("SELECT key, value FROM meta"))


class CliTest(Isolated):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            cli.main(list(argv))
        return out.getvalue(), err.getvalue()

    def test_run_ingest_is_gone_and_run_all_is_the_only_path(self):
        self.assertFalse(hasattr(cli, "run_ingest"))
        self.assertNotIn("run_ingest", inspect.getsource(cli))
        self.assertNotIn("run_ingest", inspect.getsource(server))
        self.assertIn("ingest.run_all", inspect.getsource(cli))
        self.assertIs(server.run_all, ingest.run_all)

    def test_ingest_command(self):
        out, _ = self.run_cli("ingest")
        self.assertEqual(out.splitlines(), ["claude: 1 events", "codex: not found", "opencode: not found", "agy: not found"])
        meta = self.meta()
        self.assertIn("last_ingest", meta)
        self.assertIn("ok:claude", meta)
        self.assertFalse([k for k in meta if k.startswith("err:")])
        self.assertNotIn("ok:codex", meta)

    def test_report_json_ingests_first(self):
        out, _ = self.run_cli("report", "--days", "0", "--json")
        self.assertEqual(json.loads(out)["tools"]["claude"]["n"], 1)

    def test_report_table(self):
        out, _ = self.run_cli("report", "--days", "0")
        self.assertIn("claude", out)
        self.assertIn("total", out)

    def test_profile_json(self):
        out, _ = self.run_cli("profile", "--json")
        self.assertEqual(json.loads(out)["stats"]["requests"], 1)

    def test_no_ingest_flag_reads_nothing(self):
        self.run_cli("report", "--days", "0", "--json", "--no-ingest")
        self.assertNotIn("last_ingest", self.meta())

    def test_connection_is_closed_after_a_command(self):
        with mock.patch.object(db, "connect", wraps=db.connect) as spy:
            self.run_cli("ingest")
        self.assertEqual(spy.call_count, 1)


class ServerTest(Isolated):
    def get(self, handler, path="/api/data?days=0"):
        srv = server._Server(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        conn = HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        try:
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{FAKE_PORT}"})
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()
            srv.shutdown()
            srv.server_close()
            thread.join(5)

    def test_helper_servers_never_do_a_reverse_dns_lookup(self):
        """The stdlib ThreadingHTTPServer calls socket.getfqdn on bind, which stalled macOS CI for ~35 s."""
        handler = server.make_handler(FAKE_PORT, ingest=False)
        with mock.patch.object(socket, "getfqdn", side_effect=AssertionError("reverse DNS lookup")) as lookup:
            status, _ = self.get(handler)
        self.assertEqual(status, 200)
        lookup.assert_not_called()

    def test_api_refreshes_through_run_all_once_per_minute(self):
        with mock.patch.object(server, "run_all", wraps=ingest.run_all) as spy:
            handler = server.make_handler(FAKE_PORT)
            status, body = self.get(handler)
            self.get(handler)  # inside the refresh window: no second ingest
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["tools"]["claude"]["n"], 1)
        self.assertEqual(spy.call_count, 1)
        self.assertIn("last_ingest", self.meta())

    def test_no_ingest_mode_never_calls_run_all(self):
        with mock.patch.object(server, "run_all") as spy:
            status, _ = self.get(server.make_handler(FAKE_PORT, ingest=False))
        self.assertEqual(status, 200)
        spy.assert_not_called()

    def test_foreign_host_header_is_rejected(self):
        srv = server._Server(("127.0.0.1", 0), server.make_handler(FAKE_PORT, ingest=False))
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        conn = HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        try:
            conn.request("GET", "/", headers={"Host": "evil.example"})
            self.assertEqual(conn.getresponse().status, 403)
        finally:
            conn.close()
            srv.shutdown()
            srv.server_close()
            thread.join(5)


if __name__ == "__main__":
    unittest.main()
