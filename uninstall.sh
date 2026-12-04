#!/usr/bin/env bash
# Claude Kill Switch uninstaller.
#
#   ./uninstall.sh          remove the program, keep settings and event log
#   ./uninstall.sh --purge  remove settings and event log too
set -u

APP_ID="org.local.ClaudeKillSwitch"
UNIT="claude-killswitch.service"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

systemctl --user disable --now "$UNIT" >/dev/null 2>&1
rm -f "$UNIT_DIR/$UNIT"
systemctl --user daemon-reload
rm -rf "$DATA/claude-killswitch"
rm -f "$HOME/.local/bin/claude-killswitch" "$DATA/applications/$APP_ID.desktop"
rm -f "$DATA"/icons/hicolor/*/apps/"$APP_ID".png

if [ "${1:-}" = "--purge" ]; then
    rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/claude-killswitch" \
           "${XDG_STATE_HOME:-$HOME/.local/state}/claude-killswitch"
fi

command -v kbuildsycoca6 >/dev/null && kbuildsycoca6 >/dev/null 2>&1
echo "Claude Kill Switch removed."
echo "Boot-time start (linger) was left as is. To turn it off: loginctl disable-linger \$USER"
