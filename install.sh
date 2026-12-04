#!/usr/bin/env bash
# Claude Kill Switch installer. Per-user, no root required.
#
#   ./install.sh            install or update
#   ./install.sh --no-linger  do not start the service at boot (only after login)
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ID="org.local.ClaudeKillSwitch"
UNIT="claude-killswitch.service"
PREFIX="${XDG_DATA_HOME:-$HOME/.local/share}/claude-killswitch"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
LINGER=1
[ "${1:-}" = "--no-linger" ] && LINGER=0

step() { printf '  %s\n' "$*"; }
fail() { printf 'error: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || fail "run as your normal user, not root"
command -v python3   >/dev/null || fail "python3 not found"
command -v systemctl >/dev/null || fail "systemd is required"
command -v mullvad   >/dev/null || fail "Mullvad CLI (mullvad) not found"
python3 - <<'PY' 2>/dev/null || fail "GTK4/libadwaita for Python missing. Arch: sudo pacman -S python-gobject gtk4 libadwaita"
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw
PY

echo "Installing Claude Kill Switch to $PREFIX"

step "program files"
rm -rf "$PREFIX"
mkdir -p "$PREFIX"
cp -r "$SRC/src/killswitch" "$PREFIX/"
find "$PREFIX" -name __pycache__ -prune -exec rm -rf {} +

step "icons"
for d in "$SRC"/data/icons/*/; do
    n="$(basename "$d")"
    install -Dm644 "$d/$APP_ID.png" "$DATA/icons/hicolor/${n}x${n}/apps/$APP_ID.png"
done

step "application menu entry"
mkdir -p "$DATA/applications"
sed "s|@PREFIX@|$PREFIX|g" "$SRC/data/$APP_ID.desktop.in" > "$DATA/applications/$APP_ID.desktop"

step "command: claude-killswitch"
mkdir -p "$HOME/.local/bin"
printf '#!/bin/sh\nexec /usr/bin/python3 -I "%s/killswitch/ui.py" "$@"\n' "$PREFIX" > "$HOME/.local/bin/claude-killswitch"
chmod 755 "$HOME/.local/bin/claude-killswitch"

step "systemd user service"
mkdir -p "$UNIT_DIR"
sed "s|@PREFIX@|$PREFIX|g" "$SRC/data/$UNIT.in" > "$UNIT_DIR/$UNIT"


systemctl --user daemon-reload
systemctl --user enable "$UNIT" >/dev/null
systemctl --user restart "$UNIT"

if [ "$LINGER" = 1 ]; then
    if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != "yes" ]; then
        step "start at boot (loginctl enable-linger)"
        loginctl enable-linger "$USER" 2>/dev/null \
            || echo "    could not enable linger; the service will start at login instead"
    fi
fi

update-desktop-database "$DATA/applications" >/dev/null 2>&1 || true
gtk-update-icon-cache -q "$DATA/icons/hicolor" >/dev/null 2>&1 || true
command -v kbuildsycoca6 >/dev/null && kbuildsycoca6 >/dev/null 2>&1 || true

sleep 1
if systemctl --user is-active --quiet "$UNIT"; then
    echo "Done. The service is running and starts automatically."
    echo "Open \"Kill Switch\" from the application menu, or run: claude-killswitch"
else
    echo "The service failed to start. See: journalctl --user -u $UNIT -n 50"
    exit 1
fi
