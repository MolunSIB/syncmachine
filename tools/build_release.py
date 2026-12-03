"""Формирование релизных файлов SyncMachine.

Собирает приложение для текущей платформы, подписанный zip плагина Minecraft
и файл контрольных сумм ``SHA256SUMS.txt`` в каталоге ``dist``.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.version import APP_VERSION  # noqa: E402
from tools.build_linux import build as build_linux  # noqa: E402
from tools.build_linux import release_arch  # noqa: E402
from tools.build_windows import build as build_windows  # noqa: E402
from tools.build_windows import sha256_file  # noqa: E402
from tools.pack_plugin import PackResult, pack_plugin  # noqa: E402

DIST = PROJECT_ROOT / "dist"
PLUGIN_SOURCE = PROJECT_ROOT / "plugins" / "minecraft"
PLUGIN_VERSION = "1.0.0"
DEFAULT_KEY = Path.home() / ".syncmachine" / "plugin_signing.key"


def pack_minecraft(*, key: Path | None) -> PackResult:
    """Создаёт подписанный плагин Minecraft."""
    if not PLUGIN_SOURCE.is_dir():
        raise SystemExit(f"Не найден исходный каталог плагина: {PLUGIN_SOURCE}")
    output = DIST / f"SyncMachine-Minecraft-plugin-{PLUGIN_VERSION}.zip"
    result = pack_plugin(
        PLUGIN_SOURCE,
        output,
        key_path=key,
        plugin_id="minecraft",
        title="Minecraft",
        version=PLUGIN_VERSION,
        author="SyncMachine",
        description="Управление сервером Minecraft и синхронизация его файлов.",
    )
    if not result.signed:
        raise SystemExit("Релизный плагин обязан быть подписан.")
    return result


def copy_licenses() -> list[Path]:
    """Копирует тексты лицензий в каталог релиза."""
    copied: list[Path] = []
    for source in sorted((PROJECT_ROOT / "licenses").glob("*")):
        if not source.is_file():
            continue
        target = DIST / source.name
        shutil.copy2(source, target)
        copied.append(target)
    return copied


def write_checksums(paths: list[Path]) -> Path:
    """Пишет SHA256SUMS.txt для перечисленных файлов."""
    target = DIST / "SHA256SUMS.txt"
    lines = [f"{sha256_file(path)}  {path.name}" for path in sorted(paths)]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def expected_artifact() -> Path:
    """Путь к уже собранному приложению текущей платформы."""
    if sys.platform == "win32":
        return DIST / f"SyncMachine-{APP_VERSION}-win-x64.exe"
    return DIST / f"SyncMachine-{APP_VERSION}-linux-{release_arch()}.tar.gz"


def main(argv: list[str] | None = None) -> int:
    """Собирает все релизные артефакты."""
    parser = argparse.ArgumentParser(description="Собрать файлы релиза.")
    parser.add_argument("--key", type=Path, help="ключ подписи плагина")
    parser.add_argument("--skip-build", action="store_true", help="не пересобирать приложение")
    args = parser.parse_args(argv)

    DIST.mkdir(parents=True, exist_ok=True)
    if args.skip_build:
        executable = expected_artifact()
        if not executable.is_file():
            raise SystemExit(f"Нет собранного приложения: {executable}")
    elif sys.platform == "win32":
        executable = build_windows()
    else:
        executable = build_linux()

    plugin = pack_minecraft(key=args.key)
    licenses = copy_licenses()
    checksums = write_checksums([executable, plugin.path, *licenses])

    print(f"Приложение: {executable} ({executable.stat().st_size} байт)")
    print(f"Плагин: {plugin.path}")
    print(f"Отпечаток ключа: {plugin.fingerprint}")
    if plugin.key_created:
        print("Создан новый ключ подписи плагинов.")
    print(f"Контрольные суммы: {checksums}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
