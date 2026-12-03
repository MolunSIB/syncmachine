"""Загрузка закреплённой версии Syncthing для текущей платформы.

Скрипт скачивает архив, проверяет SHA-256 из подписанного списка контрольных
сумм и распаковывает бинарник в ``vendor/syncthing``.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.syncthing_install import (  # noqa: E402
    CHECKSUM_ASSET_NAME,
    download_file,
    install_from_archive,
    managed_syncthing_path,
    parse_sha256sums,
    release_archive_name,
    sha256_file,
)

PINNED_VERSION = "2.1.7"
DESTINATION = PROJECT_ROOT / "vendor" / "syncthing"


def fetch(version: str, destination: Path) -> Path:
    """Скачивает архив, проверяет SHA-256 и устанавливает бинарник."""
    base = f"https://github.com/syncthing/syncthing/releases/download/v{version}"
    archive_name = release_archive_name(version)
    session = requests.Session()
    try:
        checksums = session.get(f"{base}/{CHECKSUM_ASSET_NAME}", timeout=60)
        checksums.raise_for_status()
    except requests.RequestException as exc:
        raise SystemExit(f"Не удалось получить контрольные суммы: {exc}") from exc

    expected = parse_sha256sums(checksums.text, archive_name)
    if expected is None:
        raise SystemExit(f"В контрольных суммах нет записи для {archive_name}")

    with tempfile.TemporaryDirectory(prefix="syncmachine-vendor-") as temporary:
        archive = Path(temporary) / archive_name
        download_file(f"{base}/{archive_name}", archive, session=session)
        actual = sha256_file(archive)
        if actual != expected:
            raise SystemExit(f"Контрольная сумма не совпала: {actual} != {expected}")
        target = install_from_archive(archive, destination, expected_sha256=expected)

    target.with_name("VERSION.txt").write_text(
        f"{version}\nsha256 {expected}\n",
        encoding="utf-8",
    )
    return target


def main(argv: list[str] | None = None) -> int:
    """Скачивает Syncthing, если он ещё не скачан; сменить версию — --force."""
    parser = argparse.ArgumentParser(description="Скачать Syncthing для сборки.")
    parser.add_argument("--version", default=PINNED_VERSION)
    parser.add_argument("--destination", type=Path, default=DESTINATION)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    target = managed_syncthing_path(args.destination)
    if target.is_file() and not args.force:
        print(f"Syncthing уже скачан: {target}")
        return 0

    result = fetch(args.version, args.destination)
    print(f"Syncthing {args.version}: {result} ({result.stat().st_size} байт)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
