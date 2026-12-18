#!/usr/bin/env bash
# ai-usage installer.
#   curl -fsSL https://raw.githubusercontent.com/Fqih/ai-usage/main/install.sh | bash
#   ./install.sh [--timer] [--agents] [--uninstall]
set -euo pipefail

REPO_URL="${AI_USAGE_REPO:-https://github.com/Fqih/ai-usage.git}"
SRC_DIR="${AI_USAGE_SRC:-$HOME/.local/share/ai-usage-src}"
BIN_DIR="${AI_USAGE_BIN:-$HOME/.local/bin}"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/ai-usage"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
MARK_BEGIN="<!-- ai-usage:begin -->"
MARK_END="<!-- ai-usage:end -->"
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

strip_block() {  # remove the marked block from file $1, if present
  [ -f "$1" ] && grep -qF "$MARK_BEGIN" "$1" || return 0
  sed -i "/$MARK_BEGIN/,/$MARK_END/d" "$1"
}

if [ "$uninstall" = 1 ]; then
  systemctl --user disable --now ai-usage.timer 2>/dev/null || true
  rm -f "$UNIT_DIR/ai-usage.timer" "$UNIT_DIR/ai-usage.service" "$BIN_DIR/ai-usage"
  for f in "${AGENT_FILES[@]}"; do strip_block "$f"; done
  [ -d "$SRC_DIR/.git" ] && rm -rf "$SRC_DIR"
  echo "removed. database and config kept: ~/.local/share/ai-usage, $CONF_DIR"
  exit 0
fi

command -v python3 >/dev/null || { echo "python3 not found" >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
  || { echo "python >= 3.11 required (found $(python3 -V))" >&2; exit 1; }

here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -n "$here" ] && [ -d "$here/ai_usage" ]; then
  src="$here"                                  # running from a checkout
else
  command -v git >/dev/null || { echo "git not found" >&2; exit 1; }
  if [ -d "$SRC_DIR/.git" ]; then git -C "$SRC_DIR" pull --ff-only -q
  else git clone -q --depth 1 "$REPO_URL" "$SRC_DIR"; fi
  src="$SRC_DIR"
fi

mkdir -p "$BIN_DIR" "$CONF_DIR"
cat > "$BIN_DIR/ai-usage" <<EOF
#!/usr/bin/env bash
PYTHONPATH="$src\${PYTHONPATH:+:\$PYTHONPATH}" exec python3 -m ai_usage "\$@"
EOF
chmod +x "$BIN_DIR/ai-usage"
[ -f "$CONF_DIR/pricing.toml" ] || cp "$src/pricing.example.toml" "$CONF_DIR/pricing.toml"

if [ "$want_timer" = 1 ]; then
  mkdir -p "$UNIT_DIR"
  cat > "$UNIT_DIR/ai-usage.service" <<EOF
[Unit]
Description=ai-usage ingest

[Service]
Type=oneshot
ExecStart=$BIN_DIR/ai-usage ingest
EOF
  cat > "$UNIT_DIR/ai-usage.timer" <<EOF
[Unit]
Description=Hourly ai-usage ingest

[Timer]
OnBootSec=2min
OnUnitActiveSec=1h
Persistent=true

[Install]
WantedBy=timers.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now ai-usage.timer
fi

if [ "$want_agents" = 1 ]; then
  block="$MARK_BEGIN
## AI usage stats

For token, request or cost statistics across Claude Code, Codex, opencode and agy, run \`ai-usage week --json\` (also: \`today\`, \`month\`, \`report --days N --by tool|model|day|project\`). Dashboard: \`ai-usage serve\`.
$MARK_END"
  for f in "${AGENT_FILES[@]}"; do
    [ -d "$(dirname "$f")" ] || continue
    strip_block "$f"
    printf '\n%s\n' "$block" >> "$f"
    echo "agent hint: $f"
  done
fi

case ":$PATH:" in *":$BIN_DIR:"*) ;; *) echo "note: add $BIN_DIR to PATH" ;; esac
echo "installed: $BIN_DIR/ai-usage  (try: ai-usage week, ai-usage serve)"
