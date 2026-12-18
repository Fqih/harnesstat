from datetime import date, timedelta

from . import pricing
from .db import LOCAL_TS

SUMS = ("n", "in_tok", "out_tok", "cache_read", "cache_write", "reasoning", "cost")


def _where(days, tool):
    sql, args = "WHERE 1=1", []
    if days:
        sql += f" AND date({LOCAL_TS}) >= ?"
        args.append((date.today() - timedelta(days=days - 1)).isoformat())
    if tool:
        sql += " AND tool = ?"
        args.append(tool)
    return sql, args


def _priced(prices, model, r):
    """Reported cost wins; otherwise price by model pattern; None = unpriced."""
    if r["reported"] > 0:
        return r["reported"]
    return pricing.cost(prices, model, r["in_tok"], r["out_tok"], r["cache_read"], r["cache_write"])


def groups(conn, days=None, tool=None, keys=("day", "tool", "model", "project")):
    """Rows grouped by `keys` plus model; cost is computed per model so pricing stays exact."""
    where, args = _where(days, tool)
    expr = {"day": f"date({LOCAL_TS})", "tool": "tool", "model": "model", "project": "project",
            "session": "tool || '|' || session_id", "heat": f"strftime('%w|%H', {LOCAL_TS})"}
    cols = [expr[k] for k in keys] + ([] if "model" in keys else ["model"])
    sql = (f"SELECT {','.join(cols)}, count(*), sum(in_tok), sum(out_tok), sum(cache_read), sum(cache_write), "
           f"sum(reasoning), sum(coalesce(cost,0)), max(ts) FROM events {where} GROUP BY {','.join(cols)}")
    prices, out = pricing.load(), []
    for row in conn.execute(sql, args):
        k, rest = row[:len(cols)], row[len(cols):]
        r = dict(zip(("n", "in_tok", "out_tok", "cache_read", "cache_write", "reasoning", "reported", "last"), rest))
        r.update(zip(keys, k))
        r["model"] = k[-1] if "model" not in keys else r["model"]
        r["cost"] = _priced(prices, r["model"], r)
        out.append(r)
    return out


def fold(rows, key):
    """Collapse grouped rows to one total per `key` value."""
    acc = {}
    for r in rows:
        t = acc.setdefault(r[key], {s: 0 for s in SUMS} | {"unpriced": set(), "last": ""})
        for s in SUMS[:-1]:
            t[s] += r[s]
        t["last"] = max(t["last"], r["last"])
        if r["cost"] is None:
            if r["in_tok"] + r["out_tok"]:
                t["unpriced"].add(r["model"] or "?")
        else:
            t["cost"] += r["cost"]
    return acc


def session_count(conn, days, tool):
    where, args = _where(days, tool)
    return conn.execute(f"SELECT count(DISTINCT tool || '|' || session_id) FROM events {where}", args).fetchone()[0]


def summary(conn, days=None, tool=None):
    base = groups(conn, days, tool, ("day", "tool", "model"))
    sessions = fold(groups(conn, days, tool, ("session", "tool", "project")), "session")
    proj = {r["session"]: r["project"] for r in groups(conn, days, tool, ("session", "project"))}
    top = sorted(sessions.items(), key=lambda kv: -(kv[1]["cost"] or 0) - kv[1]["in_tok"] - kv[1]["out_tok"])[:20]
    unpriced = sorted({m for t in fold(base, "tool").values() for m in t["unpriced"]})
    return {
        "days": days,
        "session_count": session_count(conn, days, tool),
        "tools": {k: _plain(v) for k, v in fold(base, "tool").items()},
        "models": {k or "?": _plain(v) for k, v in fold(base, "model").items()},
        "daily": [{**{k: r[k] for k in ("day", "tool", "model") + SUMS[:-1]}, "cost": r["cost"] or 0} for r in base],
        "projects": {k or "?": _plain(v) for k, v in fold(groups(conn, days, tool, ("project", "tool")), "project").items()},
        "heat": [{"dow": int(r["heat"].split("|")[0]), "hour": int(r["heat"].split("|")[1]), "n": r["n"]}
                 for r in groups(conn, days, tool, ("heat", "tool"))],
        "sessions": [{"key": k, "tool": k.split("|")[0], "project": proj.get(k), **_plain(v)} for k, v in top],
        "unpriced_models": unpriced,
    }


def _plain(t):
    return {**t, "unpriced": sorted(t["unpriced"])}
