"""Terminal rendering: the character card and the report table."""
import os
import re
import sys

W = 62  # inner width of the card
TOOL_COLOR = {"claude": 208, "codex": 42, "opencode": 75, "agy": 141}
RARITY_COLOR = {"common": 250, "rare": 75, "epic": 135, "legendary": 220}
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def color_on():
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ


def paint(text, code, bold=False, on=True):
    if not on:
        return text
    return f"\x1b[{'1;' if bold else ''}38;5;{code}m{text}\x1b[0m"


def dim(text, on=True):
    return f"\x1b[2m{text}\x1b[0m" if on else text


def human(n):
    for unit in ("", "K", "M", "B", "T"):
        if abs(n) < 1000 or unit == "T":
            return f"{n:.0f}" if not unit else f"{n:.1f}{unit}"
        n /= 1000


def vlen(s):
    return len(ANSI.sub("", s))


def bar(frac, width, code, on, empty=None):
    full = round(max(0, min(1, frac)) * width)
    return paint("█" * full, code, on=on) + dim("░" * (width - full), on)


def chip(text, code, on):
    return f"\x1b[1;38;5;16;48;5;{code}m {text} \x1b[0m" if on else f"[{text}]"


def hour_label(h):
    return f"{h % 12 or 12}{'am' if h < 12 else 'pm'}"


def render_card(p, window, on=True):
    rc = RARITY_COLOR[p["rarity"]]
    s = p["stats"]
    xp_frac = (p["xp"] - p["xp_floor"]) / (p["xp_next"] - p["xp_floor"])
    lines = [
        f"{paint('harnesstat', 255, True, on)}{' ' * (W - 10 - len(window))}{dim(window, on)}",
        "",
        chip("LV " + str(p["level"]), rc, on) + "  " + paint(p["title"], 255, True, on),
        dim(f"{p['rarity']} {p['class'].lower()}  ·  {s['active_days']} active days  ·  {s['sessions']} sessions", on),
        "",
        f"{dim('xp', on)}  {bar(xp_frac, 30, rc, on)}  {human(p['xp'])} {dim('/', on)} {human(p['xp_next'])}",
        "",
    ]
    attrs = list(p["attributes"].items())
    for i in range(0, len(attrs), 2):
        row = ""
        for name, v in attrs[i:i + 2]:
            row += f"{name:<8} {bar(v / 100, 12, rc, on)} {v:>3}     "
        lines.append(row.rstrip())
    lines += ["", dim("party", on)]
    for m in p["party"]:
        c = TOOL_COLOR.get(m["tool"], 250)
        name, klass = paint(m["tool"].ljust(9), c, True, on), dim(m["class"].ljust(10), on)
        lines.append(f"{name} {klass} lv {m['level']:<3} {bar(m['share'], 14, c, on)} "
                     f"{m['share'] * 100:>3.0f}%  {human(m['n'])} req")
    best = f"best {s['longest_streak']}d"
    lines += [
        "",
        f"{paint(human(s['tokens_out']), 255, True, on)} tokens written  {dim('≈', on)}  "
        f"{paint(str(s['novels']), 255, True, on)} novels",
        f"streak {paint(str(s['current_streak']) + 'd', 255, True, on)} {dim('(' + best + ')', on)}   "
        f"peak {paint(hour_label(s['peak_hour']), 255, True, on)}   "
        f"fav {paint(s['favorite_model'], 255, True, on)}",
        "",
        f"{dim('badges', on)} {sum(b['unlocked'] for b in p['badges'])}/{len(p['badges'])}  "
        + " ".join(paint(b["glyph"], rc, on=on) if b["unlocked"] else dim("·", on) for b in p["badges"]),
    ]
    top, bot = "╭" + "─" * (W + 2) + "╮", "╰" + "─" * (W + 2) + "╯"
    edge = paint("│", rc, on=on)
    body = [f"{edge} {ln}{' ' * max(0, W - vlen(ln))} {edge}" for ln in lines]
    return "\n".join([paint(top, rc, on=on), *body, paint(bot, rc, on=on)])


def render_table(rows, label, unpriced, on=True):
    """rows: {name: totals}. Sorted by fresh tokens, with a share-of-total bar."""
    cols = ("reqs", "in", "out", "cache", "cost$")
    total = {k: sum(t[k] for t in rows.values()) for k in ("n", "in_tok", "out_tok", "cache_read", "cache_write", "cost")}
    fresh = (total["in_tok"] + total["out_tok"]) or 1
    out = [dim(f"{label:<24}{cols[0]:>8}{cols[1]:>9}{cols[2]:>9}{cols[3]:>9}{cols[4]:>9}  share", on)]
    for name, t in rows.items():
        c = TOOL_COLOR.get(name, 250)
        share = (t["in_tok"] + t["out_tok"]) / fresh
        label = paint(str(name)[:23].ljust(24), c, on=on)
        out.append(f"{label}{t['n']:>8}{human(t['in_tok']):>9}{human(t['out_tok']):>9}"
                   f"{human(t['cache_read'] + t['cache_write']):>9}{t['cost']:>9.2f}  {bar(share, 10, c, on)}")
    out.append(f"{paint('total'.ljust(24), 255, True, on)}{total['n']:>8}"
               f"{human(total['in_tok']):>9}{human(total['out_tok']):>9}"
               f"{human(total['cache_read'] + total['cache_write']):>9}{total['cost']:>9.2f}")
    if unpriced:
        out += ["", dim(f"unpriced, left out of cost: {', '.join(unpriced)}", on),
                dim("add prices to ~/.config/harnesstat/pricing.toml", on)]
    return "\n".join(out)
