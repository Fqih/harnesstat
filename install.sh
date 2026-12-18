#!/usr/bin/env bash
# harnesstat installer.
#   curl -fsSL https://raw.githubusercontent.com/Fqih/harnesstat/main/install.sh | bash
#   ./install.sh [--timer] [--agents] [--uninstall]
set -euo pipefail

REPO_URL="${HARNESSTAT_REPO:-https://github.com/Fqih/harnesstat.git}"
SRC_DIR="${HARNESSTAT_SRC:-$HOME/.local/share/harnesstat-src}"
BIN_DIR="${HARNESSTAT_BIN:-$HOME/.local/bin}"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/harnesstat"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
AGENT_FILES=("$HOME/.claude/CLAUDE.md" "$HOME/.codex/AGENTS.md" "$HOME/.config/opencode/AGENTS.md" "$HOME/.gemini/GEMINI.md")

want_timer=0 want_agents=0 uninstall=0
for arg in "$@"; do
  case "$arg" in
    --timer) want_timer=1 ;;
    --agents) want_agents=1 ;;
    --uninstall) uninstall=1 ;;
    -h|--help) sed -n '2,4p' "$0" 2>/dev/null || true; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

strip_block() {  # remove the marked block from file $1, if present; $2 = marker name
  local name="${2:-harnesstat}"
  [ -f "$1" ] && grep -qF "<!-- $name:begin -->" "$1" || return 0
  sed -i "/<!-- $name:begin -->/,/<!-- $name:end -->/d" "$1"
}

migrate_legacy() {  # this project was called ai-usage before 0.2.0
  systemctl --user disable --now ai-usage.timer 2>/dev/null || true
  rm -f "$UNIT_DIR/ai-usage.timer" "$UNIT_DIR/ai-usage.service" "$BIN_DIR/ai-usage"
  for f in "${AGENT_FILES[@]}"; do strip_block "$f" ai-usage; done
  local data="${XDG_DATA_HOME:-$HOME/.local/share}" conf="${XDG_CONFIG_HOME:-$HOME/.config}"
  [ -d "$data/ai-usage" ] && [ ! -e "$data/harnesstat" ] && mv "$data/ai-usage" "$data/harnesstat"
  [ -d "$conf/ai-usage" ] && [ ! -e "$conf/harnesstat" ] && mv "$conf/ai-usage" "$conf/harnesstat"
  return 0
}

if [ "$uninstall" = 1 ]; then
  systemctl --user disable --now harnesstat.timer 2>/dev/null || true
  rm -f "$UNIT_DIR/harnesstat.timer" "$UNIT_DIR/harnesstat.service" "$BIN_DIR/harnesstat"
  hs="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
  [ -d "$hs/harnesstat" ] || hs="$SRC_DIR"
  have_note_file=0
  for f in "${AGENT_FILES[@]}"; do if [ -f "$f" ]; then have_note_file=1; fi; done
  if [ "$have_note_file" = 1 ]; then
    if command -v python3 >/dev/null 2>&1 \
        && PYTHONPATH="$hs${PYTHONPATH:+:$PYTHONPATH}" python3 -c 'import harnesstat.agentnote' >/dev/null 2>&1; then
      for f in "${AGENT_FILES[@]}"; do
        [ -f "$f" ] || continue
        PYTHONPATH="$hs${PYTHONPATH:+:$PYTHONPATH}" python3 -m harnesstat.agentnote --remove "$f" || true  # it reports its own failures
      done
    else
      echo "Agent note not removed; remove the harnesstat block manually." >&2
    fi
  fi
  [ -d "$SRC_DIR/.git" ] && rm -rf "$SRC_DIR"
  echo "removed. database and config kept: ~/.local/share/harnesstat, $CONF_DIR"
  exit 0
fi

migrate_legacy

command -v python3 >/dev/null || { echo "python3 not found" >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
  || { echo "python >= 3.11 required (found $(python3 -V))" >&2; exit 1; }

here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -n "$here" ] && [ -d "$here/harnesstat" ]; then
  src="$here"                                  # running from a checkout
else
  command -v git >/dev/null || { echo "git not found" >&2; exit 1; }
  if [ -d "$SRC_DIR/.git" ]; then git -C "$SRC_DIR" pull --ff-only -q
  else git clone -q --depth 1 "$REPO_URL" "$SRC_DIR"; fi
  src="$SRC_DIR"
fi

mkdir -p "$BIN_DIR" "$CONF_DIR"
cat > "$BIN_DIR/harnesstat" <<EOF
#!/usr/bin/env bash
PYTHONPATH="$src\${PYTHONPATH:+:\$PYTHONPATH}" exec python3 -m harnesstat "\$@"
EOF
chmod +x "$BIN_DIR/harnesstat"
[ -f "$CONF_DIR/pricing.toml" ] || cp "$src/pricing.example.toml" "$CONF_DIR/pricing.toml"

if [ "$want_timer" = 1 ]; then
  mkdir -p "$UNIT_DIR"
  cat > "$UNIT_DIR/harnesstat.service" <<EOF
[Unit]
Description=harnesstat ingest

[Service]
Type=oneshot
ExecStart=$BIN_DIR/harnesstat ingest
EOF
  cat > "$UNIT_DIR/harnesstat.timer" <<EOF
[Unit]
Description=Hourly harnesstat ingest

[Timer]
OnBootSec=2min
OnUnitActiveSec=1h
Persistent=true

[Install]
WantedBy=timers.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now harnesstat.timer
fi

if [ "$want_agents" = 1 ]; then
  for f in "${AGENT_FILES[@]}"; do
    [ -d "$(dirname "$f")" ] || continue
    PYTHONPATH="$src${PYTHONPATH:+:$PYTHONPATH}" python3 -m harnesstat.agentnote "$f" || true  # it reports its own failures
  done
fi

case ":$PATH:" in *":$BIN_DIR:"*) ;; *) echo "note: add $BIN_DIR to PATH" ;; esac
echo "installed: $BIN_DIR/harnesstat  (try: harnesstat week, harnesstat serve)"
