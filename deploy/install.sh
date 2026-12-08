#!/usr/bin/env bash
# Install or upgrade the packstation service and operator app for the current user; no sudo needed.
set -euo pipefail

SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="$HOME/packstation"
UNIT_DIR="$HOME/.config/systemd/user"
AUTOSTART="$HOME/.config/labwc/autostart"
SYSTEM_AUTOSTART="/etc/xdg/labwc/autostart"
SOCKET='$XDG_RUNTIME_DIR/packstation/ui.sock'
MARKER="# managed by packstation install.sh"
AUTOSTART_LINE="systemctl --user start packstation-ui.service $MARKER"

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

install_unit_files() {
    local extra_arguments="${1:-}"
    mkdir -p "$UNIT_DIR"
    sed "s|@EXTRA_ARGUMENTS@|$extra_arguments|" "$SOURCE/deploy/packstation.service" > "$UNIT_DIR/packstation.service"
    cp "$SOURCE/deploy/packstation-ui.service" "$UNIT_DIR/packstation-ui.service"
}

# The line an older installer appended to start the operator app directly.
legacy_autostart_line() {
    echo "QT_QPA_PLATFORM=wayland $PREFIX/venv/bin/python -m packstation.ui --socket \"$SOCKET\" &"
}

# Keep every other line; drop only what this installer wrote before, then add the managed line.
install_autostart() {
    mkdir -p "$(dirname "$AUTOSTART")"
    if [ ! -f "$AUTOSTART" ] && [ -f "$SYSTEM_AUTOSTART" ]; then cp "$SYSTEM_AUTOSTART" "$AUTOSTART"; fi
    touch "$AUTOSTART"
    if [ -s "$AUTOSTART" ] && [ -n "$(tail -c1 "$AUTOSTART")" ]; then echo >> "$AUTOSTART"; fi
    local legacy kept
    legacy="$(legacy_autostart_line)"
    kept="$(mktemp)"
    grep -v -x -F -e "$legacy" "$AUTOSTART" | grep -v -F -e "$MARKER" > "$kept" || true
    echo "$AUTOSTART_LINE" >> "$kept"
    if ! cmp -s "$kept" "$AUTOSTART"; then cat "$kept" > "$AUTOSTART"; fi
    rm -f "$kept"
}

restart_units() {
    systemctl --user daemon-reload
    systemctl --user enable packstation.service
    systemctl --user restart packstation.service
    local wayland_socket="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/wayland-0"
    if systemctl --user is-active --quiet packstation-ui.service || [ -S "$wayland_socket" ]; then
        systemctl --user restart packstation-ui.service
    else
        echo "No desktop session found: the operator app starts at the next login."
    fi
}

main() {
    local extra_arguments=""
    for argument in "$@"; do
        case "$argument" in
            --simulate | --simulate-scale | --simulate-printer) extra_arguments+=" $argument" ;;
            *) echo "Usage: install.sh [--simulate | --simulate-scale | --simulate-printer]" >&2; exit 2 ;;
        esac
    done
    mkdir -p "$PREFIX"
    install_package
    install_config
    install_unit_files "$extra_arguments"
    install_autostart
    cp "$SOURCE/deploy/sim_weight.py" "$PREFIX/sim_weight.py"
    restart_units
    echo "Installed and restarted packstation.service and packstation-ui.service."
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then main "$@"; fi
