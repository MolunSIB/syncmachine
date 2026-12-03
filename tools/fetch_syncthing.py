"""Загрузка закреплённой версии Syncthing для встроенной поставки."""

from __future__ import annotations

import argparse
import hashlib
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
    install_from_zip,
    managed_syncthing_path,
    parse_sha256sums,
)

PINNED_VERSION = "2.1.7"
DESTINATION = PROJECT_ROOT / "vendor" / "syncthing"


def fetch(version: str, destination: Path) -> Path:
    """Скачивает архив, проверяет SHA-256 и распаковывает бинарник."""
    base = f"https://github.com/syncthing/syncthing/releases/download/v{version}"
    archive_name = f"syncthing-windows-amd64-v{version}.zip"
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
        actual = hashlib.sha256(archive.read_bytes()).hexdigest()
        if actual != expected:
            raise SystemExit(f"Контрольная сумма не совпала: {actual} != {expected}")
        target = install_from_zip(archive, destination, expected_sha256=expected)

    target.with_name("VERSION.txt").write_text(f"{version}\nsha256 {expected}\n", encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    """Скачивает Syncthing, если его ещё нет, или по флагу --force."""
    parser = argparse.ArgumentParser(description="Скачать Syncthing для сборки.")
    parser.add_argument("--version", default=PINNED_VERSION)
    parser.add_argument("--destination", type=Path, default=DESTINATION)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    target = managed_syncthing_path(args.destination)
    if target.is_file() and not args.force:
        print(f"Syncthing уже на месте: {target}")
        return 0

    result = fetch(args.version, args.destination)
    print(f"Syncthing {args.version}: {result} ({result.stat().st_size} байт)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
