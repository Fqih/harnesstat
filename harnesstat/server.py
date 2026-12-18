import errno
import json
import socketserver
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import db, profile, report
from .ingest import run_all

INDEX = Path(__file__).parent / "web" / "index.html"
REFRESH_SECONDS = 60
HOST = "127.0.0.1"  # loopback only, never localhost or 0.0.0.0
DEFAULT_PORT = 8787


def make_handler(port, ingest=True):
    allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
    lock, last = threading.Lock(), [0.0]

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.headers.get("Host") not in allowed:  # blocks DNS rebinding
                return self._send(403, b"forbidden", "text/plain")
            url = urlparse(self.path)
            if url.path == "/":
                return self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
            if url.path == "/api/data":
                q = parse_qs(url.query)
                days = int((q.get("days") or ["0"])[0]) or None
                tool = (q.get("tool") or [""])[0] or None
                conn = db.connect()
                with lock:
                    import time
                    if ingest and time.time() - last[0] > REFRESH_SECONDS:
                        run_all(conn, quiet=True)
                        last[0] = time.time()
                data = report.summary(conn, days, tool)
                data["profile"] = profile.build(data)
                body = json.dumps(data).encode()
                conn.close()
                return self._send(200, body, "application/json")
            self._send(404, b"not found", "text/plain")

        def log_message(self, *args):
            pass

    return Handler


class _Server(ThreadingHTTPServer):
    # http.server.HTTPServer switches allow_reuse_address on. On Windows SO_REUSEADDR lets a second socket
    # bind a port that is already in use, so a busy port would never raise EADDRINUSE there.
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self):
        # HTTPServer.server_bind also calls socket.getfqdn(host), a reverse DNS lookup that can stall for tens of
        # seconds. Nothing here reads server_name, so bind through TCPServer directly (not super()) and set both.
        socketserver.TCPServer.server_bind(self)
        self.server_name = HOST
        self.server_port = self.server_address[1]


def _bind(port):
    # the real handler needs the port we actually get, which is only known after binding
    return _Server((HOST, port), BaseHTTPRequestHandler)


def _cannot(port, exc):
    return f"harnesstat: cannot listen on {HOST}:{port}: {exc.strerror or type(exc).__name__}"


def open_server(port=None, ingest=True):
    """Bind first, then build the handler from the port that was really obtained.

    No port given: try DEFAULT_PORT, and if it is busy bind port 0 once (never probe, then bind).
    An explicit busy port exits 2. Any other OSError exits 1 and does not fall back to another port.
    """
    wanted = DEFAULT_PORT if port is None else port
    try:
        srv = _bind(wanted)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            sys.exit(_cannot(wanted, exc))
        if port is not None:
            print(f"harnesstat: port {wanted} is busy; pick another with --port.", file=sys.stderr)
            sys.exit(2)
        try:
            srv = _bind(0)
        except OSError as exc2:
            sys.exit(_cannot(0, exc2))
        print(f"Port {wanted} is busy; using {srv.server_address[1]}.", file=sys.stderr)
    srv.RequestHandlerClass = make_handler(srv.server_address[1], ingest)
    return srv


def serve(port=None, ingest=True):
    srv = open_server(port, ingest)
    print(f"harnesstat dashboard: http://{HOST}:{srv.server_address[1]}  (Ctrl+C to stop)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
