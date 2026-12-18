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
  offset_minutes INTEGER,
  PRIMARY KEY (tool, session_id, msg_id)
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime REAL, size INTEGER);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

KEYS = ("tool", "session_id", "msg_id")
COLS = (*KEYS, "ts", "project", "model", "in_tok", "out_tok", "cache_read", "cache_write",
        "reasoning", "cost", "offset_minutes")

# Local wall-clock time of an event, from the offset stored with it. Rows that somehow still
# lack an offset fall back to the process timezone, which is what older versions did.
LOCAL_TS = ("CASE WHEN offset_minutes IS NULL THEN datetime(ts, 'localtime') "
            "ELSE datetime(ts, printf('%+d minutes', offset_minutes)) END")


def db_path():
    env = os.environ.get("HARNESSTAT_DB")
    if env:
        return Path(env)
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(base) / "harnesstat" / "usage.db"


def epoch_of(ts):
    """Stored 'YYYY-MM-DD HH:MM:SS' (UTC) -> epoch seconds. Always timezone-aware."""
    return datetime.fromisoformat(ts + "+00:00").timestamp()


# Time zone handling. Logs say when something happened in UTC but not where the user was, so
# the best available local time is this machine's timezone rules at that instant. The offset is
# frozen into the row when the event is first ingested and kept on re-ingest. Rows that existed
# before this column are backfilled with the same function, using this machine's *current* rules
# for each event's own timestamp (so DST is right). If the user has moved timezone since, history
# before the move is approximate. No zoneinfo/tzdata: stdlib only, same on every OS.
def offset_for(epoch):
    """UTC offset in minutes that this machine's timezone rules give at `epoch` (seconds)."""
    offset = datetime.fromtimestamp(epoch, timezone.utc).astimezone().utcoffset()
    return round(offset.total_seconds() / 60)


def _outdated(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(events)")}
    has_meta = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
    return "offset_minutes" not in cols or not has_meta


def _migrate(conn):
    if "offset_minutes" not in {r[1] for r in conn.execute("PRAGMA table_info(events)")}:
        conn.execute("ALTER TABLE events ADD COLUMN offset_minutes INTEGER")
    rows = conn.execute("SELECT rowid, ts FROM events WHERE offset_minutes IS NULL").fetchall()
    conn.executemany("UPDATE events SET offset_minutes=? WHERE rowid=?",
                     [(offset_for(epoch_of(ts)), rowid) for rowid, ts in rows])
    conn.commit()


def tilde(path):
    """Display form of a path: under the home folder it becomes ~/..., otherwise unchanged."""
    p, home = Path(path), Path.home()
    try:
        rel = p.relative_to(home).as_posix()
    except ValueError:
        return str(p)
    return "~" if rel == "." else f"~/{rel}"


def connect(path=None):
    path = Path(path or db_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
    except BaseException:  # a corrupt file raises here; do not leave the handle open
        conn.close()
        raise
    return conn


def connect_ro(path=None):
    """Read-only handle on an existing database, or None. Never creates the file or its folder.

    A database written by an older version is migrated in place first (additive, no ingest).
    """
    path = Path(path or db_path())
    if not path.is_file():
        return None
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        outdated = _outdated(conn)
    except BaseException:  # a corrupt file raises here; do not leave the handle open
        conn.close()
        raise
    if outdated:
        conn.close()
        return connect(path)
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


COUNTS = ("in_tok", "out_tok", "cache_read", "cache_write", "reasoning")  # NOT NULL, default 0
_UPDATE = ", ".join(f"{c}=excluded.{c}" for c in COLS if c not in (*KEYS, "offset_minutes"))
_UPSERT = (f"INSERT INTO events ({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))}) "
           f"ON CONFLICT({','.join(KEYS)}) DO UPDATE SET {_UPDATE}, "
           "offset_minutes=COALESCE(events.offset_minutes, excluded.offset_minutes)")  # needs SQLite 3.24+


def upsert(conn, rows):
    """Insert or update by (tool, session_id, msg_id). An offset already stored for a row is kept."""
    def values(r):
        r = {**r, "offset_minutes": r.get("offset_minutes")}
        if r["offset_minutes"] is None:
            r["offset_minutes"] = offset_for(epoch_of(r["ts"]))
        return tuple((r.get(c) or 0) if c in COUNTS else r.get(c) for c in COLS)
    conn.executemany(_UPSERT, [values(r) for r in rows])


def meta_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def meta_set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))


def _stamp(now=None):
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def record_run(conn, results, now=None):
    """Remember how each source did in one ingest run. results: {tool: 'ok' | 'err' | 'unused'}.

    ok:<tool> / err:<tool> hold a UTC timestamp only (an exception message could contain paths).
    last_run is stamped every time, so "never ran" can be told from "ran and found nothing".
    A missing log folder is 'unused': neither key is kept. last_ingest advances only if at least
    one source succeeded. The caller commits.
    """
    stamp = _stamp(now)
    meta_set(conn, "last_run", stamp)  # a run that finished, whatever its sources did; never shown outside this module
    for tool, outcome in results.items():
        if outcome == "ok":
            meta_set(conn, f"ok:{tool}", stamp)
            conn.execute("DELETE FROM meta WHERE key=?", (f"err:{tool}",))
        elif outcome == "err":
            meta_set(conn, f"err:{tool}", stamp)
        else:
            conn.execute("DELETE FROM meta WHERE key IN (?, ?)", (f"ok:{tool}", f"err:{tool}"))
    if "ok" in results.values():
        meta_set(conn, "last_ingest", stamp)


def last_ingest(conn):
    """UTC ISO8601 of the last run with at least one successful source, or None if never."""
    return meta_get(conn, "last_ingest")


def last_run(conn):
    return meta_get(conn, "last_run")


def latest_run_failed_everywhere(conn):
    """True if the latest run had at least one failing source and no source that succeeded."""
    run = last_run(conn)
    if run is None or not failed_tools(conn):
        return False
    return conn.execute("SELECT 1 FROM meta WHERE key LIKE 'ok:%' AND value=?", (run,)).fetchone() is None


def failed_tools(conn):
    return sorted(k[4:] for (k,) in conn.execute("SELECT key FROM meta WHERE key LIKE 'err:%'"))


def changed(conn, path):
    st = Path(path).stat()
    row = conn.execute("SELECT mtime, size FROM files WHERE path=?", (str(path),)).fetchone()
    return row != (st.st_mtime, st.st_size)


def mark(conn, path):
    st = Path(path).stat()
    conn.execute("INSERT OR REPLACE INTO files VALUES (?,?,?)", (str(path), st.st_mtime, st.st_size))
