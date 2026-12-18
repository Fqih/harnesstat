# harnesstat

One place for usage stats across your AI coding harnesses: **Claude Code**, **Codex**, **opencode** and **Antigravity CLI (agy)**.

It reads the logs each tool already writes locally, normalizes them into a single SQLite database, and gives you a CLI, a JSON interface any agent can call, and a local web dashboard. No dependencies beyond Python 3.11+, nothing leaves your machine.

## Install

Linux, macOS and Windows (Python 3.11+):

```bash
pipx install harnesstat
```

Until the PyPI release is live, install straight from GitHub:

```bash
pipx install git+https://github.com/Fqih/harnesstat.git
```

Linux and macOS also have a one-line installer that can set up a timer and agent hints:

```bash
curl -fsSL https://raw.githubusercontent.com/Fqih/harnesstat/main/install.sh | bash
```

Options (pass with `bash -s -- ...`, or run `./install.sh` from a clone):

| flag | effect |
| --- | --- |
| `--timer` | systemd user timer that ingests hourly (Linux) |
| `--agents` | adds a short "how to get usage stats" note to `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, `~/.config/opencode/AGENTS.md`, `~/.gemini/GEMINI.md` (only where the directory exists) |
| `--uninstall` | removes the command, timer and agent notes; keeps your database |

Upgrading from `ai-usage` (0.1.x)? Running `install.sh` migrates the database, config, timer and agent notes.

## Use

```bash
harnesstat ingest                 # refresh the database from the logs
harnesstat today                  # also: week, month
harnesstat report --days 90 --by model
harnesstat week --json            # machine-readable, for agents and scripts
harnesstat serve                  # dashboard at http://127.0.0.1:8787
```

`--by` accepts `tool`, `model`, `day` or `project`; `--tool` filters to one harness. Reports refresh from the logs first unless `--no-ingest` is given.

### Dashboard

Daily stacked chart per tool, per-model and per-project breakdowns, a weekday x hour activity heatmap and the top sessions. It binds to `127.0.0.1` only and rejects foreign `Host` headers.

### Letting every harness see it

All four harnesses can run shell commands, so the CLI is the shared interface. `./install.sh --agents` writes a one-paragraph hint into each tool's global instruction file telling the agent to run `harnesstat week --json`.

## What is read

| tool | source | tokens |
| --- | --- | --- |
| Claude Code | `~/.claude/projects/**/*.jsonl` (`$CLAUDE_CONFIG_DIR`) | in, out, cache read/write |
| Codex | `~/.codex/sessions/**/*.jsonl` (`$CODEX_HOME`) | in, out, cached, reasoning |
| opencode | `~/.local/share/opencode/opencode.db` | in, out, cache, reasoning, cost |
| agy | `~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript_full.jsonl` | request count only (token counts are protobuf blobs) |

History is limited to what the tools keep. If a tool prunes old sessions, run `harnesstat ingest` regularly (`--timer`) so the database keeps them.

## Cost

Logs rarely contain prices, so cost is computed at query time from `~/.config/harnesstat/pricing.toml` (USD per 1M tokens, first matching pattern wins). See [`pricing.example.toml`](pricing.example.toml). Cost reported by the harness itself (opencode) is used as-is. Models without a price are listed as unpriced and left out of cost totals instead of being guessed.

## Data

Database: `~/.local/share/harnesstat/usage.db` (`$HARNESSTAT_DB` to override). One row per request, keyed by `(tool, session_id, msg_id)`, so re-ingesting is idempotent.

## Development

```bash
python -m unittest discover -s tests -t .
python -m harnesstat report --days 7
```

## License

MIT
