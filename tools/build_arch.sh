#!/usr/bin/env bash
# Сборка SyncMachine на Arch Linux.
#
# Системный Python в Arch Linux новее 3.13, а PySide6 закреплён ниже 6.9,
# поэтому скрипт создаёт отдельное окружение на Python 3.11–3.13: системном,
# если он подходит, или загруженном через uv. Затем ставит зависимости из
# pyproject.toml и запускает tools/build_linux.py.
#
# Использование:
#   tools/build_arch.sh [--install-deps] [аргументы build_linux.py]

set -euo pipefail

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
VENV="${SYNCMACHINE_ARCH_VENV:-$ROOT/.venv-arch}"

DEPS=(
    base-devel python uv ca-certificates
    libxkbcommon libxkbcommon-x11 libxcb
    xcb-util-cursor xcb-util-image xcb-util-keysyms
    xcb-util-renderutil xcb-util-wm
    mesa fontconfig freetype2
)

usage() {
    cat <<'EOF'
Сборка SyncMachine на Arch Linux.

Использование: tools/build_arch.sh [--install-deps] [аргументы build_linux.py]

  --install-deps  установить пакеты Arch через pacman и Python 3.13 через uv
  --help          показать эту справку

Остальные аргументы передаются tools/build_linux.py, например --no-clean.
Окружение создаётся в .venv-arch; путь можно переопределить переменной
SYNCMACHINE_ARCH_VENV.
EOF
}

python_is_supported() {
    "$1" -c 'import sys; raise SystemExit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)' \
        >/dev/null 2>&1
}

find_python() {
    local candidate
    for candidate in python3.13 python3.12 python3.11 python3 python; do
        if command -v "$candidate" >/dev/null 2>&1 && python_is_supported "$candidate"; then
            command -v "$candidate"
            return 0
        fi
    done
    return 1
}

pacman_install() {
    local pacman=(pacman)
    if [ "$(id -u)" -ne 0 ]; then
        pacman=(sudo pacman)
    fi
    "${pacman[@]}" -S --needed --noconfirm "$@"
}

install_deps=false
passthrough=()
for argument in "$@"; do
    case "$argument" in
        --install-deps) install_deps=true ;;
        -h | --help)
            usage
            exit 0
            ;;
        *) passthrough+=("$argument") ;;
    esac
done

if [ ! -f /etc/arch-release ]; then
    echo "Этот скрипт рассчитан на Arch Linux: не найден /etc/arch-release." >&2
    echo "На других дистрибутивах используйте tools/build_linux.py." >&2
    exit 1
fi

if [ "$install_deps" = true ]; then
    echo "Устанавливаю пакеты Arch: ${DEPS[*]}"
    if ! pacman_install "${DEPS[@]}"; then
        echo "Не удалось установить пакеты. Обновите систему: sudo pacman -Syu" >&2
        exit 1
    fi
fi

system_python=$(find_python || true)

if [ -x "$VENV/bin/python" ] && ! python_is_supported "$VENV/bin/python"; then
    echo "Окружение $VENV использует неподдерживаемый Python; пересоздаю."
    rm -rf "$VENV"
fi

if [ ! -x "$VENV/bin/python" ]; then
    if [ -n "$system_python" ]; then
        echo "Создаю окружение на системном Python: $system_python"
        "$system_python" -m venv "$VENV"
    elif command -v uv >/dev/null 2>&1; then
        echo "Системный Python не подходит; создаю окружение Python 3.13 через uv."
        uv python install 3.13
        uv venv --python 3.13 "$VENV"
    else
        cat >&2 <<'EOF'
Не найден Python 3.11–3.13 и не установлен uv.
Установите пакеты и повторите:
  sudo pacman -S --needed base-devel python uv
или запустите скрипт с --install-deps.
EOF
        exit 1
    fi
fi

cd "$ROOT"

if command -v uv >/dev/null 2>&1; then
    uv pip install --python "$VENV/bin/python" -e ".[dev,build]"
else
    "$VENV/bin/python" -m pip install --upgrade pip
    "$VENV/bin/python" -m pip install -e ".[dev,build]"
fi

"$VENV/bin/python" tools/build_linux.py "${passthrough[@]}"
