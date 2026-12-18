import contextlib
import errno
import io
import re
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import unittest
from http.client import HTTPConnection
from http.server import HTTPServer, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from harnesstat import cli, db, server
from tests.test_cli import Isolated

URL_LINE = re.compile(r"^harnesstat dashboard: http://127\.0\.0\.1:(\d+)  \(Ctrl\+C to stop\)\n$")


def occupy():
    """A socket that is bound and listening, so the port counts as in use on every OS."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    return sock, sock.getsockname()[1]


class Serving(Isolated):
    def occupy(self):
        sock, port = occupy()
        self.addCleanup(sock.close)
        return port

    def serve(self, call, requests=()):
        """Run `call` (which ends in serve_forever) while a client makes `requests` [(path, host)], then stop it."""
        replies, real = [], socketserver.BaseServer.serve_forever

        def fake(srv, poll_interval=0.5):
            def client():
                try:
                    for path, host in requests:
                        conn = HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
                        try:
                            conn.request("GET", path, headers={"Host": host(srv.server_address[1])})
                            reply = conn.getresponse()
                            replies.append((reply.status, reply.read()))
                        finally:
                            conn.close()
                finally:
                    srv.shutdown()
            threading.Thread(target=client, daemon=True).start()
            real(srv, poll_interval)

        out, err, code = io.StringIO(), io.StringIO(), None
        with mock.patch.object(ThreadingHTTPServer, "serve_forever", fake), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                call()
            except SystemExit as exc:
                code = exc.code
        return out.getvalue(), err.getvalue(), code, replies


class PortTest(Serving):
    def test_busy_default_port_falls_back_once_and_says_so(self):
        busy = self.occupy()
        with mock.patch.object(server, "DEFAULT_PORT", busy):
            out, err, code, replies = self.serve(server.serve, [("/", lambda p: f"127.0.0.1:{p}"),
                                                                 ("/", lambda p: f"127.0.0.1:{busy}"),
                                                                 ("/", lambda p: "127.0.0.1:8787")])
        match = URL_LINE.match(out)
        self.assertTrue(match, out)  # exactly one line, nothing else on stdout
        port = int(match.group(1))
        self.assertNotEqual(port, busy)
        self.assertEqual((err, code), (f"Port {busy} is busy; using {port}.\n", None))
        self.assertEqual([status for status, _ in replies], [200, 403, 403])  # the real port is allowed, the busy one and 8787 are not

    def test_free_default_port_prints_no_notice(self):
        with mock.patch.object(server, "DEFAULT_PORT", 0):
            out, err, code, replies = self.serve(server.serve, [("/", lambda p: f"127.0.0.1:{p}")])
        self.assertTrue(URL_LINE.match(out), out)
        self.assertEqual((err, code, [s for s, _ in replies]), ("", None, [200]))

    def test_explicit_busy_port_exits_2_with_empty_stdout(self):
        busy = self.occupy()
        with mock.patch.object(server, "_bind", wraps=server._bind) as bind:
            out, err, code, _ = self.serve(lambda: server.serve(busy))
        self.assertEqual((out, code), ("", 2))
        self.assertIn(f"port {busy} is busy", err)
        self.assertEqual([c.args for c in bind.call_args_list], [(busy,)])  # no fallback to another port

    def test_permission_error_on_the_default_port_does_not_try_port_zero(self):
        denied = mock.Mock(side_effect=PermissionError(errno.EACCES, "Permission denied"))
        with mock.patch.object(server, "_Server", denied):
            out, err, code, _ = self.serve(server.serve)
        self.assertEqual((out, code), ("", f"harnesstat: cannot listen on 127.0.0.1:{server.DEFAULT_PORT}: Permission denied"))
        self.assertEqual(denied.call_count, 1)

    def test_a_failure_of_the_port_zero_retry_is_reported_too(self):
        busy = self.occupy()
        real = server._Server
        calls = []

        def flaky(address, handler):
            calls.append(address)
            if address[1] == 0:
                raise OSError(errno.EMFILE, "Too many open files")
            return real(address, handler)
        with mock.patch.object(server, "DEFAULT_PORT", busy), mock.patch.object(server, "_Server", flaky):
            out, err, code, _ = self.serve(server.serve)
        self.assertEqual(calls, [("127.0.0.1", busy), ("127.0.0.1", 0)])
        self.assertEqual(out, "")
        self.assertIn("Too many open files", code)

    def test_only_loopback_is_ever_bound(self):
        with mock.patch.object(server, "DEFAULT_PORT", 0):
            srv = server.open_server()
        self.addCleanup(srv.server_close)
        self.assertEqual(srv.server_address[0], "127.0.0.1")

    def test_windows_gets_exclusive_binding(self):
        self.assertTrue(HTTPServer.allow_reuse_address)  # the assumption behind the subclass
        self.assertEqual(server._Server.allow_reuse_address, sys.platform != "win32")

    def test_startup_never_does_a_reverse_dns_lookup(self):
        with mock.patch.object(socket, "getfqdn", side_effect=AssertionError("reverse DNS lookup")) as lookup, \
                mock.patch.object(server, "DEFAULT_PORT", 0):
            out, err, code, replies = self.serve(server.serve, [("/", lambda p: f"127.0.0.1:{p}")])
        self.assertTrue(URL_LINE.match(out), out)
        self.assertEqual((err, code, [s for s, _ in replies]), ("", None, [200]))
        lookup.assert_not_called()

    def test_server_name_and_port_are_set_without_the_lookup(self):
        with mock.patch.object(socket, "getfqdn", side_effect=AssertionError), mock.patch.object(server, "DEFAULT_PORT", 0):
            srv = server.open_server()
        self.addCleanup(srv.server_close)
        self.assertEqual((srv.server_name, srv.server_port), ("127.0.0.1", srv.server_address[1]))

    def test_a_second_bind_on_a_listening_port_fails_with_eaddrinuse_here(self):
        busy = self.occupy()
        with self.assertRaises(OSError) as ctx:
            server._bind(busy)
        self.assertEqual(ctx.exception.errno, errno.EADDRINUSE)


class PipeTest(Serving):
    def test_url_line_reaches_a_reader_before_the_server_stops(self):
        """Piped stdout is block-buffered: without a flush the URL would only appear when the server exits."""
        code = "from harnesstat import cli; cli.main(['serve', '--no-ingest', '--port', '0'])"
        proc = subprocess.Popen([sys.executable, "-c", code], cwd=Path(__file__).resolve().parent.parent,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(proc.stderr.close)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        line = []
        reader = threading.Thread(target=lambda: line.append(proc.stdout.readline()), daemon=True)
        reader.start()
        reader.join(60)
        self.assertTrue(line and URL_LINE.match(line[0]), line)
        port = int(URL_LINE.match(line[0]).group(1))
        conn = HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("GET", "/", headers={"Host": f"127.0.0.1:{port}"})
            self.assertEqual(conn.getresponse().status, 200)
        finally:
            conn.close()


class NoIngestTest(Serving):
    def meta(self):
        conn = sqlite3.connect(db.db_path())
        try:
            return dict(conn.execute("SELECT key, value FROM meta"))
        finally:
            conn.close()

    def run_serve(self, *flags):
        with mock.patch.object(server, "DEFAULT_PORT", 0):
            _, err, code, replies = self.serve(lambda: cli.main(["serve", *flags]), [("/api/data?days=0", lambda p: f"127.0.0.1:{p}")])
        self.assertEqual((err, code, [s for s, _ in replies]), ("", None, [200]))

    def test_serve_no_ingest_writes_no_meta_at_all(self):
        conn = db.connect()
        db.record_run(conn, {"claude": "ok", "codex": "err"}, now=None)
        conn.commit()
        conn.close()
        before = self.meta()
        self.run_serve("--no-ingest")
        self.assertEqual(self.meta(), before)
        self.assertEqual({k for k in before if k.startswith(("ok:", "err:"))} | {"last_run", "last_ingest"}, set(before))

    def test_serve_without_the_flag_does_ingest(self):  # the contrast that makes the test above meaningful
        self.run_serve()
        self.assertIn("last_run", self.meta())


if __name__ == "__main__":
    unittest.main()
