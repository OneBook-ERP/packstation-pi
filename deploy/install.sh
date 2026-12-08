#!/usr/bin/env bash
# Install the packstation service and operator app for the current user; no sudo needed.
set -euo pipefail

SOURCE="$(cd "$(dirname "$0")/.." && pwd)"
PREFIX="$HOME/packstation"
UNIT_DIR="$HOME/.config/systemd/user"
AUTOSTART="$HOME/.config/labwc/autostart"
SYSTEM_AUTOSTART="/etc/xdg/labwc/autostart"
SOCKET='$XDG_RUNTIME_DIR/packstation/ui.sock'
EXTRA_ARGUMENTS=""
[ "${1:-}" = "--simulate" ] && EXTRA_ARGUMENTS=" --simulate"

install_package() {
    [ -x "$PREFIX/venv/bin/python" ] || python3 -m venv "$PREFIX/venv"
    "$PREFIX/venv/bin/pip" install --quiet --upgrade "$SOURCE"
}

install_config() {
    if [ ! -f "$PREFIX/config.json" ]; then
        sed "s|/home/pi/packstation|$PREFIX|" "$SOURCE/deploy/config.example.json" > "$PREFIX/config.json"
    fi
    chmod 600 "$PREFIX/config.json"
}

install_unit() {
    mkdir -p "$UNIT_DIR"
    sed "s|@EXTRA_ARGUMENTS@|$EXTRA_ARGUMENTS|" "$SOURCE/deploy/packstation.service" > "$UNIT_DIR/packstation.service"
    systemctl --user daemon-reload
    systemctl --user enable packstation.service
}

install_autostart() {
    local line="QT_QPA_PLATFORM=wayland $PREFIX/venv/bin/python -m packstation.ui --socket \"$SOCKET\" &"
    mkdir -p "$(dirname "$AUTOSTART")"
    if [ ! -f "$AUTOSTART" ] && [ -f "$SYSTEM_AUTOSTART" ]; then cp "$SYSTEM_AUTOSTART" "$AUTOSTART"; fi
    touch "$AUTOSTART"
    if [ -s "$AUTOSTART" ] && [ -n "$(tail -c1 "$AUTOSTART")" ]; then echo >> "$AUTOSTART"; fi
    grep -q "packstation.ui" "$AUTOSTART" || echo "$line" >> "$AUTOSTART"
}

mkdir -p "$PREFIX"
install_package
install_config
install_unit
install_autostart
cp "$SOURCE/deploy/sim_weight.py" "$PREFIX/sim_weight.py"
echo "Installed. Start with: systemctl --user start packstation.service"
