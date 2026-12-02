"""Безопасная установка плагинов из zip-архива.

Пакет содержит ``plugin.json`` с SHA-256 хэшами всех файлов и, необязательно,
подпись Ed25519. Архив распаковывается вручную: символические ссылки,
абсолютные пути и ``..`` запрещены, размеры ограничены. Проверенный пакет
попадает в карантин и активируется только явным действием пользователя.
"""

from __future__ import annotations

import logging
import ntpath
import re
import shutil
import stat
import tempfile
import uuid
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.errors import IdentityError, PluginPackageError
from core.i18n import tr
from core.jsonio import read_json, write_json_atomic
from core.plugin_base import PLUGIN_ID_PATTERN
from core.plugin_trust import PublisherTrustStore
from core.security import (
    canonical_json,
    public_key_fingerprint,
    public_key_from_b64,
    sign_bytes,
    verify_bytes,
)

logger = logging.getLogger(__name__)

PACKAGE_SCHEMA = 1
PLUGIN_API_VERSION = 1
MANIFEST_FILE = "plugin.json"
PACKAGE_META_FILE = "_package.json"
QUARANTINE_DIR_NAME = "_quarantine"
BACKUP_DIR_NAME = "_backup"

MAX_ARCHIVE_FILES = 2000
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_ARCHIVE_BYTES = 100 * 1024 * 1024

_VERSION_PATTERN = re.compile(r"^\d+(?:\.\d+){0,3}(?:[-+][0-9A-Za-z.-]+)?$")
_HASH_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
_UNSAFE_DIR_CHARS = re.compile(r"[^0-9A-Za-z._-]+")


@dataclass(frozen=True)
class PluginManifest:
    """Проверенный манифест плагина."""

    schema: int
    plugin_id: str
    title: str
    version: str
    api_version: int
    entry: str
    files: Mapping[str, str]
    author: str = ""
    description: str = ""
    public_key: str | None = None
    signature: str | None = None
    signed_payload: bytes = field(default=b"", repr=False, compare=False)

    @property
    def signed(self) -> bool:
        """Есть ли у пакета подпись издателя."""
        return self.signature is not None

    @classmethod
    def from_dict(cls, data: object) -> PluginManifest:
        """Проверяет словарь ``plugin.json`` и строит манифест."""
        if not isinstance(data, Mapping):
            raise PluginPackageError(
                tr("error.plugin_package.manifest_invalid", error="not object")
            )

        payload = {key: value for key, value in data.items() if key != "signature"}
        signed_payload = canonical_json(payload)

        schema = _require_int(data, "schema")
        if schema != PACKAGE_SCHEMA:
            raise PluginPackageError(tr("error.plugin_package.schema_unsupported", schema=schema))

        plugin_id = _require_str(data, "plugin_id")
        if not PLUGIN_ID_PATTERN.fullmatch(plugin_id):
            raise PluginPackageError(tr("error.plugin_package.field_invalid", key="plugin_id"))

        title = _require_str(data, "title")
        version = _require_str(data, "version")
        if not _VERSION_PATTERN.fullmatch(version):
            raise PluginPackageError(tr("error.plugin_package.version_invalid", version=version))

        api_version = _require_int(data, "api_version")
        if api_version != PLUGIN_API_VERSION:
            raise PluginPackageError(
                tr(
                    "error.plugin_package.api_unsupported",
                    api_version=api_version,
                    supported=PLUGIN_API_VERSION,
                )
            )

        entry = _require_str(data, "entry")
        if not _is_safe_relative(entry) or not entry.endswith(".py"):
            raise PluginPackageError(tr("error.plugin_package.entry_invalid", entry=entry))

        files = _parse_files(data.get("files"))
        if entry not in files:
            raise PluginPackageError(tr("error.plugin_package.entry_missing", entry=entry))

        public_key = _optional_nullable_str(data, "public_key")
        signature = _optional_nullable_str(data, "signature")
        if (public_key is None) != (signature is None):
            raise PluginPackageError(tr("error.plugin_package.signature_incomplete"))

        return cls(
            schema=schema,
            plugin_id=plugin_id,
            title=title,
            version=version,
            api_version=api_version,
            entry=entry,
            files=files,
            author=_optional_str(data, "author"),
            description=_optional_str(data, "description"),
            public_key=public_key,
            signature=signature,
            signed_payload=signed_payload,
        )


@dataclass(frozen=True)
class PackageInspection:
    """Результат проверки архива без установки."""

    manifest: PluginManifest
    fingerprint: str | None
    signed: bool
    signature_valid: bool


@dataclass(frozen=True)
class QuarantinedPackage:
    """Пакет, ожидающий активации пользователем."""

    plugin_id: str
    title: str
    version: str
    path: Path
    fingerprint: str | None
    signed: bool
    source_name: str
    installed_at: str

    def to_dict(self) -> dict[str, object]:
        """Метаданные для ``_package.json`` внутри карантина."""
        return {
            "plugin_id": self.plugin_id,
            "title": self.title,
            "version": self.version,
            "fingerprint": self.fingerprint,
            "signed": self.signed,
            "source_name": self.source_name,
            "installed_at": self.installed_at,
        }

    @classmethod
    def from_dict(cls, path: Path, data: object) -> QuarantinedPackage:
        """Читает метаданные карантина."""
        if not isinstance(data, Mapping):
            raise PluginPackageError(tr("error.plugin_package.quarantine_corrupt", path=path))
        plugin_id = data.get("plugin_id")
        title = data.get("title")
        version = data.get("version")
        fingerprint = data.get("fingerprint")
        signed = data.get("signed")
        source_name = data.get("source_name")
        installed_at = data.get("installed_at")
        if (
            not isinstance(plugin_id, str)
            or not PLUGIN_ID_PATTERN.fullmatch(plugin_id)
            or not isinstance(title, str)
            or not isinstance(version, str)
            or (fingerprint is not None and not isinstance(fingerprint, str))
            or not isinstance(signed, bool)
            or not isinstance(source_name, str)
            or not isinstance(installed_at, str)
        ):
            raise PluginPackageError(tr("error.plugin_package.quarantine_corrupt", path=path))
        return cls(
            plugin_id=plugin_id,
            title=title,
            version=version,
            path=path,
            fingerprint=fingerprint,
            signed=signed,
            source_name=source_name,
            installed_at=installed_at,
        )


def inspect_plugin_zip(zip_path: Path) -> PackageInspection:
    """Распаковывает архив во временный каталог и проверяет его."""
    with tempfile.TemporaryDirectory(prefix="syncmachine-plugin-") as temporary:
        return _extract_and_validate(Path(zip_path), Path(temporary))


def install_plugin_zip(
    zip_path: Path,
    plugins_dir: Path,
    trust_store: PublisherTrustStore,
    *,
    allow_unsigned: bool = False,
    trust_publisher: bool = False,
) -> QuarantinedPackage:
    """Проверяет архив и помещает пакет в карантин.

    ``allow_unsigned`` разрешает неподписанный пакет, а ``trust_publisher``
    добавляет издателя в хранилище доверия. Решение принимает интерфейс,
    ядро лишь выполняет его и не показывает диалогов.
    """
    source = Path(zip_path)
    target_dir = Path(plugins_dir)
    quarantine_root = target_dir / QUARANTINE_DIR_NAME
    quarantine_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=quarantine_root))

    try:
        inspection = _extract_and_validate(source, staging)
        manifest = inspection.manifest

        if inspection.signed:
            fingerprint = inspection.fingerprint
            if fingerprint is None:
                raise PluginPackageError(tr("error.plugin_package.public_key_invalid"))
            if not trust_store.is_trusted(fingerprint):
                if not trust_publisher:
                    raise PluginPackageError(
                        tr("error.plugin_package.publisher_untrusted", fingerprint=fingerprint)
                    )
                trust_store.trust(
                    fingerprint,
                    manifest.public_key or "",
                    manifest.author or manifest.title,
                )
        elif not allow_unsigned:
            raise PluginPackageError(tr("error.plugin_package.unsigned_denied"))

        final = quarantine_root / _quarantine_dir_name(manifest)
        while final.exists():
            final = quarantine_root / _quarantine_dir_name(manifest)
        package = QuarantinedPackage(
            plugin_id=manifest.plugin_id,
            title=manifest.title,
            version=manifest.version,
            path=final,
            fingerprint=inspection.fingerprint,
            signed=inspection.signed,
            source_name=source.name,
            installed_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        write_json_atomic(staging / PACKAGE_META_FILE, package.to_dict())
        staging.rename(final)
        logger.info(tr("log.plugin_package.quarantined", plugin_id=manifest.plugin_id, path=final))
        return package
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def list_quarantined(plugins_dir: Path) -> tuple[QuarantinedPackage, ...]:
    """Читает карантин; повреждённая запись пропускается с предупреждением."""
    root = Path(plugins_dir) / QUARANTINE_DIR_NAME
    if not root.is_dir():
        return ()

    packages: list[QuarantinedPackage] = []
    for entry in sorted(root.iterdir(), key=lambda path: path.name):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        meta_path = entry / PACKAGE_META_FILE
        if not meta_path.is_file():
            logger.warning(tr("error.plugin_package.quarantine_corrupt", path=entry))
            continue
        try:
            data = read_json(meta_path)
            packages.append(QuarantinedPackage.from_dict(entry, data))
        except (OSError, ValueError, PluginPackageError) as exc:
            logger.warning(tr("error.plugin_package.quarantine_corrupt", path=entry, error=exc))
    return tuple(packages)


def activate_package(package: QuarantinedPackage, plugins_dir: Path) -> Path:
    """Переносит пакет из карантина в каталог плагинов."""
    target_dir = Path(plugins_dir)
    quarantine_root = (target_dir / QUARANTINE_DIR_NAME).resolve()
    source = package.path.resolve()
    if not source.is_dir():
        raise PluginPackageError(tr("error.plugin_package.not_found", path=source))
    if not source.is_relative_to(quarantine_root):
        raise PluginPackageError(tr("error.plugin_package.outside_quarantine", path=source))
    if not PLUGIN_ID_PATTERN.fullmatch(package.plugin_id):
        raise PluginPackageError(tr("error.plugin_package.field_invalid", key="plugin_id"))

    meta_path = source / PACKAGE_META_FILE
    if not meta_path.is_file():
        raise PluginPackageError(tr("error.plugin_package.quarantine_corrupt", path=source))
    meta_path.unlink()

    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / package.plugin_id
    if target.exists():
        backup_root = target_dir / BACKUP_DIR_NAME
        backup_root.mkdir(parents=True, exist_ok=True)
        backup = backup_root / f"{package.plugin_id}-{uuid.uuid4().hex[:8]}"
        shutil.move(str(target), str(backup))
        logger.info(tr("log.plugin_package.backup", path=backup))

    shutil.move(str(source), str(target))
    logger.info(tr("log.plugin_package.activated", plugin_id=package.plugin_id, path=target))
    return target


def discard_package(package: QuarantinedPackage) -> bool:
    """Удаляет пакет из карантина; возвращает True, если запись была."""
    source = package.path
    if not source.is_dir():
        return False
    if not (source / PACKAGE_META_FILE).is_file():
        raise PluginPackageError(tr("error.plugin_package.quarantine_corrupt", path=source))
    shutil.rmtree(source)
    logger.info(tr("log.plugin_package.discarded", plugin_id=package.plugin_id))
    return True


def sign_manifest(
    manifest: Mapping[str, Any],
    private_key: Ed25519PrivateKey,
    public_key: str,
) -> dict[str, object]:
    """Добавляет публичный ключ и подпись к словарю манифеста."""
    payload = {key: value for key, value in manifest.items() if key != "signature"}
    payload["public_key"] = public_key
    result: dict[str, object] = dict(payload)
    result["signature"] = sign_bytes(canonical_json(payload), private_key)
    return result


def _extract_and_validate(zip_path: Path, destination: Path) -> PackageInspection:
    if not zip_path.is_file():
        raise PluginPackageError(tr("error.plugin_package.zip_missing", path=zip_path))
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise PluginPackageError(tr("error.plugin_package.zip_corrupt", error=exc)) from exc
    except OSError as exc:
        raise PluginPackageError(tr("error.plugin_package.zip_corrupt", error=exc)) from exc

    with archive:
        members = _prepare_members(archive)
        _extract_members(archive, members, destination)

    manifest_path = destination / MANIFEST_FILE
    if not manifest_path.is_file():
        raise PluginPackageError(tr("error.plugin_package.manifest_missing"))
    try:
        data = read_json(manifest_path)
    except (OSError, ValueError) as exc:
        raise PluginPackageError(tr("error.plugin_package.manifest_invalid", error=exc)) from exc

    manifest = PluginManifest.from_dict(data)
    _verify_files(manifest, destination)
    fingerprint, signature_valid = _verify_signature(manifest)
    return PackageInspection(
        manifest=manifest,
        fingerprint=fingerprint,
        signed=manifest.signed,
        signature_valid=signature_valid,
    )


def _prepare_members(archive: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, str]]:
    infos = [info for info in archive.infolist() if not info.is_dir()]
    if len(infos) > MAX_ARCHIVE_FILES:
        raise PluginPackageError(
            tr("error.plugin_package.too_many_files", count=len(infos), limit=MAX_ARCHIVE_FILES)
        )
    total = sum(info.file_size for info in infos)
    if total > MAX_ARCHIVE_BYTES:
        raise PluginPackageError(
            tr("error.plugin_package.archive_too_large", size=total, limit=MAX_ARCHIVE_BYTES)
        )

    names: list[str] = []
    seen: set[str] = set()
    for info in infos:
        if info.flag_bits & 0x1:
            raise PluginPackageError(tr("error.plugin_package.zip_encrypted"))
        if _is_symlink(info):
            raise PluginPackageError(tr("error.plugin_package.symlink", path=info.filename))
        if not _is_regular(info):
            raise PluginPackageError(tr("error.plugin_package.special_file", path=info.filename))
        if info.file_size > MAX_FILE_BYTES:
            raise PluginPackageError(
                tr(
                    "error.plugin_package.file_too_large",
                    path=info.filename,
                    size=info.file_size,
                    limit=MAX_FILE_BYTES,
                )
            )
        name = _normalize_archive_name(info.filename)
        key = name.casefold()
        if key in seen:
            raise PluginPackageError(tr("error.plugin_package.duplicate_file", path=name))
        seen.add(key)
        names.append(name)

    prefix = _manifest_prefix(names)
    members: list[tuple[zipfile.ZipInfo, str]] = []
    for info, name in zip(infos, names, strict=True):
        relative = name[len(prefix) :] if prefix else name
        if not relative:
            raise PluginPackageError(tr("error.plugin_package.unsafe_path", path=name))
        members.append((info, relative))
    return members


def _extract_members(
    archive: zipfile.ZipFile,
    members: list[tuple[zipfile.ZipInfo, str]],
    destination: Path,
) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    for info, relative in members:
        target = destination.joinpath(*relative.split("/"))
        if not _is_within(target, root):
            raise PluginPackageError(tr("error.plugin_package.unsafe_path", path=relative))
        target.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        try:
            with archive.open(info) as source, target.open("wb") as sink:
                while chunk := source.read(65536):
                    written += len(chunk)
                    if written > MAX_FILE_BYTES:
                        raise PluginPackageError(
                            tr(
                                "error.plugin_package.file_too_large",
                                path=relative,
                                size=written,
                                limit=MAX_FILE_BYTES,
                            )
                        )
                    sink.write(chunk)
        except PluginPackageError:
            raise
        except (OSError, RuntimeError) as exc:
            raise PluginPackageError(
                tr("error.plugin_package.extract_failed", path=relative, error=exc)
            ) from exc


def _verify_files(manifest: PluginManifest, root: Path) -> None:
    actual: dict[str, Path] = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise PluginPackageError(
                tr("error.plugin_package.symlink", path=path.relative_to(root).as_posix())
            )
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if relative == MANIFEST_FILE:
            continue
        actual[relative] = path

    for relative, expected in manifest.files.items():
        candidate = actual.get(relative)
        if candidate is None:
            raise PluginPackageError(tr("error.plugin_package.file_missing", path=relative))
        if _sha256_file(candidate) != expected:
            raise PluginPackageError(tr("error.plugin_package.file_hash_mismatch", path=relative))

    extra = sorted(set(actual) - set(manifest.files))
    if extra:
        raise PluginPackageError(tr("error.plugin_package.extra_file", path=extra[0]))


def _verify_signature(manifest: PluginManifest) -> tuple[str | None, bool]:
    if manifest.signature is None or manifest.public_key is None:
        return None, False
    try:
        public_key = public_key_from_b64(manifest.public_key)
    except IdentityError as exc:
        raise PluginPackageError(tr("error.plugin_package.public_key_invalid")) from exc
    if not verify_bytes(manifest.signed_payload, manifest.signature, public_key):
        raise PluginPackageError(tr("error.plugin_package.signature_invalid"))
    return public_key_fingerprint(public_key), True


def _parse_files(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping) or not value:
        raise PluginPackageError(tr("error.plugin_package.files_invalid"))
    files: dict[str, str] = {}
    for name, digest in value.items():
        if not isinstance(name, str) or not _is_safe_relative(name) or name == MANIFEST_FILE:
            raise PluginPackageError(tr("error.plugin_package.files_invalid"))
        if not isinstance(digest, str) or not _HASH_PATTERN.fullmatch(digest):
            raise PluginPackageError(tr("error.plugin_package.hash_invalid", path=name))
        files[name] = digest.lower()
    return files


def _manifest_prefix(names: list[str]) -> str:
    if MANIFEST_FILE in names:
        return ""
    top_level = {name.split("/", 1)[0] for name in names if "/" in name}
    if len(top_level) == 1:
        segment = next(iter(top_level))
        prefixed = f"{segment}/{MANIFEST_FILE}"
        if prefixed in names and all(name.startswith(f"{segment}/") for name in names):
            return f"{segment}/"
    raise PluginPackageError(tr("error.plugin_package.manifest_missing"))


def _normalize_archive_name(name: str) -> str:
    normalized = name.replace("\\", "/")
    if not _is_safe_relative(normalized):
        raise PluginPackageError(tr("error.plugin_package.unsafe_path", path=name))
    return normalized


def _is_safe_relative(name: str) -> bool:
    if not name or "\x00" in name or "\\" in name or name.startswith("/"):
        return False
    if ntpath.splitdrive(name)[0]:
        return False
    parts = name.split("/")
    return all(part not in ("", ".", "..") for part in parts)


def _is_within(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root)
    except OSError:
        return False


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return bool(mode) and stat.S_ISLNK(mode)


def _is_regular(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    if not stat.S_IFMT(mode):
        return True
    return stat.S_ISREG(mode) or stat.S_ISDIR(mode)


def _sha256_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def _quarantine_dir_name(manifest: PluginManifest) -> str:
    version = _UNSAFE_DIR_CHARS.sub("_", manifest.version)[:32] or "0"
    return f"{manifest.plugin_id}-{version}-{uuid.uuid4().hex[:8]}"


def _require_str(data: Mapping[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PluginPackageError(tr("error.plugin_package.field_invalid", key=key))
    return value


def _optional_str(data: Mapping[str, object], key: str) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise PluginPackageError(tr("error.plugin_package.field_invalid", key=key))
    return value


def _optional_nullable_str(data: Mapping[str, object], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise PluginPackageError(tr("error.plugin_package.field_invalid", key=key))
    return value


def _require_int(data: Mapping[str, object], key: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise PluginPackageError(tr("error.plugin_package.field_invalid", key=key))
    return value


__all__ = [
    "MANIFEST_FILE",
    "PACKAGE_META_FILE",
    "PACKAGE_SCHEMA",
    "PLUGIN_API_VERSION",
    "QUARANTINE_DIR_NAME",
    "PackageInspection",
    "PluginManifest",
    "QuarantinedPackage",
    "activate_package",
    "discard_package",
    "inspect_plugin_zip",
    "install_plugin_zip",
    "list_quarantined",
    "sign_manifest",
]
