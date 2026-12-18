import json
import os
from pathlib import Path

from ..db import tilde, changed, mark, norm_ts, upsert


def root():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"


HAS_TOKENS = True  # logs carry token counts


def locations():
    return [tilde(root())]


def _row(path, sid, mid, ts, cwd, model, u):
    cached = u.get("cached_input_tokens") or 0
    return {
        "tool": "codex", "session_id": sid, "msg_id": mid, "ts": norm_ts(ts), "project": cwd,
        "model": model,
        # OpenAI counts cached tokens inside input_tokens; split them out
        "in_tok": max((u.get("input_tokens") or 0) - cached, 0),
        "out_tok": u.get("output_tokens") or 0, "cache_read": cached,
        "cache_write": u.get("cache_write_input_tokens") or 0,
        "reasoning": u.get("reasoning_output_tokens") or 0,
    }


def parse(path):
    sid, cwd, model = path.stem, None, None
    turn_model, records, legacy = {}, [], []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for n, line in enumerate(fh):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            p = d.get("payload") or {}
            kind = d.get("type")
            if kind == "session_meta":
                sid, cwd = p.get("session_id") or p.get("id") or sid, p.get("cwd") or cwd
            elif kind == "turn_context":
                model = p.get("model") or model
                turn_model[p.get("turn_id")] = model
                cwd = p.get("cwd") or cwd
            elif kind == "token_usage_record" and p.get("usage"):
                m = turn_model.get(p.get("turn_id")) or model
                records.append(_row(path, sid, p.get("response_id") or str(n), d["timestamp"], cwd, m, p["usage"]))
            elif kind == "event_msg" and p.get("type") == "token_count":
                u = (p.get("info") or {}).get("last_token_usage")
                if u:
                    legacy.append(_row(path, sid, str(n), d["timestamp"], cwd, model, u))
    # newer logs carry both shapes for the same call; prefer the precise one
    return records or legacy


def scan(conn):
    if not root().is_dir():
        return None
    total = 0
    for path in sorted(root().rglob("*.jsonl")):
        if changed(conn, path):
            rows = parse(path)
            upsert(conn, rows)
            mark(conn, path)
            total += len(rows)
    return total
