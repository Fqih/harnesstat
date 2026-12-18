import json
import os
from pathlib import Path

from ..db import tilde, changed, mark, norm_ts, upsert


def root():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"


HAS_TOKENS = True  # logs carry token counts


def locations():
    return [tilde(root())]


def scan(conn):
    if not root().is_dir():
        return None
    total = 0
    for path in sorted(root().rglob("*.jsonl")):
        if not changed(conn, path):
            continue
        rows = {}
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                msg = d.get("message")
                if d.get("type") != "assistant" or not isinstance(msg, dict):
                    continue
                u = msg.get("usage")
                if not u or msg.get("model") == "<synthetic>" or not d.get("timestamp"):
                    continue
                mid = msg.get("id") or d.get("uuid")
                # streaming writes the same message id repeatedly; the last line wins
                rows[mid] = {
                    "tool": "claude", "session_id": d.get("sessionId") or path.stem, "msg_id": mid,
                    "ts": norm_ts(d["timestamp"]), "project": d.get("cwd"), "model": msg.get("model"),
                    "in_tok": u.get("input_tokens") or 0, "out_tok": u.get("output_tokens") or 0,
                    "cache_read": u.get("cache_read_input_tokens") or 0,
                    "cache_write": u.get("cache_creation_input_tokens") or 0,
                }
        upsert(conn, rows.values())
        mark(conn, path)
        total += len(rows)
    return total
