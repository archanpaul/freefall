#!/usr/bin/env bash
# Install or remove the one file GNOME needs to know this client by name: the
# stop shortcut on Wayland is only given to an app with a .desktop entry.
# Run by you (make install-desktop), never by the client.
set -euo pipefail

LINUX=$(cd "$(dirname "$0")/.." && pwd)
FILE="${XDG_DATA_HOME:-$HOME/.local/share}/applications/ai.freefall.linux.desktop"

case "${1:-}" in
  install)
    mkdir -p "$(dirname "$FILE")"
    # Hidden from the app grid: the client needs arguments, so it is started
    # from a terminal. Exec must exist for the entry to count.
    cat >"$FILE" <<CONF
[Desktop Entry]
Type=Application
Name=Freefall
Comment=Freefall Linux client (Python)
Exec="$LINUX/.venv/bin/freefall-linux"
Terminal=true
NoDisplay=true
CONF
    echo "installed $FILE"
    ;;
  uninstall)
    rm -f -- "$FILE"
    echo "removed $FILE"
    ;;
  *)
    echo "usage: $0 install|uninstall" >&2
    exit 2
    ;;
esac
