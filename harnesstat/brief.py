"""One compact, stable JSON document describing recent usage, meant for agents.

build() is pure: it reads a connection and a clock and returns a dict. It never looks at the
log folders, so nothing in the result can contain a path, a project name or a session key.
"""
from datetime import datetime, timedelta, timezone

from . import db, pricing
from .ingest import SOURCES

VERSION = 1
STALE_AFTER = timedelta(hours=6)
MAX_DAYS = 366
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def check_days(days):
    if not 1 <= days <= MAX_DAYS:
        raise ValueError(f"days must be between 1 and {MAX_DAYS}")
    return days


def _has_tokens(tool):
    return getattr(SOURCES.get(tool), "HAS_TOKENS", True)


def _percent(part, total):
    return (200 * part + total) // (2 * total)  # round half up, integers only


def _today(now):
    return (now + timedelta(minutes=db.offset_for(now.timestamp()))).date()


def _cost(rows):
    """('unpriced' | 'partial' | 'priced', usd or None, unpriced model names). Never guesses a price."""
    prices, total, unpriced, priced = pricing.load(), 0.0, set(), 0
    for model, in_tok, out_tok, cache_r, cache_w, reported in rows:
        if not (in_tok or out_tok or cache_r or cache_w or reported):
            continue  # no tokens, nothing to price (agy)
        c = reported if reported > 0 else pricing.cost(prices, model, in_tok, out_tok, cache_r, cache_w)
        if c is None:
            unpriced.add(model or "?")
        else:
            total, priced = total + c, priced + 1
    if not priced:
        return "unpriced", None, sorted(unpriced)
    if unpriced:
        return "partial", None, sorted(unpriced)
    return "priced", round(total, 4), []


def _body(days, event_count, tokens, requests_only):
    if not event_count:
        return "No supported logs found."
    total = sum(tokens.values())
    parts = []
    if tokens and total:
        ranked = sorted(tokens.items(), key=lambda kv: (-kv[1], kv[0]))
        parts.append(", ".join(f"{t} {_percent(n, total)}%" for t, n in ranked) + " (recorded tokens)")
    if requests_only:
        parts.append(", ".join(f"{t} {n} req" for t, n in sorted(requests_only.items())) + ", tokens unavailable")
    return "; ".join(parts) or f"No activity in the last {days} days."


def _age(last, now):
    return None if last is None else now - datetime.strptime(last, STAMP).replace(tzinfo=timezone.utc)


def _answer(body, failures, last, age, stale):
    if failures and stale:
        old = "never ingested" if age is None else f"data {int(age.total_seconds() // 3600)}h old"
        return f"partial: {', '.join(failures)} failed; {old}. {body}. Run harnesstat brief --refresh."
    if failures:
        return f"partial: {', '.join(failures)} failed. {body}"
    if stale:
        return f"{body}. Data is stale (last ingest {last}); run harnesstat brief --refresh."
    return body


def build(conn, days, now):
    """conn: a connection, or None when there is no database file. now: timezone-aware datetime."""
    check_days(days)
    if conn is None:
        return _not_initialized()
    event_count = conn.execute("SELECT count(*) FROM events").fetchone()[0]
    last = db.last_ingest(conn)
    if not event_count and last is None:
        return _not_initialized()
    failures = db.failed_tools(conn)
    age = _age(last, now)
    stale = age is None or age > STALE_AFTER
    status = "partial" if failures else "stale" if stale else "ok"

    end = _today(now)
    start = end - timedelta(days=days - 1)
    window = (start.isoformat(), end.isoformat())
    in_window = f"date({db.LOCAL_TS}) BETWEEN ? AND ?"

    per_tool, rows = {}, {}
    for tool, *rest in conn.execute(
            f"SELECT tool, model, count(*), sum(in_tok), sum(out_tok), sum(cache_read), sum(cache_write), "
            f"sum(coalesce(cost,0)) FROM events WHERE {in_window} GROUP BY tool, model", window):
        model, n, in_tok, out_tok, cache_r, cache_w, reported = rest
        t = per_tool.setdefault(tool, {"requests": 0, "tokens_in_out": 0})
        t["requests"] += n
        t["tokens_in_out"] += in_tok + out_tok
        rows.setdefault(tool, []).append((model, in_tok, out_tok, cache_r, cache_w, reported))

    tokens = {t: v["tokens_in_out"] for t, v in per_tool.items() if _has_tokens(t)}
    total = sum(tokens.values())
    requests_only = {t: v["requests"] for t, v in per_tool.items() if not _has_tokens(t)}
    cost_status, usd, unpriced = _cost([r for tool_rows in rows.values() for r in tool_rows])

    days_with = dict(conn.execute(
        f"SELECT tool, count(DISTINCT date({db.LOCAL_TS})) FROM events WHERE {in_window} GROUP BY tool", window))
    coverage = {}
    for tool, first in conn.execute(f"SELECT tool, min(date({db.LOCAL_TS})) FROM events GROUP BY tool"):
        begin = max(start, datetime.strptime(first, "%Y-%m-%d").date())
        coverage[tool] = {"first_log": first, "days_with_logs": days_with.get(tool, 0),
                          "days_in_period": max(0, (end - begin).days + 1)}

    return {
        "v": VERSION,
        "status": status,
        "period": {"days": days, "from": window[0], "to": window[1]},
        "ingest": {"last_ingest": last, "failures": failures},
        "coverage": coverage,
        "tools": {t: {**per_tool[t], "tokens_share": round(tokens[t] / total, 4) if total else 0.0}
                  for t in sorted(tokens)},
        "requests_by_tool": {t: per_tool[t]["requests"] for t in sorted(per_tool)},
        "requests_only": dict(sorted(requests_only.items())),
        "cost": {"status": cost_status, "usd": usd},
        "unpriced_models": unpriced,
        "answer": _answer(_body(days, event_count, tokens, requests_only), failures, last, age, stale),
    }


def _not_initialized():
    return {"v": VERSION, "status": "not_initialized", "answer": "Not initialized. Run harnesstat ingest."}
