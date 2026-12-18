"""Keep the harnesstat note in an agent's global instruction file (used by install.sh --agents / --uninstall).

    python3 -m harnesstat.agentnote [--remove] FILE...

Everything works on bytes: the file is never decoded, so BOMs, CRLF, odd bytes and the user's own text
come out exactly as they went in. Only our own marked block is ever touched, and a file we cannot
recognise is left alone.
"""
import contextlib
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

BEGIN = b"<!-- harnesstat:brief begin -->"
END = b"<!-- harnesstat:brief end -->"
NOTE = (b"## AI usage stats", b"",
        b"To answer a question about token, request or cost usage across Claude Code, Codex, opencode and agy, "
        b"run `harnesstat brief --json` and quote its `answer` field in full, "
        b"including any \"partial\" or \"stale\" warning.")

# The block install.sh wrote before v0.4, byte for byte (taken from git history).
OLD_BEGIN = b"<!-- harnesstat:begin -->"
OLD_BLOCK = (OLD_BEGIN + b"\n## AI usage stats\n\n"
             b"For token, request or cost statistics across Claude Code, Codex, opencode and agy, "
             b"run `harnesstat week --json` (also: `today`, `month`, `report --days N --by tool|model|day|project`). "
             b"Dashboard: `harnesstat serve`.\n<!-- harnesstat:end -->")

BROKEN = object()


def newline_of(data):
    """The file's own line ending: the first one found, LF if there is none."""
    i = data.find(b"\n")
    return b"\r\n" if i > 0 and data[i - 1:i] == b"\r" else b"\n"


def block(nl=b"\n"):
    return nl.join((BEGIN, *NOTE, END))


def _marked(data):
    """(start, stop) of our block, None if there is none, BROKEN if the markers are not exactly one pair in order."""
    begins, ends = data.count(BEGIN), data.count(END)
    if begins == ends == 0:
        return None
    start, stop = data.find(BEGIN), data.find(END)
    return (start, stop + len(END)) if begins == ends == 1 and start < stop else BROKEN


def with_note(data):
    """(new bytes, outcome): added, replaced, migrated, unchanged or edited (= not ours to change)."""
    nl = newline_of(data)
    found = _marked(data)
    if found is BROKEN:
        return data, "edited"
    if found:
        new = data[:found[0]] + block(nl) + data[found[1]:]
        return new, "unchanged" if new == data else "replaced"
    if OLD_BLOCK in data:
        return data.replace(OLD_BLOCK, block(nl), 1), "migrated"
    if OLD_BEGIN in data:
        return data, "edited"  # an old block that was changed by hand
    if not data:
        return block(nl) + nl, "added"
    lead = b"" if data.endswith(b"\n") else nl  # finish the last line first
    return data + lead + nl + block(nl) + nl, "added"  # then one blank line, then the block


def without_note(data):
    """(new bytes, outcome): removed, absent or edited (= broken markers, left alone)."""
    found, old = _marked(data), False
    if found is BROKEN:
        return data, "edited"
    if not found:
        if OLD_BLOCK in data:
            start = data.find(OLD_BLOCK)
            found, old = (start, start + len(OLD_BLOCK)), True
        elif OLD_BEGIN in data:
            return data, "edited"
        else:
            return data, "absent"
    start, stop = found
    if start == 0 or data[start - 1:start] == b"\n":  # a block on its own lines takes its line ending with it
        for term in (b"\r\n", b"\n"):
            if data.startswith(term, stop):
                stop += len(term)
                break
        if not old:  # and the one blank line install put in front of it, never more
            before = data[:start]
            for term in (b"\r\n", b"\n"):
                if before.endswith(term) and (len(before) == len(term) or before[:-len(term)].endswith(b"\n")):
                    start -= len(term)
                    break
    return data[:start] + data[stop:], "removed"


def write_atomic(path, data):
    """Replace `path` (following a symlink to its target) so a failure leaves the original untouched."""
    target = Path(path).resolve()
    existing = target.exists()
    mode = stat.S_IMODE(target.stat().st_mode) if existing else 0o666 & ~_umask()
    backup = target.with_name(target.name + ".bak")
    if existing and not backup.exists():
        shutil.copy2(target, backup)  # once; never restored automatically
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


def _apply(path, change, writes):
    target = Path(path).resolve()
    data = target.read_bytes() if target.exists() else b""
    new, outcome = change(data)
    if outcome in writes:
        write_atomic(path, new)
    return outcome


def install(path):
    """Add or update the note in `path`. Writes nothing unless the bytes change."""
    return _apply(path, with_note, ("added", "replaced", "migrated"))


def remove(path):
    """Take the note out of `path`. A missing file is not created."""
    return _apply(path, without_note, ("removed",))


def main(argv):
    removing = bool(argv) and argv[0] == "--remove"
    status = 0
    for path in argv[1:] if removing else argv:
        try:
            outcome = (remove if removing else install)(path)
        except OSError as exc:
            print(f"agent note failed: {path} ({type(exc).__name__})", file=sys.stderr)
            status = 1
            continue
        if outcome == "edited":
            print(f"harnesstat: {path} has a harnesstat note with broken or hand-edited markers, so it was left untouched. "
                  f"Fix or delete the text from '{BEGIN.decode()}' to '{END.decode()}' by hand"
                  + ("." if removing else ", then run install.sh --agents again."), file=sys.stderr)
        elif outcome == "removed":
            print(f"agent note removed: {path}")
        elif outcome != "absent":
            print(f"agent hint: {path}")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
