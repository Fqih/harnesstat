import contextlib
import json
import os
import sqlite3
from pathlib import Path

from ..db import tilde, norm_ts, upsert

WATERMARK = "opencode:time_updated"


def db_file():
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(base) / "opencode" / "opencode.db"


HAS_TOKENS = True  # logs carry token counts


def locations():
    return [tilde(db_file())]


def scan(conn):
    if not db_file().exists():
        return None
    with contextlib.closing(sqlite3.connect(f"{db_file().as_uri()}?mode=ro", uri=True)) as src:
        src.execute("SELECT 1").fetchall()  # a corrupt or unreadable file raises here, so run_all records err
        wm = (conn.execute("SELECT mtime FROM files WHERE path=?", (WATERMARK,)).fetchone() or (0,))[0]
        cur = src.execute(
            "SELECT m.id, m.session_id, m.time_created, m.time_updated, m.data, s.directory "
            "FROM message m LEFT JOIN session s ON s.id = m.session_id WHERE m.time_updated > ?", (wm,))
        rows, newest = [], wm
        for mid, sid, created, updated, data, directory in cur:
            newest = max(newest, updated)
            try:
                d = json.loads(data)
            except ValueError:
                continue
            t = d.get("tokens")
            if d.get("role") != "assistant" or not t:
                continue
            cache = t.get("cache") or {}
            rows.append({
                "tool": "opencode", "session_id": sid, "msg_id": mid,
                "ts": norm_ts((d.get("time") or {}).get("created") or created),
                "project": directory or (d.get("path") or {}).get("cwd"), "model": d.get("modelID"),
                "in_tok": t.get("input") or 0, "out_tok": t.get("output") or 0,
                "cache_read": cache.get("read") or 0, "cache_write": cache.get("write") or 0,
                "reasoning": t.get("reasoning") or 0, "cost": d.get("cost") or None,
            })
    upsert(conn, rows)
    conn.execute("INSERT OR REPLACE INTO files VALUES (?,?,NULL)", (WATERMARK, newest))
    return len(rows)
