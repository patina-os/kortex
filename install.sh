#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Install kortex for this user: the program, KRunner's metadata, the D-Bus activation
# files, the icon and the hidden application entries of its window and its panel, under ~/.local/share. No
# root. Run it again to update.
set -euo pipefail

here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
data="${XDG_DATA_HOME:-$HOME/.local/share}"
service=io.github.patina_os.kortex
python=/usr/bin/python3   # the one D-Bus starts kortex with, and the one that needs the bindings

if ! "$python" -c 'import dbus, gi' 2> /dev/null; then
  echo "kortex: python3-dbus and python3-gi are missing; on Debian: sudo apt install python3-dbus python3-gi" >&2
  exit 1
fi
if ! command -v opencode > /dev/null && [[ ! -x "$HOME/.local/bin/opencode" && ! -x "$HOME/.opencode/bin/opencode" ]] &&
  ! command -v hermes > /dev/null && [[ ! -x "$HOME/.local/bin/hermes" ]]; then
  echo "kortex: neither opencode (https://opencode.ai) nor Hermes Agent is installed yet; kortex needs one to answer" >&2
fi

if ! "$python" -c 'import PyQt6.QtWidgets' 2> /dev/null; then
  echo "kortex: without python3-pyqt6 the conversation stays in KRunner; for its window: sudo apt install python3-pyqt6" >&2
fi

install -D -m 0755 "$here/kortex.py" "$data/kortex/kortex.py"
install -D -m 0755 "$here/kortex-window.py" "$data/kortex/kortex-window.py"
install -D -m 0644 "$here/kortex.desktop" "$data/krunner/dbusplugins/kortex.desktop"
install -D -m 0644 "$here/kortex.svg" "$data/icons/hicolor/scalable/apps/kortex.svg"
# Named by the app id the panel's kitty window takes, so the taskbar shows it as kortex.
install -D -m 0644 "$here/kortex-panel.desktop" "$data/applications/$service.desktop"
install -D -m 0644 "$here/kortex-window.desktop" "$data/applications/$service.window.desktop"
# Its mode set, not left to the umask: whoever can write it runs a program as this user.
printf '[D-BUS Service]\nName=%s\nExec=%s "%s"\n' "$service" "$python" "$data/kortex/kortex.py" |
  install -D -m 0644 /dev/stdin "$data/dbus-1/services/$service.service"
printf '[D-BUS Service]\nName=%s\nExec=%s "%s"\n' "$service.window" "$python" "$data/kortex/kortex-window.py" |
  install -D -m 0644 /dev/stdin "$data/dbus-1/services/$service.window.service"
# The name before 0.1.2, from the project's first account.
rm -f "$data/dbus-1/services/io.github.patina21.kortex.service"

# A running kortex keeps the old program until it stops; KRunner reads its plugins at start.
dbus-send --session --dest=org.freedesktop.DBus --type=method_call /org/freedesktop/DBus \
  org.freedesktop.DBus.ReloadConfig 2> /dev/null || true
pkill -f "$data/kortex/kortex(-window)?.py" 2> /dev/null || true
if command -v kquitapp6 > /dev/null; then
  kquitapp6 krunner 2> /dev/null || true
fi
echo "kortex: installed; open KRunner (Meta+Space or Alt+Space), type your request and pick Ask kortex"
