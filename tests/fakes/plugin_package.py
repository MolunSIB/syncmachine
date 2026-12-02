"""Фабрика zip-пакетов плагинов для тестов.

Помогает собрать корректный или намеренно повреждённый архив, не повторяя
расчёт SHA-256 и подпись в каждом тесте.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from dataclasses import dataclass
from pathlib import Path

from core.plugin_package import MANIFEST_FILE, PACKAGE_SCHEMA, PLUGIN_API_VERSION, sign_manifest
from core.security import generate_keypair, public_key_fingerprint, public_key_to_b64

DEFAULT_SOURCE = b"from core.plugin_base import FolderPlugin\n\nPLUGIN = None\n"


@dataclass(frozen=True)
class PackageSpec:
    """Собранный архив и данные его подписи."""

    path: Path
    public_key: str | None = None
    fingerprint: str | None = None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_plugin_zip(
    tmp_path: Path,
    *,
    name: str = "demo.zip",
    prefix: str = "",
    plugin_id: str = "demo",
    title: str = "Демо",
    version: str = "1.0.0",
    files: dict[str, bytes] | None = None,
    manifest: dict[str, object] | None = None,
    sign: bool = False,
    tamper: dict[str, bytes] | None = None,
    extra: dict[str, bytes] | None = None,
    raw: dict[str, bytes] | None = None,
    omit_manifest: bool = False,
    signature_override: str | None = None,
) -> PackageSpec:
    """Собирает zip-архив с манифестом и необязательной подписью.

    ``tamper`` подменяет содержимое файла после расчёта хэшей, ``extra``
    добавляет файлы под префиксом, ``raw`` — с точными именами внутри zip.
    """
    contents = dict(files) if files is not None else {"plugin.py": DEFAULT_SOURCE}
    payload: dict[str, object] = {
        "schema": PACKAGE_SCHEMA,
        "plugin_id": plugin_id,
        "title": title,
        "version": version,
        "api_version": PLUGIN_API_VERSION,
        "entry": "plugin.py",
        "author": "Tester",
        "description": "Тестовый пакет",
        "files": {relative: _sha256(data) for relative, data in contents.items()},
    }
    if manifest is not None:
        payload.update(manifest)

    public_key: str | None = None
    fingerprint: str | None = None
    if sign:
        private_key, public_key_object = generate_keypair()
        public_key = public_key_to_b64(public_key_object)
        fingerprint = public_key_fingerprint(public_key_object)
        payload = sign_manifest(payload, private_key, public_key)
        if signature_override is not None:
            payload["signature"] = signature_override

    target = tmp_path / name
    replaced = tamper or {}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        if not omit_manifest:
            archive.writestr(
                f"{prefix}{MANIFEST_FILE}",
                json.dumps(payload, ensure_ascii=False, indent=2),
            )
        for relative, data in contents.items():
            archive.writestr(f"{prefix}{relative}", replaced.get(relative, data))
        for relative, data in (extra or {}).items():
            archive.writestr(f"{prefix}{relative}", data)
        for relative, data in (raw or {}).items():
            archive.writestr(relative, data)
    return PackageSpec(path=target, public_key=public_key, fingerprint=fingerprint)


def add_symlink_member(path: Path, member: str, target: str = "plugin.py") -> None:
    """Добавляет в существующий архив символическую ссылку."""
    info = zipfile.ZipInfo(member)
    info.external_attr = (0o120777 << 16) & 0xFFFFFFFF
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr(info, target)
