"""Упаковка плагина в zip с SHA-256 манифестом и подписью Ed25519.

Одна команда создаёт ключ (если его ещё нет), считает хэши файлов и пишет
готовый к установке архив. Приватный ключ остаётся на машине автора и
никогда не попадает в пакет.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from core.errors import IdentityError, SyncMachineError  # noqa: E402
from core.plugin_base import PLUGIN_ID_PATTERN  # noqa: E402
from core.plugin_package import (  # noqa: E402
    MANIFEST_FILE,
    PACKAGE_SCHEMA,
    PLUGIN_API_VERSION,
    sign_manifest,
)
from core.security import (  # noqa: E402
    generate_keypair,
    private_key_from_b64,
    private_key_to_b64,
    public_key_fingerprint,
    public_key_to_b64,
)

EXCLUDED_DIRS = {"__pycache__", ".git", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".zip"}
EXCLUDED_FILES = {MANIFEST_FILE, ".DS_Store"}
DEFAULT_KEY_PATH = Path.home() / ".syncmachine" / "plugin_signing.key"


class PackError(SyncMachineError):
    """Плагин не удалось упаковать."""


@dataclass(frozen=True)
class PackResult:
    """Итог упаковки для тестов и CLI."""

    path: Path
    plugin_id: str
    version: str
    signed: bool
    fingerprint: str | None
    files: int
    key_created: bool


def pack_plugin(
    source: Path,
    output: Path,
    *,
    key_path: Path | None = None,
    plugin_id: str | None = None,
    title: str | None = None,
    version: str = "1.0.0",
    author: str = "",
    description: str = "",
    entry: str = "plugin.py",
    unsigned: bool = False,
) -> PackResult:
    """Собирает zip-пакет плагина."""
    root = Path(source).expanduser().resolve()
    if not root.is_dir():
        raise PackError(f"Каталог плагина не найден: {root}")

    resolved_id = plugin_id or root.name
    if not PLUGIN_ID_PATTERN.fullmatch(resolved_id):
        raise PackError(f"Некорректный идентификатор плагина: {resolved_id}")

    entry_path = _safe_relative(entry)
    files = _collect_files(root)
    if entry_path not in files:
        raise PackError(f"Точка входа не найдена в каталоге: {entry_path}")

    manifest: dict[str, object] = {
        "schema": PACKAGE_SCHEMA,
        "plugin_id": resolved_id,
        "title": title or resolved_id,
        "version": version,
        "api_version": PLUGIN_API_VERSION,
        "entry": entry_path,
        "author": author,
        "description": description,
        "files": {relative: _sha256_file(path) for relative, path in sorted(files.items())},
    }

    fingerprint: str | None = None
    key_created = False
    if not unsigned:
        private_key, public_key, fingerprint, key_created = _load_or_create_key(
            Path(key_path) if key_path is not None else DEFAULT_KEY_PATH
        )
        manifest = sign_manifest(manifest, private_key, public_key)

    target = Path(output).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                MANIFEST_FILE,
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            )
            for relative, path in sorted(files.items()):
                archive.write(path, relative)
    except OSError as exc:
        raise PackError(f"Не удалось записать архив {target}: {exc}") from exc

    return PackResult(
        path=target,
        plugin_id=resolved_id,
        version=version,
        signed=not unsigned,
        fingerprint=fingerprint,
        files=len(files),
        key_created=key_created,
    )


def main(argv: list[str] | None = None) -> int:
    """Разбирает аргументы командной строки и запускает упаковку."""
    parser = argparse.ArgumentParser(description="Упаковать плагин SyncMachine в zip.")
    parser.add_argument("source", type=Path, help="каталог плагина")
    parser.add_argument("-o", "--output", type=Path, help="путь к zip-архиву")
    parser.add_argument("--key", type=Path, help="путь к приватному ключу Ed25519")
    parser.add_argument("--plugin-id", help="идентификатор плагина")
    parser.add_argument("--title", help="название плагина")
    parser.add_argument("--version", default="1.0.0", help="версия плагина")
    parser.add_argument("--author", default="", help="автор плагина")
    parser.add_argument("--description", default="", help="описание плагина")
    parser.add_argument("--entry", default="plugin.py", help="точка входа")
    parser.add_argument(
        "--unsigned",
        action="store_true",
        help="не подписывать пакет (только для локальной разработки)",
    )
    args = parser.parse_args(argv)

    plugin_id = args.plugin_id or args.source.resolve().name
    output = args.output or Path("dist") / f"{plugin_id}-{args.version}.zip"
    try:
        result = pack_plugin(
            args.source,
            output,
            key_path=args.key,
            plugin_id=args.plugin_id,
            title=args.title,
            version=args.version,
            author=args.author,
            description=args.description,
            entry=args.entry,
            unsigned=args.unsigned,
        )
    except (SyncMachineError, OSError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1

    print(f"Пакет: {result.path}")
    print(f"Плагин: {result.plugin_id} {result.version}, файлов: {result.files}")
    if result.signed:
        print(f"Отпечаток издателя: {result.fingerprint}")
        if result.key_created:
            print("Создан новый ключ подписи.")
    else:
        print("Пакет не подписан.")
    return 0


def _collect_files(root: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise PackError(f"Символические ссылки не упаковываются: {path}")
        if path.is_dir():
            continue
        relative = path.relative_to(root)
        if any(part in EXCLUDED_DIRS for part in relative.parts[:-1]):
            continue
        if path.suffix.lower() in EXCLUDED_SUFFIXES or path.name in EXCLUDED_FILES:
            continue
        files[relative.as_posix()] = path
    if not files:
        raise PackError(f"В каталоге нет файлов для упаковки: {root}")
    return files


def _load_or_create_key(path: Path) -> tuple[Ed25519PrivateKey, str, str, bool]:
    if path.exists():
        try:
            private_key = private_key_from_b64(path.read_text(encoding="utf-8").strip())
        except (OSError, IdentityError) as exc:
            raise PackError(f"Не удалось прочитать ключ {path}: {exc}") from exc
        public_key = public_key_to_b64(private_key.public_key())
        return private_key, public_key, public_key_fingerprint(private_key.public_key()), False

    private_key, public_key_object = generate_keypair()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(private_key_to_b64(private_key), encoding="utf-8")
        if os.name == "posix":
            path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except OSError as exc:
        raise PackError(f"Не удалось сохранить ключ {path}: {exc}") from exc
    public_key = public_key_to_b64(public_key_object)
    return private_key, public_key, public_key_fingerprint(public_key_object), True


def _safe_relative(value: str) -> str:
    normalized = value.replace("\\", "/")
    if not normalized or normalized.startswith("/") or ".." in normalized.split("/"):
        raise PackError(f"Некорректный относительный путь: {value}")
    return normalized


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
