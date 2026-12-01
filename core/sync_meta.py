"""Метаданные папок, которыми пиры обмениваются через ``_syncmeta``.

Каждый пир пишет только свой каталог ``peers/<login>``, поэтому файлы разных
узлов не конфликтуют. Путь папки локален для машины и в метаданные не
попадает: там лежат только ``folder_id``, владелец, время и секции плагинов.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.config import FolderConfig
from core.errors import SyncMetaError
from core.i18n import tr
from core.identity import is_valid_login
from core.jsonio import read_json, write_json_atomic
from core.plugin_base import PLUGIN_ID_PATTERN, FolderPlugin

META_VERSION = 1
PEERS_DIR = "peers"
FOLDERS_DIR = "folders"
META_SUFFIX = ".json"

# Идентификатор служебной папки Syncthing, в которой лежат метаданные пиров.
SYNCMETA_FOLDER_ID = "_syncmeta"

_FOLDER_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_META_FILE_PATTERN = re.compile(r"^[0-9a-f]{32}\.json$")

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FolderMeta:
    """Метаданные одной папки, опубликованные пиром."""

    folder_id: str
    login: str
    plugins: dict[str, dict[str, Any]]
    updated_at: str
    version: int = META_VERSION

    def to_dict(self) -> dict[str, Any]:
        """Представление для файла ``_syncmeta``."""
        return {
            "version": self.version,
            "folder_id": self.folder_id,
            "login": self.login,
            "updated_at": self.updated_at,
            "plugins": {plugin_id: dict(section) for plugin_id, section in self.plugins.items()},
        }

    @classmethod
    def from_dict(cls, data: object) -> FolderMeta:
        """Читает метаданные и проверяет структуру, версию и идентификаторы."""
        if not isinstance(data, Mapping):
            raise SyncMetaError(tr("error.syncmeta.not_object"))

        version = data.get("version")
        if isinstance(version, bool) or not isinstance(version, int):
            raise SyncMetaError(tr("error.syncmeta.field_missing", key="version"))
        if version != META_VERSION:
            raise SyncMetaError(
                tr(
                    "error.syncmeta.version_unsupported",
                    version=version,
                    expected=META_VERSION,
                )
            )

        raw_plugins = data.get("plugins", {})
        if not isinstance(raw_plugins, Mapping):
            raise SyncMetaError(tr("error.syncmeta.plugins_invalid"))

        plugins: dict[str, dict[str, Any]] = {}
        for plugin_id, section in raw_plugins.items():
            if not isinstance(plugin_id, str) or not PLUGIN_ID_PATTERN.fullmatch(plugin_id):
                raise SyncMetaError(tr("error.syncmeta.plugin_id_invalid", plugin_id=plugin_id))
            if not isinstance(section, Mapping):
                raise SyncMetaError(
                    tr("error.syncmeta.plugin_section_invalid", plugin_id=plugin_id)
                )
            plugins[plugin_id] = dict(section)

        meta = cls(
            folder_id=_require_str(data, "folder_id"),
            login=_require_str(data, "login"),
            plugins=plugins,
            updated_at=_require_str(data, "updated_at"),
            version=version,
        )
        meta.validate()
        return meta

    def validate(self) -> None:
        """Проверяет версию, идентификаторы и секции плагинов."""
        if self.version != META_VERSION:
            raise SyncMetaError(
                tr(
                    "error.syncmeta.version_unsupported",
                    version=self.version,
                    expected=META_VERSION,
                )
            )
        _validate_folder_id(self.folder_id)
        _validate_login(self.login)
        if not isinstance(self.updated_at, str) or not self.updated_at.strip():
            raise SyncMetaError(tr("error.syncmeta.updated_at_invalid"))
        if not isinstance(self.plugins, Mapping):
            raise SyncMetaError(tr("error.syncmeta.plugins_invalid"))
        for plugin_id, section in self.plugins.items():
            if not isinstance(plugin_id, str) or not PLUGIN_ID_PATTERN.fullmatch(plugin_id):
                raise SyncMetaError(tr("error.syncmeta.plugin_id_invalid", plugin_id=plugin_id))
            if not isinstance(section, Mapping):
                raise SyncMetaError(
                    tr("error.syncmeta.plugin_section_invalid", plugin_id=plugin_id)
                )


def peer_folders_dir(root: Path, login: str) -> Path:
    """Каталог опубликованных папок одного пира."""
    _validate_login(login)
    return Path(root) / PEERS_DIR / login / FOLDERS_DIR


def folder_meta_path(root: Path, login: str, folder_id: str) -> Path:
    """Путь файла метаданных: ``peers/<login>/folders/<folder_id>.json``."""
    _validate_folder_id(folder_id)
    return peer_folders_dir(root, login) / f"{folder_id}{META_SUFFIX}"


def build_folder_meta(
    folder: FolderConfig,
    login: str,
    plugins: Mapping[str, FolderPlugin],
    *,
    now: datetime | None = None,
) -> FolderMeta:
    """Собирает метаданные папки, сериализуя настройки каждого плагина."""
    _validate_login(login)
    _validate_folder_id(folder.folder_id)

    sections: dict[str, dict[str, Any]] = {}
    for plugin_id in folder.plugins:
        plugin = plugins.get(plugin_id)
        if plugin is None:
            raise SyncMetaError(tr("error.syncmeta.plugin_missing", plugin_id=plugin_id))
        settings = folder.plugin_settings.get(plugin_id, {})
        try:
            plugin.validate_settings(settings)
            section = plugin.serialize_meta(settings)
        except Exception as exc:
            raise SyncMetaError(
                tr("error.syncmeta.plugin_serialize", plugin_id=plugin_id, error=exc)
            ) from exc
        if not isinstance(section, Mapping):
            raise SyncMetaError(tr("error.syncmeta.plugin_section_invalid", plugin_id=plugin_id))
        sections[plugin_id] = dict(section)

    return FolderMeta(
        folder_id=folder.folder_id,
        login=login,
        plugins=sections,
        updated_at=_timestamp(now),
    )


def deserialize_plugin_settings(
    meta: FolderMeta,
    plugins: Mapping[str, FolderPlugin],
) -> dict[str, dict[str, Any]]:
    """Проверяет секции плагинов и возвращает настройки для конфигурации."""
    meta.validate()
    settings: dict[str, dict[str, Any]] = {}
    for plugin_id, section in meta.plugins.items():
        plugin = plugins.get(plugin_id)
        if plugin is None:
            raise SyncMetaError(tr("error.syncmeta.plugin_missing", plugin_id=plugin_id))
        try:
            values = plugin.deserialize_meta(section)
        except Exception as exc:
            raise SyncMetaError(
                tr("error.syncmeta.plugin_deserialize", plugin_id=plugin_id, error=exc)
            ) from exc
        if not isinstance(values, Mapping):
            raise SyncMetaError(tr("error.syncmeta.plugin_section_invalid", plugin_id=plugin_id))
        settings[plugin_id] = dict(values)
    return settings


def save_folder_meta(root: Path, meta: FolderMeta) -> Path:
    """Атомарно сохраняет метаданные папки."""
    meta.validate()
    path = folder_meta_path(root, meta.login, meta.folder_id)
    try:
        return write_json_atomic(path, meta.to_dict())
    except OSError as exc:
        raise SyncMetaError(tr("error.syncmeta.save_failed", path=path, error=exc)) from exc


def load_folder_meta(root: Path, login: str, folder_id: str) -> FolderMeta | None:
    """Читает метаданные папки; отсутствие файла возвращает ``None``."""
    path = folder_meta_path(root, login, folder_id)
    try:
        data = read_json(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SyncMetaError(tr("error.syncmeta.read_failed", path=path, error=exc)) from exc
    except json.JSONDecodeError as exc:
        raise SyncMetaError(tr("error.syncmeta.json_invalid", path=path)) from exc

    meta = FolderMeta.from_dict(data)
    if meta.login != login:
        raise SyncMetaError(
            tr(
                "error.syncmeta.login_mismatch",
                path=path,
                expected=login,
                actual=meta.login,
            )
        )
    if meta.folder_id != folder_id:
        raise SyncMetaError(
            tr(
                "error.syncmeta.folder_id_mismatch",
                path=path,
                expected=folder_id,
                actual=meta.folder_id,
            )
        )
    return meta


def load_peer_meta(root: Path, login: str) -> tuple[FolderMeta, ...]:
    """Читает все опубликованные папки пира в порядке ``folder_id``."""
    directory = peer_folders_dir(root, login)
    if not directory.is_dir():
        return ()
    metas: list[FolderMeta] = []
    for path in sorted(directory.iterdir(), key=lambda item: item.name):
        if not path.is_file() or not _META_FILE_PATTERN.fullmatch(path.name):
            continue
        meta = load_folder_meta(root, login, path.stem)
        if meta is not None:
            metas.append(meta)
    return tuple(metas)


def list_peer_logins(root: Path) -> tuple[str, ...]:
    """Логины пиров, которые уже публиковали метаданные."""
    directory = Path(root) / PEERS_DIR
    if not directory.is_dir():
        return ()
    return tuple(
        sorted(
            entry.name
            for entry in directory.iterdir()
            if entry.is_dir() and is_valid_login(entry.name)
        )
    )


def _timestamp(now: datetime | None) -> str:
    moment = now if now is not None else datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).replace(microsecond=0).isoformat()


def _require_str(data: Mapping[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SyncMetaError(tr("error.syncmeta.field_missing", key=key))
    return value


def _validate_login(login: str) -> None:
    if not isinstance(login, str) or not is_valid_login(login):
        raise SyncMetaError(tr("error.syncmeta.login_invalid", login=login))


def _validate_folder_id(folder_id: str) -> None:
    if not isinstance(folder_id, str) or not _FOLDER_ID_PATTERN.fullmatch(folder_id):
        raise SyncMetaError(tr("error.syncmeta.folder_id_invalid", folder_id=folder_id))
