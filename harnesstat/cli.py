import argparse
import json
import sys

from . import __version__, db, ingest, report

PRESETS = {"today": 1, "week": 7, "month": 30}
BY = {"tool": "tools", "model": "models", "project": "projects"}


def human(n):
    for unit in ("", "K", "M", "B"):
        if abs(n) < 1000 or unit == "B":
            return f"{n:.0f}" if not unit else f"{n:.1f}{unit}"
        n /= 1000


def run_ingest(conn, quiet=False):
    for name, mod in ingest.SOURCES.items():
        try:
            n = mod.scan(conn)
        except Exception as exc:  # one broken source must not block the others
            print(f"{name}: error: {exc}", file=sys.stderr)
            continue
        conn.commit()
        if not quiet:
            print(f"{name}: {'not found' if n is None else f'{n} events'}")


def table(data, by):
    if by == "day":
        rows = {}
        for r in data["daily"]:
            t = rows.setdefault(r["day"], dict(n=0, in_tok=0, out_tok=0, cache_read=0, cache_write=0, cost=0))
            for k in t:
                t[k] += r[k]
        rows = dict(sorted(rows.items()))
    else:
        rows = dict(sorted(data[BY[by]].items(), key=lambda kv: -(kv[1]["in_tok"] + kv[1]["out_tok"])))
    print(f"{by:<28} {'reqs':>7} {'in':>8} {'out':>8} {'cache_r':>9} {'cache_w':>9} {'cost$':>9}")
    tot = dict(n=0, in_tok=0, out_tok=0, cache_read=0, cache_write=0, cost=0)
    for k, t in rows.items():
        print(f"{str(k)[:28]:<28} {t['n']:>7} {human(t['in_tok']):>8} {human(t['out_tok']):>8} "
              f"{human(t['cache_read']):>9} {human(t['cache_write']):>9} {t['cost']:>9.2f}")
        for c in tot:
            tot[c] += t[c]
    print(f"{'TOTAL':<28} {tot['n']:>7} {human(tot['in_tok']):>8} {human(tot['out_tok']):>8} "
          f"{human(tot['cache_read']):>9} {human(tot['cache_write']):>9} {tot['cost']:>9.2f}")
    if data["unpriced_models"]:
        print(f"\nunpriced (cost excludes): {', '.join(data['unpriced_models'])} -> add to pricing.toml")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="harnesstat", description="Unified usage stats for AI coding harnesses.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ingest", help="read harness logs into the local database")
    for name in (*PRESETS, "report"):
        p = sub.add_parser(name, help=f"usage report ({name})")
        if name == "report":
            p.add_argument("--days", type=int, default=30, help="window in days, 0 = all time")
        p.add_argument("--by", choices=("tool", "model", "day", "project"), default="tool")
        p.add_argument("--tool", choices=list(ingest.SOURCES))
        p.add_argument("--json", action="store_true", help="machine-readable output")
        p.add_argument("--no-ingest", action="store_true", help="skip refreshing from logs first")
    s = sub.add_parser("serve", help="local web dashboard")
    s.add_argument("--port", type=int, default=8787)
    s.add_argument("--no-ingest", action="store_true")
    a = ap.parse_args(argv)

    conn = db.connect()
    if a.cmd == "ingest":
        run_ingest(conn)
    elif a.cmd == "serve":
        from .server import serve
        if not a.no_ingest:
            run_ingest(conn, quiet=True)
        serve(a.port)
    else:
        if not a.no_ingest:
            run_ingest(conn, quiet=True)
        days = PRESETS.get(a.cmd, getattr(a, "days", 30)) or None
        data = report.summary(conn, days, a.tool)
        if a.json:
            json.dump(data, sys.stdout, indent=2)
            print()
        else:
            table(data, a.by)


if __name__ == "__main__":
    main()
