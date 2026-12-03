"""Сборка одного exe для Windows.

Скрипт проверяет ресурсы, при необходимости скачивает Syncthing, создаёт
файл версии для PyInstaller и собирает ``dist/SyncMachine-<version>-win-x64.exe``.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.version import APP_VERSION, VERSION_TUPLE  # noqa: E402

DIST = PROJECT_ROOT / "dist"
BUILD = PROJECT_ROOT / "build"
SPEC = PROJECT_ROOT / "SyncMachine.spec"
SYNCTHING = PROJECT_ROOT / "vendor" / "syncthing" / "syncthing.exe"

VERSION_TEMPLATE = """# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={tuple_},
    prodvers={tuple_},
    mask=0x3F,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        "040904B0",
        [
          StringStruct("CompanyName", "SyncMachine"),
          StringStruct("FileDescription", "SyncMachine - folder synchronization"),
          StringStruct("FileVersion", "{version}"),
          StringStruct("InternalName", "SyncMachine"),
          StringStruct("LegalCopyright", "See licenses directory"),
          StringStruct("OriginalFilename", "SyncMachine.exe"),
          StringStruct("ProductName", "SyncMachine"),
          StringStruct("ProductVersion", "{version}")
        ]
      )
    ]),
    VarFileInfo([VarStruct("Translation", [1033, 1200])])
  ]
)
"""


def sha256_file(path: Path) -> str:
    """SHA-256 файла в hex."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def check_assets() -> None:
    """Проверяет обязательные ресурсы до запуска PyInstaller."""
    required = [
        PROJECT_ROOT / "assets" / "icon.ico",
        PROJECT_ROOT / "assets" / "icon.png",
        PROJECT_ROOT / "locales" / "ru.json",
        PROJECT_ROOT / "locales" / "en.json",
        PROJECT_ROOT / "licenses" / "MPL-2.0.txt",
        PROJECT_ROOT / "licenses" / "THIRD_PARTY.md",
        SPEC,
    ]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise SystemExit("Не хватает файлов сборки:\n" + "\n".join(missing))


def ensure_syncthing() -> None:
    """Скачивает закреплённую версию Syncthing, если её нет."""
    if SYNCTHING.is_file():
        return
    subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "tools" / "fetch_syncthing.py")],
        cwd=PROJECT_ROOT,
        check=True,
    )


def write_version_file(path: Path) -> None:
    """Создаёт ресурс версии Windows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = VERSION_TEMPLATE.format(
        tuple_=VERSION_TUPLE,
        version=APP_VERSION,
    )
    path.write_text(text, encoding="utf-8")


def build(*, clean: bool = True) -> Path:
    """Собирает exe и возвращает путь к релизному имени."""
    if sys.platform != "win32":
        raise SystemExit("Сборка Windows exe доступна только на Windows.")
    check_assets()
    ensure_syncthing()

    DIST.mkdir(parents=True, exist_ok=True)
    BUILD.mkdir(parents=True, exist_ok=True)
    version_file = BUILD / "version_info.txt"
    write_version_file(version_file)

    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--distpath",
        str(DIST),
        "--workpath",
        str(BUILD),
    ]
    if clean:
        command.append("--clean")
    command.append(str(SPEC))

    environment = os.environ.copy()
    environment["SYNCMACHINE_VERSION_FILE"] = str(version_file)
    environment["PYTHONUTF8"] = "1"
    subprocess.run(command, cwd=PROJECT_ROOT, check=True, env=environment)

    built = DIST / "SyncMachine.exe"
    if not built.is_file():
        raise SystemExit("PyInstaller не создал dist/SyncMachine.exe")

    release = DIST / f"SyncMachine-{APP_VERSION}-win-x64.exe"
    if release.exists():
        release.unlink()
    built.replace(release)
    return release


def main(argv: list[str] | None = None) -> int:
    """Собирает exe и печатает размер и SHA-256."""
    parser = argparse.ArgumentParser(description="Собрать SyncMachine.exe.")
    parser.add_argument("--no-clean", action="store_true", help="не очищать кэш сборки")
    args = parser.parse_args(argv)

    target = build(clean=not args.no_clean)
    print(f"Готово: {target}")
    print(f"Размер: {target.stat().st_size} байт")
    print(f"SHA-256: {sha256_file(target)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
