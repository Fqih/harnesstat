"""Each module exposes scan(conn) -> number of events written, or None if its source is absent."""
from . import agy, claude, codex, opencode

SOURCES = {"claude": claude, "codex": codex, "opencode": opencode, "agy": agy}
