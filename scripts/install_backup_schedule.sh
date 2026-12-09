#!/bin/bash
# Run the local backup (backup.py) every night as a macOS launchd user agent.
#
#   scripts/install_backup_schedule.sh              install: daily at 03:15 (a missed run happens on the next wake)
#   scripts/install_backup_schedule.sh --run-now    trigger one backup immediately
#   scripts/install_backup_schedule.sh --status     is it installed, and what did the last backup do?
#   scripts/install_backup_schedule.sh --uninstall  remove the schedule (backups already made are kept)
#
# Backups go to ~/Backups/corre-cortes (set CORRE_BACKUP_DIR before installing to change it).
# Credentials are not read or copied. Output goes to ~/Library/Logs/corre-cortes-backup.log.
set -euo pipefail

LABEL="com.move2zero.backup"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/corre-cortes-backup.log"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
DOMAIN="gui/$(id -u)"
PYTHON="$(command -v python || command -v python3)"

case "${1:-install}" in
  --uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Backup schedule removed. Existing backups were not touched."
    exit 0
    ;;
  --run-now)
    launchctl kickstart -k "$DOMAIN/$LABEL"
    echo "Started. Follow along with: tail -f $LOG"
    exit 0
    ;;
  --status)
    if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then echo "agent: loaded"; else echo "agent: not installed"; fi
    "$PYTHON" "$REPO/backup.py" --status || true
    exit 0
    ;;
  install) ;;
  *) echo "Unknown option: $1" >&2; exit 1 ;;
esac

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
DEST_ENV=""
if [ -n "${CORRE_BACKUP_DIR:-}" ]; then
  DEST_ENV="  <key>EnvironmentVariables</key><dict><key>CORRE_BACKUP_DIR</key><string>$CORRE_BACKUP_DIR</string></dict>"
fi

cat > "$PLIST" <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON</string>
    <string>$REPO/backup.py</string>
    <string>--notify</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$REPO</string>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key>
    <integer>3</integer>
    <key>Minute</key>
    <integer>15</integer>
  </dict>
$DEST_ENV
  <key>StandardOutPath</key>
  <string>$LOG</string>
  <key>StandardErrorPath</key>
  <string>$LOG</string>
</dict>
</plist>
PLIST_EOF

plutil -lint "$PLIST" >/dev/null
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PLIST"
echo "Nightly backup installed: every day at 03:15 (or at the next wake if the Mac was asleep)."
echo "  python: $PYTHON"
echo "  repo:   $REPO"
echo "  log:    $LOG"
echo "Run one now with: scripts/install_backup_schedule.sh --run-now"
