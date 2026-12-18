"""Antigravity CLI keeps token counts in protobuf blobs, so only request counts are recorded."""
import json
import os
from pathlib import Path

from ..db import tilde, changed, mark, norm_ts, upsert


def root():
    return Path(os.environ.get("HARNESSTAT_AGY_DIR") or Path.home() / ".gemini/antigravity-cli")


# Token counts are protobuf blobs we cannot read. Rows have in/out of 0 meaning "unknown", not "none".
HAS_TOKENS = False


def locations():
    return [tilde(root())]


def scan(conn):
    if not root().is_dir():
        return None
    total = 0
    for path in sorted(root().glob("brain/*/.system_generated/logs/transcript_full.jsonl")):
        if not changed(conn, path):
            continue
        sid = path.parents[2].name
        rows = []
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("type") == "USER_INPUT" and d.get("created_at"):
                    rows.append({"tool": "agy", "session_id": sid, "msg_id": str(d.get("step_index")),
                                 "ts": norm_ts(d["created_at"]), "model": "agy"})
        upsert(conn, rows)
        mark(conn, path)
        total += len(rows)
    return total
