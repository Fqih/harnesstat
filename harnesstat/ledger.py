"""The terminal answer: a plain usage ledger rendered from brief.build(), never from a second query."""
from . import brief, pricing
from .db import tilde

FIRST_RUN = "Reads local logs from Claude Code, Codex, opencode and Antigravity. Nothing leaves this machine."
GAP = "   "


def pricing_hint():
    """Where prices are read from right now: $HARNESSTAT_PRICING or the default, shortened with ~."""
    return tilde(pricing.path())


def dash(encoding):
    """An em dash if the output encoding can show it, else '-'. Does not touch the stream."""
    try:
        "\N{EM DASH}".encode(encoding or "ascii")
    except (LookupError, UnicodeEncodeError):
        return "-"
    return "\N{EM DASH}"


def short(n):
    """1,800,000 -> '1.8M'. Below 1000 the number is shown as is."""
    units = (("", 1), ("K", 1e3), ("M", 1e6), ("B", 1e9))
    i = max((i for i, (_, div) in enumerate(units) if n >= div), default=0)
    if i and float(f"{n / units[i][1]:.1f}") >= 1000 and i < len(units) - 1:
        i += 1  # 999,950 rounds to 1000.0K, so call it 1.0M
    return str(n) if not i else f"{n / units[i][1]:.1f}{units[i][0]}"


def state(doc):
    """Which screen this document gets: not_initialized, no_logs, no_activity or ledger."""
    if doc["status"] == "not_initialized":
        return "not_initialized"
    if not doc["coverage"]:
        return "no_logs"
    return "ledger" if doc["requests_by_tool"] else "no_activity"


def _status_line(doc, now):
    # with no events at all the age of the last ingest says nothing (a fresh machine has none)
    return brief.notes(doc["ingest"]["failures"], doc["ingest"]["last_ingest"], now, check_age=bool(doc["coverage"]))


def _rows(doc, nodash):
    tools, only = doc["tools"], doc["requests_only"]
    total = sum(t["tokens_in_out"] for t in tools.values())
    rows = []
    for name, t in sorted(tools.items(), key=lambda kv: (-kv[1]["tokens_in_out"], kv[0])):
        rows.append([name, f"{brief.pct(t['tokens_in_out'], total)}%" if total else nodash,
                     short(t["tokens_in_out"]) if total else nodash, f"{t['requests']:,} req", ""])
    for name, n in sorted(only.items()):
        rows.append([name, nodash, nodash, f"{n:,} req", "tokens not recorded"])
    return rows, total


def _cost(cost, nodash):
    if cost["status"] == "priced":
        return f"${cost['usd']:,.2f}"
    if cost["status"] == "partial":
        return f"{nodash}{GAP}(some models unpriced)"
    return f"{nodash}{GAP}no price for recorded models ({pricing_hint()})"


def _ledger(doc, now, nodash, first_run):
    rows, total = _rows(doc, nodash)
    top = [("requests", f"{sum(doc['requests_by_tool'].values()):,}"),
           ("tokens", f"{short(total)} in+out" if total else nodash)]
    cost = ("cost", _cost(doc["cost"], nodash))
    width = max(len(r[0]) for r in [*rows, *([k] for k, _ in [*top, cost])])
    cols = [max(len(r[i]) for r in rows) for i in (1, 2, 3)]

    p = doc["period"]
    lines = [f"harnesstat  {p['from']} to {p['to']}  ({p['days']} days, today included)"]
    if _status_line(doc, now):
        lines.append(_status_line(doc, now))
    lines += ["", *(f"{k:<{width}}{GAP}{v}" for k, v in top), ""]
    for name, pc, tok, req, extra in rows:
        cells = [f"{name:<{width}}", f"{pc:>{cols[0]}}", f"{tok:>{cols[1]}}", f"{req:>{cols[2]}}", extra]
        lines.append(GAP.join(cells).rstrip())
    lines += ["", f"{cost[0]:<{width}}{GAP}{cost[1]}", ""]
    note = "Tokens are input+output from local logs; cache not counted."
    if doc["requests_only"]:
        note += f" Shares exclude {', '.join(sorted(doc['requests_only']))}."
    lines.append(note)
    if first_run:
        lines.append(FIRST_RUN)
    lines.append("Next: harnesstat serve")
    return lines


def render(doc, now, encoding, first_run=False, locations=lambda: {}):
    """Text for stdout and whether the first-run line was included in it.

    doc must not be an 'error' document (the caller reports those on stderr).
    `locations` is only called for the one screen that lists where logs are looked for.
    """
    kind = state(doc)
    if kind == "not_initialized":
        return doc["answer"] + "\n", False
    status = _status_line(doc, now)
    if kind == "no_activity":
        lines = ([status] if status else []) + [f"No recorded activity in the last {doc['period']['days']} days."]
    elif kind == "no_logs":
        lines = ([status] if status else []) + ["No supported logs found. Run a supported CLI, then retry."]
        where = locations()
        width = max((len(name) for name in where), default=0)
        lines += [f"  {name:<{width}}  {', '.join(paths)}" for name, paths in where.items()]
    else:
        return "\n".join(_ledger(doc, now, dash(encoding), first_run)) + "\n", first_run
    return "\n".join(lines) + "\n", False
