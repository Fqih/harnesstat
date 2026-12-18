import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import db, report
from .cli import run_ingest

INDEX = Path(__file__).parent / "web" / "index.html"
REFRESH_SECONDS = 60


def make_handler(port):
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
                days = int((q.get("days") or ["30"])[0]) or None
                tool = (q.get("tool") or [""])[0] or None
                conn = db.connect()
                with lock:
                    import time
                    if time.time() - last[0] > REFRESH_SECONDS:
                        run_ingest(conn, quiet=True)
                        last[0] = time.time()
                body = json.dumps(report.summary(conn, days, tool)).encode()
                conn.close()
                return self._send(200, body, "application/json")
            self._send(404, b"not found", "text/plain")

        def log_message(self, *args):
            pass

    return Handler


def serve(port=8787):
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(port))
    print(f"harnesstat dashboard: http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
