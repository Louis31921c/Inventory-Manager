#!/bin/sh
# Install and start Logistics Manager straight from GitHub:
#
#   curl -fsSL https://raw.githubusercontent.com/Louis31921c/Inventory-Manager/main/install.sh | sh
#
# Everything goes into ~/.local/share/stock-manager-app. Your data is kept apart, in
# ~/.local/share/stock-manager, so running this again updates the program and keeps your data.
set -eu

SOURCE="${STOCK_SOURCE:-https://github.com/Louis31921c/Inventory-Manager/archive/refs/heads/main.tar.gz}"
APP="$HOME/.local/share/stock-manager-app"

fail() { echo "stock-manager: $1" >&2; exit 1; }

command -v python3 >/dev/null 2>&1 || fail "Python 3.11 or newer is needed, and python3 was not found."
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
    || fail "Python 3.11 or newer is needed. This machine has $(python3 -V)."
command -v curl >/dev/null 2>&1 || fail "curl is needed."

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
echo "Downloading..."
curl -fsSL "$SOURCE" -o "$tmp/source.tar.gz" || fail "the download failed."
tar xzf "$tmp/source.tar.gz" -C "$tmp" || fail "the download could not be unpacked."

echo "Installing (a minute or two the first time)..."
# The system's packages stay visible so the app can use GTK for a window of its own.
python3 -m venv --system-site-packages "$APP/venv" \
    || fail "could not make a Python environment. On Debian or Ubuntu: sudo apt install python3-venv"
"$APP/venv/bin/python" -m pip install -q --no-warn-conflicts --upgrade --ignore-installed "$tmp"/Inventory-Manager-*/stock-manager \
    || fail "the installation failed; the lines above say why."

mkdir -p "$HOME/.local/bin"
ln -sf "$APP/venv/bin/stock-manager" "$HOME/.local/bin/stock-manager"
echo "Installed. Next time, start it with: $HOME/.local/bin/stock-manager"

if ! "$APP/venv/bin/python" -c 'import gi; gi.require_version("Gtk", "3.0")' >/dev/null 2>&1; then
    echo "No GTK on this machine, so it opens in your web browser instead of its own window."
fi
rm -rf "$tmp"
exec "$APP/venv/bin/stock-manager"
