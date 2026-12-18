import fnmatch
import os
import tomllib
from pathlib import Path


def path():
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(os.environ.get("HARNESSTAT_PRICING") or Path(base) / "harnesstat" / "pricing.toml")


def load():
    p = path()
    if not p.is_file():
        return []
    with open(p, "rb") as fh:
        return tomllib.load(fh).get("price", [])


def cost(prices, model, in_tok, out_tok, cache_read, cache_write):
    """USD for one group of tokens, or None when no pattern matches the model."""
    for p in prices:
        if fnmatch.fnmatch(model or "", p["match"]):
            return (in_tok * p.get("input", 0) + out_tok * p.get("output", 0)
                    + cache_read * p.get("cache_read", 0) + cache_write * p.get("cache_write", 0)) / 1e6
    return None
