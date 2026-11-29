#!/usr/bin/env bash
set -euo pipefail

DRY_RUN=0
INSTALL_SCHEDULE=1
WITH_REPORT_SCRIPT=0
BIN_DIR="${HUBBAHUBBA_BIN_DIR:-$HOME/bin}"
DATA_DIR="${HUBBAHUBBA_DIR:-$HOME/.claude/hubbahubba}"
AUTODREAM_DIR="${AUTODREAM_DIR:-$HOME/.claude/autodream}"

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

Options:
  --dry-run             Print actions without modifying anything
  --no-schedule         Skip installing the macOS launchd job
  --with-report-script  Register `hubbahubba report-script` in cc-autodream's report-scripts.conf
  --bin-dir DIR         Directory for the symlinked CLI (default: ~/bin)
  -h, --help            Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --no-schedule) INSTALL_SCHEDULE=0 ;;
    --with-report-script) WITH_REPORT_SCRIPT=1 ;;
    --bin-dir) shift; BIN_DIR="$1" ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 64 ;;
  esac
  shift
done

REPO_ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_BIN="$REPO_ROOT/bin/hubbahubba"
DEST_BIN="$BIN_DIR/hubbahubba"
CONF_FILE="$DATA_DIR/config"

run_cmd() {
  if [ "$DRY_RUN" = 1 ]; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

echo "Installing hubbahubba from $REPO_ROOT"
run_cmd chmod +x "$SRC_BIN"
run_cmd mkdir -p "$BIN_DIR" "$DATA_DIR/logs" "$DATA_DIR/digests" "$DATA_DIR/state"
run_cmd ln -sfn "$SRC_BIN" "$DEST_BIN"
echo "  symlinked $DEST_BIN -> $SRC_BIN"

if [ ! -f "$CONF_FILE" ]; then
  run_cmd cp "$REPO_ROOT/example/config.example" "$CONF_FILE"
  run_cmd chmod 600 "$CONF_FILE"
  echo "  wrote starter config to $CONF_FILE"
else
  echo "  kept existing config at $CONF_FILE"
fi

if [ "$WITH_REPORT_SCRIPT" = 1 ]; then
  RS_CONF="$AUTODREAM_DIR/report-scripts.conf"
  ENTRY="hubbahubba $DEST_BIN report-script"
  if [ "$DRY_RUN" = 1 ]; then
    echo "[dry-run] append '$ENTRY' to $RS_CONF if absent"
  else
    mkdir -p "$AUTODREAM_DIR"
    if [ ! -f "$RS_CONF" ] || ! grep -Eq '^[[:space:]]*hubbahubba[[:space:]]' "$RS_CONF"; then
      printf '%s\n' "$ENTRY" >> "$RS_CONF"
      echo "  registered report-script in $RS_CONF"
    else
      echo "  report-script already present in $RS_CONF"
    fi
  fi
fi

if [ "$INSTALL_SCHEDULE" = 1 ] && [ "$(uname -s)" = "Darwin" ]; then
  USER_SLUG="$(whoami | tr -cd 'A-Za-z0-9._-')"
  LABEL="com.${USER_SLUG}.hubbahubba"
  PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"
  PATH_VAL="$BIN_DIR:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

  if [ "$DRY_RUN" = 1 ]; then
    echo "[dry-run] write launchd plist $PLIST (label $LABEL) and bootstrap"
  else
    mkdir -p "$HOME/Library/LaunchAgents"
    cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${DEST_BIN}</string>
    <string>run</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>${PATH_VAL}</string>
  </dict>
  <key>StartCalendarInterval</key>
  <array>
    <dict>
      <key>Hour</key>
      <integer>5</integer>
      <key>Minute</key>
      <integer>30</integer>
    </dict>
    <dict>
      <key>Hour</key>
      <integer>9</integer>
      <key>Minute</key>
      <integer>30</integer>
    </dict>
  </array>
  <key>StandardOutPath</key>
  <string>${DATA_DIR}/logs/launchd.out.log</string>
  <key>StandardErrorPath</key>
  <string>${DATA_DIR}/logs/launchd.err.log</string>
</dict>
</plist>
EOF
    UID_NUM="$(id -u)"
    launchctl bootout "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true
    launchctl bootstrap "gui/${UID_NUM}" "$PLIST"
    echo "  installed launchd agent $LABEL ($PLIST)"
  fi
fi

echo "Done. Run '$DEST_BIN status' to verify your agent engine and autodream paths."
