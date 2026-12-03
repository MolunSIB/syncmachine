#!/bin/sh
# Установка SyncMachine в ~/.local (или в PREFIX) без прав root.
set -eu

PREFIX="${PREFIX:-$HOME/.local}"
BIN_DIR="$PREFIX/bin"
APP_DIR="$PREFIX/share/syncmachine"
ICON_DIR="$PREFIX/share/icons/hicolor/256x256/apps"
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

SOURCE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

install -d "$BIN_DIR" "$APP_DIR" "$ICON_DIR" "$DESKTOP_DIR"
install -m 0755 "$SOURCE_DIR/SyncMachine" "$BIN_DIR/SyncMachine"
install -m 0644 "$SOURCE_DIR/syncmachine.png" "$ICON_DIR/syncmachine.png"
install -m 0644 "$SOURCE_DIR/SyncMachine.desktop" "$DESKTOP_DIR/SyncMachine.desktop"

if [ -d "$SOURCE_DIR/licenses" ]; then
    install -d "$APP_DIR/licenses"
    for file in "$SOURCE_DIR/licenses/"*; do
        if [ -f "$file" ]; then
            install -m 0644 "$file" "$APP_DIR/licenses/"
        fi
    done
fi

cat >"$APP_DIR/uninstall.sh" <<'EOF'
#!/bin/sh
set -eu
PREFIX="${PREFIX:-$HOME/.local}"
rm -f "$PREFIX/bin/SyncMachine"
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/applications/SyncMachine.desktop"
rm -f "$PREFIX/share/icons/hicolor/256x256/apps/syncmachine.png"
rm -rf "$PREFIX/share/syncmachine"
EOF
chmod 0755 "$APP_DIR/uninstall.sh"

printf 'SyncMachine установлен: %s\n' "$BIN_DIR/SyncMachine"
printf 'Удалить: %s\n' "$APP_DIR/uninstall.sh"
