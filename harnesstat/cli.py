import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone

from . import __version__, brief, db, ingest, profile, report, term

PRESETS = {"today": 1, "week": 7, "month": 30}
COMMON = (("--tool", {"choices": list(ingest.SOURCES)}), ("--no-ingest", {"action": "store_true", "help": "skip refreshing from logs first"}))
BY = {"tool": "tools", "model": "models", "project": "projects"}


def table(data, by):
    if by == "day":
        rows = {}
        for r in data["daily"]:
            t = rows.setdefault(r["day"], {k: 0 for k in ("n", "in_tok", "out_tok", "cache_read", "cache_write", "cost")})
            for k in t:
                t[k] += r[k]
        rows = dict(sorted(rows.items()))
    else:
        rows = dict(sorted(data[BY[by]].items(), key=lambda kv: -(kv[1]["in_tok"] + kv[1]["out_tok"])))
    print(term.render_table(rows, by, data["unpriced_models"], term.color_on()))


def days_arg(text):
    try:
        return brief.check_days(int(text))
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a whole number from 1 to {brief.MAX_DAYS}") from None


def run_brief(a):
    """Prints one JSON document. Never creates the database: only --refresh does, by ingesting."""
    conn = None
    try:
        if a.refresh:
            writer = db.connect()
            try:
                ingest.run_all(writer, quiet=True)
            finally:
                writer.close()
        conn = db.connect_ro()
        out = brief.build(conn, a.days, datetime.now(timezone.utc))
    except sqlite3.Error as exc:  # the exception text can name the database file
        out = brief.unreadable(exc)
    finally:
        if conn:
            conn.close()
    json.dump(out, sys.stdout, indent=2)
    print()
    if out["status"] == "error":
        sys.exit(1)


def window_label(days):
    return {None: "all time", 1: "today", 7: "last 7 days", 30: "last 30 days"}.get(days, f"last {days} days")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="harnesstat", description="Unified usage stats for AI coding harnesses.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", metavar="{profile,today,week,month,report,ingest,serve,brief}")
    sub.add_parser("ingest", help="read harness logs into the local database")
    pf = sub.add_parser("profile", help="your character card (default)")
    pf.add_argument("--days", type=int, default=0, help="window in days, 0 = all time")
    pf.add_argument("--json", action="store_true")
    pf.add_argument("--no-ingest", action="store_true")
    for name in (*PRESETS, "report"):
        p = sub.add_parser(name, help=f"usage report ({name})")
        if name == "report":
            p.add_argument("--days", type=int, default=30, help="window in days, 0 = all time")
        p.add_argument("--by", choices=("tool", "model", "day", "project"), default="tool")
        p.add_argument("--tool", choices=list(ingest.SOURCES))
        p.add_argument("--json", action="store_true", help="machine-readable output")
        p.add_argument("--no-ingest", action="store_true", help="skip refreshing from logs first")
    b = sub.add_parser("brief", help="one JSON document for agents (reads the stored data, no ingest)")
    b.add_argument("--json", action="store_true", help="accepted for symmetry; the output is always JSON")
    b.add_argument("--days", type=days_arg, default=7, help=f"trailing calendar days, today included (1-{brief.MAX_DAYS})")
    b.add_argument("--refresh", action="store_true", help="ingest first (default: read the stored snapshot)")
    s = sub.add_parser("serve", help="local web dashboard")
    s.add_argument("--port", type=int, default=8787)
    s.add_argument("--no-ingest", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd is None:
        a = ap.parse_args(["profile"])
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if os.name == "nt":
        os.system("")  # enables ANSI escapes in the Windows console

    if a.cmd == "brief":
        return run_brief(a)

    conn = db.connect()
    try:
        if a.cmd == "ingest":
            ingest.run_all(conn)
        elif a.cmd == "profile":
            if not a.no_ingest:
                ingest.run_all(conn, quiet=True)
            data = report.summary(conn, a.days or None)
            card = profile.build(data)
            if a.json:
                json.dump(card, sys.stdout, indent=2)
                print()
            else:
                print(term.render_card(card, window_label(a.days or None), term.color_on()))
        elif a.cmd == "serve":
            from .server import serve
            if not a.no_ingest:
                ingest.run_all(conn, quiet=True)
            serve(a.port, ingest=not a.no_ingest)
        else:
            if not a.no_ingest:
                ingest.run_all(conn, quiet=True)
            days = PRESETS.get(a.cmd, getattr(a, "days", 30)) or None
            data = report.summary(conn, days, a.tool)
            if a.json:
                json.dump(data, sys.stdout, indent=2)
                print()
            else:
                table(data, a.by)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
