"""Сборка переносимого приложения SyncMachine для Linux.

Скрипт проверяет ресурсы, при необходимости скачивает Syncthing, собирает
PyInstaller one-file и упаковывает его вместе с ``.desktop`` и скриптом
установки в ``dist/SyncMachine-<версия>-linux-<архитектура>.tar.gz``.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.version import APP_VERSION  # noqa: E402

DIST = PROJECT_ROOT / "dist"
BUILD = PROJECT_ROOT / "build"
SPEC = PROJECT_ROOT / "SyncMachine.spec"
PACKAGING = PROJECT_ROOT / "packaging"
SYNCTHING = PROJECT_ROOT / "vendor" / "syncthing" / "syncthing"
ICON = PROJECT_ROOT / "assets" / "icon.png"


def sha256_file(path: Path) -> str:
    """SHA-256 файла в hex."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def release_arch() -> str:
    """Архитектура в имени релизного архива."""
    machine = platform.machine().lower()
    if machine in {"x86_64", "amd64"}:
        return "x64"
    if machine in {"aarch64", "arm64"}:
        return "arm64"
    raise SystemExit(f"Неподдерживаемая архитектура Linux: {machine}")


def check_assets() -> None:
    """Проверяет обязательные ресурсы до запуска PyInstaller."""
    required = [
        ICON,
        PROJECT_ROOT / "locales" / "ru.json",
        PROJECT_ROOT / "locales" / "en.json",
        PROJECT_ROOT / "licenses" / "MPL-2.0.txt",
        PROJECT_ROOT / "licenses" / "THIRD_PARTY.md",
        PACKAGING / "SyncMachine.desktop",
        PACKAGING / "install.sh",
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


def copy_licenses(staging: Path) -> None:
    """Копирует тексты лицензий рядом с приложением."""
    target = staging / "licenses"
    target.mkdir()
    for source in sorted((PROJECT_ROOT / "licenses").glob("*")):
        if source.is_file():
            shutil.copy2(source, target / source.name)


def make_archive(staging: Path, release_name: str) -> Path:
    """Упаковывает подготовленный каталог в tar.gz."""
    archive = DIST / f"{release_name}.tar.gz"
    archive.unlink(missing_ok=True)
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(staging, arcname=release_name)
    return archive


def build(*, clean: bool = True) -> Path:
    """Собирает приложение и возвращает путь к релизному tar.gz."""
    if sys.platform != "linux":
        raise SystemExit("Сборка Linux доступна только на Linux.")
    check_assets()
    ensure_syncthing()

    DIST.mkdir(parents=True, exist_ok=True)
    BUILD.mkdir(parents=True, exist_ok=True)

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
    environment["PYTHONUTF8"] = "1"
    subprocess.run(command, cwd=PROJECT_ROOT, check=True, env=environment)

    built = DIST / "SyncMachine"
    if not built.is_file():
        raise SystemExit("PyInstaller не создал dist/SyncMachine")

    release_name = f"SyncMachine-{APP_VERSION}-linux-{release_arch()}"
    with tempfile.TemporaryDirectory(prefix="syncmachine-release-", dir=BUILD) as temporary:
        staging = Path(temporary) / release_name
        staging.mkdir()
        shutil.copy2(built, staging / "SyncMachine")
        shutil.copy2(ICON, staging / "syncmachine.png")
        shutil.copy2(PACKAGING / "SyncMachine.desktop", staging / "SyncMachine.desktop")
        shutil.copy2(PACKAGING / "install.sh", staging / "install.sh")
        (staging / "install.sh").chmod(0o755)
        readme = PROJECT_ROOT / "README.md"
        if readme.is_file():
            shutil.copy2(readme, staging / "README.md")
        copy_licenses(staging)
        return make_archive(staging, release_name)


def main(argv: list[str] | None = None) -> int:
    """Собирает tar.gz и печатает размер и SHA-256."""
    parser = argparse.ArgumentParser(description="Собрать SyncMachine для Linux.")
    parser.add_argument("--no-clean", action="store_true", help="не очищать кэш сборки")
    args = parser.parse_args(argv)

    target = build(clean=not args.no_clean)
    print(f"Готово: {target}")
    print(f"Размер: {target.stat().st_size} байт")
    print(f"SHA-256: {sha256_file(target)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
