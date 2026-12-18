"""Turn a report.summary() dict into a game-style character sheet.

Pure functions over the summary, so the CLI card, the dashboard and the share image
all show the same numbers.
"""
import math
from datetime import date, timedelta

LEVEL_BASE = 25_000  # XP needed for level n is LEVEL_BASE * n^2
TITLES = [(1, "Prompt Rookie"), (5, "Script Apprentice"), (10, "Agent Wrangler"), (20, "Context Surgeon"),
          (30, "Token Tamer"), (45, "Harness Master"), (60, "Loop Architect"), (80, "Singularity Adept"),
          (100, "Archmage of Tokens")]
RARITY = [(1, "common"), (10, "rare"), (25, "epic"), (50, "legendary")]
CLASSES = {"claude": "Archmage", "codex": "Artificer", "opencode": "Ranger", "agy": "Navigator"}
CHRONO = [(range(0, 6), "Night-Owl"), (range(6, 12), "Early-Bird"), (range(12, 18), "Daylight"), (range(18, 24), "Dusk")]
TOKENS_PER_NOVEL = 120_000  # ~90k words


def xp_of(t):
    """Output counts most, cache least: cache is huge but nearly free to produce."""
    return t["in_tok"] + 4 * t["out_tok"] + (t["cache_read"] + t["cache_write"]) // 100


def level_of(xp):
    lvl = max(1, int(math.sqrt(xp / LEVEL_BASE)))
    return lvl, LEVEL_BASE * lvl * lvl, LEVEL_BASE * (lvl + 1) ** 2


def _pick(table, lvl):
    return [name for floor, name in table if lvl >= floor][-1]


def _score(x, target):
    return min(100, round(100 * math.log10(1 + x) / math.log10(1 + target)))


def streaks(days):
    """(longest, current) runs of consecutive active days; current counts if it ends today or yesterday."""
    ds = sorted({date.fromisoformat(d) for d in days})
    longest = run = 0
    prev = None
    for d in ds:
        run = run + 1 if prev and d - prev == timedelta(days=1) else 1
        longest, prev = max(longest, run), d
    current = run if prev and (date.today() - prev).days <= 1 else 0
    return longest, current


def _badges(f):
    return [
        ("Polyglot", "✦", "Use 3 different harnesses", f["tools"] >= 3),
        ("Model collector", "❖", "Use 10 different models", f["models"] >= 10),
        ("Marathoner", "♞", "7-day streak", f["longest"] >= 7),
        ("Iron will", "♛", "30-day streak", f["longest"] >= 30),
        ("Night shift", "☾", "100 requests between midnight and 5am", f["night"] >= 100),
        ("Weekend warrior", "⚑", "20% of requests on weekends", f["weekend_share"] >= 0.2),
        ("Novelist", "✎", "Write 1 novel of output", f["novels"] >= 1),
        ("Cache hoarder", "◉", "1 billion cached tokens", f["cache"] >= 1e9),
        ("Heavy day", "↯", "500 requests in one day", f["busiest_n"] >= 500),
        ("Centurion", "✪", "100 sessions", f["sessions"] >= 100),
        ("Grinder", "✚", "10,000 requests", f["requests"] >= 10_000),
        ("Level 25", "★", "Reach level 25", f["level"] >= 25),
    ]


def build(summary):
    tools = summary["tools"]
    tot = {k: sum(t[k] for t in tools.values()) for k in ("n", "in_tok", "out_tok", "cache_read", "cache_write", "cost")}
    xp = xp_of(tot)
    lvl, floor, ceil = level_of(xp)
    by_day = {}
    for r in summary["daily"]:
        by_day[r["day"]] = by_day.get(r["day"], 0) + r["n"]
    longest, current = streaks(by_day)
    hours = [0] * 24
    weekend = 0
    for h in summary["heat"]:
        hours[h["hour"]] += h["n"]
        weekend += h["n"] if h["dow"] in (0, 6) else 0
    peak = max(range(24), key=hours.__getitem__) if any(hours) else 12
    busiest = max(by_day.items(), key=lambda kv: kv[1], default=("-", 0))
    fav = max(summary["models"].items(), key=lambda kv: kv[1]["in_tok"] + kv[1]["out_tok"], default=("-", None))[0]
    party = sorted(({"tool": k, "class": CLASSES.get(k, "Wanderer"), "xp": xp_of(t), "n": t["n"],
                     "tokens": t["in_tok"] + t["out_tok"]} for k, t in tools.items()), key=lambda p: -p["xp"])
    for p in party:
        p["level"] = level_of(p["xp"])[0]
        p["share"] = p["xp"] / xp if xp else 0
    facts = {"tools": len(tools), "models": len(summary["models"]), "longest": longest, "night": sum(hours[0:5]),
             "weekend_share": weekend / tot["n"] if tot["n"] else 0, "novels": tot["out_tok"] / TOKENS_PER_NOVEL,
             "cache": tot["cache_read"] + tot["cache_write"], "busiest_n": busiest[1],
             "sessions": summary["session_count"], "requests": tot["n"], "level": lvl}
    chrono = next(name for rng, name in CHRONO if peak in rng)
    return {
        "level": lvl, "xp": xp, "xp_floor": floor, "xp_next": ceil, "rarity": _pick(RARITY, lvl),
        "title": f"{chrono} {_pick(TITLES, lvl)}", "class": party[0]["class"] if party else "Wanderer",
        "attributes": {
            "Output": _score(tot["out_tok"], 20e6), "Context": _score(facts["cache"], 3e9),
            "Stamina": min(100, round(longest / 30 * 100)), "Range": min(100, facts["models"] * 8 + facts["tools"] * 10),
            "Grind": _score(tot["n"], 50_000)},
        "stats": {"requests": tot["n"], "tokens_out": tot["out_tok"], "tokens_in": tot["in_tok"], "cache": facts["cache"],
                  "sessions": facts["sessions"], "active_days": len(by_day), "longest_streak": longest,
                  "current_streak": current, "peak_hour": peak, "busiest_day": busiest[0], "busiest_requests": busiest[1],
                  "favorite_model": fav, "novels": round(facts["novels"], 1), "cost": tot["cost"]},
        "party": party,
        "badges": [{"name": n, "glyph": g, "hint": h, "unlocked": bool(u)} for n, g, h, u in _badges(facts)],
    }
