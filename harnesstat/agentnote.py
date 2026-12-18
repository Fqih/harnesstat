"""Keep the harnesstat note in an agent's global instruction file (used by install.sh --agents).

    python3 -m harnesstat.agentnote FILE

Only the text between our own markers is ever replaced. A file we cannot recognise is left alone.
"""
import contextlib
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

BEGIN = b"# harnesstat: brief begin"
END = b"# harnesstat: brief end"
NOTE = (b"## AI usage stats\n\n"
        b"To answer a question about token, request or cost usage across Claude Code, Codex, opencode and agy, "
        b"run `harnesstat brief --json` and quote its `answer` field in full, "
        b"including any \"partial\" or \"stale\" warning.")
BLOCK = BEGIN + b"\n" + NOTE + b"\n" + END

# The block install.sh wrote before this one, byte for byte (HTML comment markers).
OLD_BEGIN = b"<!-- harnesstat:begin -->"
OLD_BLOCK = (OLD_BEGIN + b"\n## AI usage stats\n\n"
             b"For token, request or cost statistics across Claude Code, Codex, opencode and agy, "
             b"run `harnesstat week --json` (also: `today`, `month`, `report --days N --by tool|model|day|project`). "
             b"Dashboard: `harnesstat serve`.\n<!-- harnesstat:end -->")


def updated(data):
    """(new bytes, outcome) where outcome is added, replaced, migrated, unchanged or edited (= left alone)."""
    start = data.find(BEGIN)
    if start >= 0:
        stop = data.find(END, start + len(BEGIN))
        if stop < 0:
            return data, "edited"  # a begin marker with no end: not ours to guess at
        new = data[:start + len(BEGIN)] + b"\n" + NOTE + b"\n" + data[stop:]
        return new, "unchanged" if new == data else "replaced"
    if OLD_BLOCK in data:
        return data.replace(OLD_BLOCK, BLOCK, 1), "migrated"
    if OLD_BEGIN in data:
        return data, "edited"  # an old block that was changed by hand
    return data + b"\n" + BLOCK + b"\n", "added"


def write_atomic(path, data):
    """Replace `path` (following a symlink to its target) so a failure leaves the original untouched."""
    target = Path(path).resolve()
    existing = target.exists()
    mode = stat.S_IMODE(target.stat().st_mode) if existing else 0o666 & ~_umask()
    backup = target.with_name(target.name + ".bak")
    if existing and not backup.exists():
        shutil.copy2(target, backup)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")  # same folder: same filesystem
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _umask():
    mask = os.umask(0)
    os.umask(mask)
    return mask


def install(path):
    """Add or update the note in `path`. Returns the outcome; writes nothing unless the bytes change."""
    target = Path(path).resolve()
    data = target.read_bytes() if target.exists() else b""
    new, outcome = updated(data)
    if outcome in ("added", "replaced", "migrated"):
        write_atomic(path, new)
    return outcome


def main(argv):
    status = 0
    for path in argv:
        try:
            outcome = install(path)
        except OSError as exc:
            print(f"agent hint failed: {path} ({type(exc).__name__})", file=sys.stderr)
            status = 1
            continue
        if outcome == "edited":
            print(f"harnesstat: {path} has a harnesstat block that was edited by hand, so it was left untouched. "
                  f"Replace it with the note from the README (between '{BEGIN.decode()}' and '{END.decode()}'), "
                  "or delete the block and run install.sh --agents again.", file=sys.stderr)
        else:
            print(f"agent hint: {path}")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
