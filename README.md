# harnesstat

**Your AI coding stats as a character sheet.** One place for usage across Claude Code, Codex, opencode and Antigravity CLI: level, XP, attributes, badges, and a story card you can post.

<p align="center"><img src="docs/story-card.png" alt="Story card: level 37 Daylight Token Tamer" width="300"></p>

It reads the logs each tool already writes locally, merges them into one SQLite database, and gives you a terminal card, a JSON CLI any agent can call, and a local dashboard. No dependencies beyond Python 3.11+. Nothing leaves your machine.

<p align="center"><img src="docs/dashboard.png" alt="harnesstat dashboard" width="760"></p>

## Install

Linux, macOS and Windows (Python 3.11+):

```bash
pipx install harnesstat
```

Linux and macOS also have a one-line installer that can set up a timer and agent hints. `install.sh` is POSIX only: on Windows use `pipx install harnesstat` and add the agent note by hand (text under [Letting every harness see it](#letting-every-harness-see-it)).

```bash
curl -fsSL https://raw.githubusercontent.com/Fqih/harnesstat/main/install.sh | bash
```

Options (pass with `bash -s -- ...`, or run `./install.sh` from a clone):

| flag | effect |
| --- | --- |
| `--timer` | systemd user timer that ingests hourly (Linux) |
| `--agents` | adds a short "how to get usage stats" note to `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, `~/.config/opencode/AGENTS.md`, `~/.gemini/GEMINI.md` (only where the directory exists) |
| `--uninstall` | removes the command, the timer and the agent note (details below); keeps your database |

Upgrading from `ai-usage` (0.1.x)? Running `install.sh` migrates the database, config, timer and agent notes.

## Upgrading from 0.3

Pause the ingest timer and back up the SQLite database before running v0.4.0 for the first time. This version migrates the database schema automatically when the database is opened by the first harnesstat command.

1. **Pause the timer.** Linux: run `systemctl --user list-timers` and stop whichever of these exists: `systemctl --user stop harnesstat.timer`, or, from a very old install, `systemctl --user stop ai-usage.timer`. Do not assume the legacy one is present. macOS and Windows have no timer yet, so there is nothing to pause.
2. **Back up the database** before any harnesstat command from the new version. The database is `$HARNESSTAT_DB` if set, else `$XDG_DATA_HOME/harnesstat/usage.db` if set, else `~/.local/share/harnesstat/usage.db`. The same default applies on every OS, so on Windows it is `%USERPROFILE%\.local\share\harnesstat\usage.db` (read from the code, not run on Windows).

   Save this as `backup.py`. It opens the database read-only first, refuses to overwrite an existing backup, and removes the new file if the copy fails:

   ```python
   import os, sqlite3, sys
   from pathlib import Path
   src, dst = sys.argv[1:3]
   s = sqlite3.connect(Path(src).resolve().as_uri() + "?mode=ro", uri=True)
   open(dst, "xb").close()   # fails if dst already exists; never overwrites a backup
   d = sqlite3.connect(dst)
   try:
       s.backup(d)
   except Exception as e:
       d.close(); s.close(); os.unlink(dst)
       raise SystemExit("backup failed: " + type(e).__name__)
   r = d.execute("PRAGMA integrity_check").fetchone()[0]
   print(r); d.close(); s.close()
   sys.exit(r != "ok")
   ```

   Run it with a new backup name: `python3 backup.py DB_PATH BACKUP_PATH` (on Windows use `py` or `python` instead of `python3`). It must print `ok`. Anything else: stop and do not upgrade.
3. **Upgrade** and run harnesstat.
4. **Re-enable the timer.** Linux: start the same timer you stopped, for example `systemctl --user start harnesstat.timer`.

The migration is additive: one new column (`events.offset_minutes`, filled in for existing rows) and one new table (`meta`). It cannot be cleanly undone. The backup is the only way back to the 0.3 schema.

## Use

```bash
harnesstat                      # last 7 days as a plain ledger: requests, tokens, share per tool, cost
harnesstat profile              # the character card
harnesstat serve                # dashboard at http://127.0.0.1:8787, with the story card maker
harnesstat today                # also: week, month
harnesstat report --days 90 --by model
harnesstat week --json          # machine-readable, for agents and scripts
harnesstat ingest               # refresh the database from the logs
```

`harnesstat serve` does not perform reverse DNS lookups at startup. It binds to `127.0.0.1` only, and the URL it prints uses that address. The Host header allowlist accepts `localhost:<port>` and `127.0.0.1:<port>`.

`--by` accepts `tool`, `model`, `day` or `project`; `--tool` filters to one harness. Commands refresh from the logs first unless `--no-ingest` is given.

If the reader of the output goes away (`harnesstat | head`), the ledger and `brief` stop quietly with exit code 0. That handling covers only those two: `report`, `week` and the other commands do not have it and may print a Python error.

**Deprecated:** `harnesstat profile --json` prints one line on stderr saying "profile --json is deprecated and will be removed with the RPG profile in a later release." Its output on stdout is unchanged.

**Changed:** running `harnesstat` with no arguments used to print the character card and now prints the ledger. The card is still `harnesstat profile`. `harnesstat --no-ingest` shows the stored data without reading the logs and never creates the database.

### Story card

Open the dashboard, type a name in the top bar, press **Make story card**, then **Save PNG** or **Copy image**. It is 1080 x 1920, sized for Instagram, TikTok and WhatsApp stories. The card only holds totals: project names and file paths are never drawn on it. The dashboard also has a **Hide project names** switch for screenshots of the logbook.

### How the game works

| thing | rule |
| --- | --- |
| XP | input tokens + 4 x output tokens + cache tokens / 100 |
| Level | `floor(sqrt(XP / 25000))`, so each level costs more than the last |
| Rarity | common, rare from level 10, epic from 25, legendary from 50 |
| Title | peak working hours ("Night-Owl", "Early-Bird", "Daylight", "Dusk") + a rank from "Prompt Rookie" to "Archmage of Tokens" |
| Class | follows your biggest harness: Claude Archmage, Codex Artificer, opencode Ranger, agy Navigator |
| Attributes | Output, Context, Stamina (longest streak), Range (models and harnesses used), Grind (requests), each 0 to 100 |
| Badges | 12 unlockable, such as Marathoner (7-day streak), Night shift, Novelist (1 novel of output) and Cache hoarder |

A "novel" is 120,000 output tokens. Change the window with the dropdown (all time, last year, 90, 30 or 7 days) and your character follows it.

### Letting every harness see it

All four harnesses can run shell commands, so the CLI is the shared interface. `./install.sh --agents` adds this note to each tool's global instruction file (only where the tool's folder exists):

```
<!-- harnesstat:brief begin -->
## AI usage stats

To answer a question about token, request or cost usage across Claude Code, Codex, opencode and agy, run `harnesstat brief --json` and quote its `answer` field in full, including any "partial" or "stale" warning.
<!-- harnesstat:brief end -->
```

On Windows, where `install.sh` does not run, paste those lines into the same file by hand.

How the installer treats your file:

- It reads and writes bytes and never re-encodes the file. Everything outside the note stays byte for byte as it was: CRLF line endings, a UTF-8 BOM, text without a final newline, your own edits.
- A new note goes at the end, after one blank line, in the file's own line ending (the first one it finds, LF if there is none). If the last line had no newline, one is added first.
- Running it again replaces the note between its two marker lines and nothing else. If the text is already current the file is not touched.
- The note written before v0.4 (between `<!-- harnesstat:begin -->` and `<!-- harnesstat:end -->`) is replaced, or removed on uninstall, only when it matches what the old installer wrote exactly. If it was edited by hand, or the new markers are broken, duplicated or out of order, the file is left alone and a hint goes to stderr.
- Each write is atomic (a temp file in the same folder, then rename), keeps the file mode, follows a symlink to its target, and saves the original once as `<name>.bak`. The `.bak` is never restored automatically.

`./install.sh --uninstall` removes the note and the one blank line the installer put in front of it, so install followed by uninstall gives back the original bytes. Two exceptions: a file that had no final newline comes back with one extra `\n`, and a file that did not exist before is left behind empty. The pre-v0.4 note is removed on its own, without touching blank lines around it.

If `python3` is not on `PATH`, or the `harnesstat` package cannot be imported from the install location, `--uninstall` still removes everything else and prints `Agent note not removed; remove the harnesstat block manually.` on stderr; delete the block between the two marker lines by hand. If the helper runs but fails (for example it cannot write the file), it prints its own error instead and that message is not shown.

## Brief (for agents)

`harnesstat brief` prints one JSON document and nothing else on stdout. It reads the stored data and does not ingest unless you pass `--refresh`. `--days N` (1-366, default 7) is a trailing window of calendar days, today included. `--json` is accepted and changes nothing.

```
v                 1
status            error | not_initialized | partial | stale | ok   (first match wins, in this order)
period            {days, from, to}
ingest            {last_ingest, failures[]}    failures = tools whose last ingest failed
coverage          {tool: {first_log, days_with_logs, days_in_period}}
tools             {tool: {requests, tokens_in_out, tokens_share}}   only tools whose logs carry tokens
requests_by_tool  {tool: requests}              activity, not tokens
requests_only     {tool: requests}              tools with no token counts (agy)
cost              {status: unpriced | partial | priced, usd}        usd is null unless every model is priced
unpriced_models   [model, ...]
answer            one deterministic sentence
```

- With no events at all there are two different answers, and they are not merged: every source failed on the last run gives status `not_initialized` and `ingest failed: <tools>`; some sources failed and some did not gives status `partial` and `partial: <tool> failed. No supported logs found.`; nothing failed gives status `ok` and `No supported logs found.`.
- `error`, `not_initialized`: only `v`, `status`, `answer`. `error` means the database file cannot be read (`Database unreadable (<TypeName>).`, exit code 1). `not_initialized` means there is no database, or nothing was ever ingested; if an ingest was tried and every source failed, the answer names the tools.
- `stale`: the last successful ingest is more than 6 hours old. `partial`: some source failed on its last run; it can also be stale, and the answer says so.
- `tokens_in_out` is input plus output; cache is not counted. `tokens_share` is a fraction of the in+out tokens of the tools that record them, rounded to 4 decimals, and is 0 for every tool when no tokens were recorded. Percentages in `answer` are whole numbers computed from the raw counts, rounded half up, and need not add up to 100.
- No project names, paths, session ids or host names appear in the output. Model names do (they may contain `/`).

## What is read

| tool | source | tokens |
| --- | --- | --- |
| Claude Code | `~/.claude/projects/**/*.jsonl` (`$CLAUDE_CONFIG_DIR`) | in, out, cache read/write |
| Codex | `~/.codex/sessions/**/*.jsonl` (`$CODEX_HOME`) | in, out, cached, reasoning |
| opencode | `~/.local/share/opencode/opencode.db` | in, out, cache, reasoning, cost |
| agy | `~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript_full.jsonl` | request count only (token counts are protobuf blobs) |

A tool's top-level folder (or database) that exists but cannot be read is reported as an error, not as zero events. Unreadable subfolders inside it are skipped silently by Python's `rglob`, so that tool can report fewer events without an error.

History is limited to what the tools keep. If a tool prunes old sessions, run `harnesstat ingest` regularly (`--timer`) so the database keeps them.

## Cost

Logs rarely contain prices, so cost is computed at query time from `~/.config/harnesstat/pricing.toml` (USD per 1M tokens, first matching pattern wins). See [`pricing.example.toml`](pricing.example.toml). Cost reported by the harness itself (opencode) is used as-is. Models without a price are listed as unpriced and left out of cost totals instead of being guessed.

## Data

Database: `~/.local/share/harnesstat/usage.db` (`$HARNESSTAT_DB` to override). One row per request, keyed by `(tool, session_id, msg_id)`, so re-ingesting is idempotent.

### Time zones

Logs record UTC, not where you were. Each request stores a UTC offset in minutes (`offset_minutes`), taken from this machine's timezone rules for that request's own timestamp, so daylight saving is right. The offset is frozen when the request is first ingested and kept on re-ingest. Rows written before this column existed are backfilled the same way using the rules of the machine that runs the migration, so if you have moved timezone, days before the move may be off by the difference. Days, streaks and peak hour all use the stored offset. No timezone database is needed.

## Development

```bash
python -m unittest discover -s tests -t .
python -m harnesstat report --days 7
PYTHONPATH=. HARNESSTAT_DB=/tmp/demo.db python scripts/seed_demo.py   # synthetic data for screenshots
```

## License

MIT
