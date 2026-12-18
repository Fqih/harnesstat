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


def pct(n, total):
    """Whole percent, rounded half up, from raw counts. Everything that prints a percent uses this."""
    return (200 * n + total) // (2 * total)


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


def _body(days, event_count, requests, tokens, requests_only):
    if not event_count:
        return "No supported logs found."
    if not requests:
        return f"No activity in the last {days} days."
    total = sum(tokens.values())
    if not total:  # requests but no recorded tokens anywhere: no percentages, no division
        return ", ".join(f"{t} {n} req" for t, n in sorted(requests.items())) + ", tokens unavailable"
    ranked = sorted(tokens.items(), key=lambda kv: (-kv[1], kv[0]))
    parts = [", ".join(f"{t} {pct(n, total)}%" for t, n in ranked) + " (recorded tokens)"]
    if requests_only:
        parts.append(", ".join(f"{t} {n} req" for t, n in sorted(requests_only.items())) + ", tokens unavailable")
    return "; ".join(parts)


def _age(last, now):
    return None if last is None else now - datetime.strptime(last, STAMP).replace(tzinfo=timezone.utc)


def notes(failures, last, now, check_age=True):
    """Short text for what is wrong with the data, or '' when nothing is: 'partial: agy failed; data 9h old'."""
    age = _age(last, now)
    parts = [f"partial: {', '.join(failures)} failed"] if failures else []
    if not check_age:
        pass
    elif age is None:
        parts.append("data age unknown")
    elif age > STALE_AFTER:
        parts.append(f"data {int(age.total_seconds() // 3600)}h old")
    return "; ".join(parts)


def _answer(body, failures, last, now, stale):
    if failures and stale:
        return f"{notes(failures, last, now)}. {body}. Run harnesstat brief --refresh."
    if failures:
        return f"partial: {', '.join(failures)} failed. {body}"
    if stale and last is None:
        return f"{body}. Data age unknown; run harnesstat brief --refresh."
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
    failures = db.failed_tools(conn)
    all_failed = db.latest_run_failed_everywhere(conn)
    if not event_count and (db.last_run(conn) is None or all_failed):
        return _not_initialized(failures if all_failed else ())
    # last_run only tells "ran at all" from "never ran". Freshness is the age of the last ingest that
    # succeeded, and with no events there is nothing that could be old.
    age = _age(last, now)
    stale = bool(event_count) and (age is None or age > STALE_AFTER)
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

    body = _body(days, event_count, {t: v["requests"] for t, v in per_tool.items()}, tokens, requests_only)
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
        "answer": _answer(body, failures, last, now, stale),
    }


def _not_initialized(failures=()):
    """Nothing usable yet. If an ingest was tried and every source failed, say which (tool names only)."""
    answer = f"ingest failed: {', '.join(failures)}" if failures else "Not initialized. Run harnesstat ingest."
    return {"v": VERSION, "status": "not_initialized", "answer": answer}


def unreadable(exc):
    """The database file exists but cannot be read. Outranks every other status."""
    return {"v": VERSION, "status": "error", "answer": f"Database unreadable ({type(exc).__name__})."}
