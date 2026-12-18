import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  tool TEXT NOT NULL, session_id TEXT NOT NULL, msg_id TEXT NOT NULL,
  ts TEXT NOT NULL, project TEXT, model TEXT,
  in_tok INTEGER NOT NULL DEFAULT 0, out_tok INTEGER NOT NULL DEFAULT 0,
  cache_read INTEGER NOT NULL DEFAULT 0, cache_write INTEGER NOT NULL DEFAULT 0,
  reasoning INTEGER NOT NULL DEFAULT 0, cost REAL,
  PRIMARY KEY (tool, session_id, msg_id)
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime REAL, size INTEGER);
"""

COLS = ("tool", "session_id", "msg_id", "ts", "project", "model", "in_tok",
        "out_tok", "cache_read", "cache_write", "reasoning", "cost")


def db_path():
    env = os.environ.get("HARNESSTAT_DB")
    if env:
        return Path(env)
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(base) / "harnesstat" / "usage.db"


def connect(path=None):
    path = Path(path or db_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    return conn


def norm_ts(value):
    """ISO string or epoch (s/ms) -> 'YYYY-MM-DD HH:MM:SS' in UTC."""
    if isinstance(value, (int, float)):
        value = value / 1000 if value > 1e11 else value
        dt = datetime.fromtimestamp(value, timezone.utc)
    else:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def upsert(conn, rows):
    sql = f"INSERT OR REPLACE INTO events ({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))})"
    conn.executemany(sql, [tuple(r.get(c) for c in COLS) for r in rows])


def changed(conn, path):
    st = Path(path).stat()
    row = conn.execute("SELECT mtime, size FROM files WHERE path=?", (str(path),)).fetchone()
    return row != (st.st_mtime, st.st_size)


def mark(conn, path):
    st = Path(path).stat()
    conn.execute("INSERT OR REPLACE INTO files VALUES (?,?,?)", (str(path), st.st_mtime, st.st_size))
