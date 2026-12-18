"""Log readers, one module per harness.

Each module exposes:
  scan(conn)   number of events written (0 is fine), or None if the source's location does not exist
  locations()  where it looks, shortened with ~ (for the terminal empty state only)
  HAS_TOKENS   whether its logs carry token counts; if False, zero token columns mean unknown
"""
import sys

from .. import db
from . import agy, claude, codex, opencode

SOURCES = {"claude": claude, "codex": codex, "opencode": opencode, "agy": agy}


def run_all(conn, quiet=False):
    """Ingest every source, each in its own transaction, and record how each one did.

    ok      the source was available and finished, even with zero events
    err     it raised (including a location that exists but cannot be read); its writes are rolled back
    unused  its location does not exist

    Returns {tool: outcome}. Only the outcome and a timestamp are stored, never the exception text.
    """
    results = {}
    for name, mod in SOURCES.items():
        try:
            # ponytail: per-source transaction is the ceiling. If one parser bug keeps blocking a
            # source, upgrade to commit-per-file so the files before the bad one are kept.
            with conn:  # commits on success, rolls back on any exception, KeyboardInterrupt included
                n = mod.scan(conn)
        except Exception as exc:  # never KeyboardInterrupt: Ctrl-C must stop the run
            results[name] = "err"
            print(f"{name}: error: {exc}", file=sys.stderr)
            continue
        results[name] = "unused" if n is None else "ok"
        if not quiet:
            print(f"{name}: {'not found' if n is None else f'{n} events'}")
    db.record_run(conn, results)  # after the commits and rollbacks, so err:<tool> survives
    conn.commit()
    return results
