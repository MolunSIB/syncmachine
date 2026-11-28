"""Конфигурация приложения и синхронизируемых папок.

Путь папки локален для каждой машины и не синхронизируется: в метаданные
уходит только ``folder_id``. Настройки плагинов лежат отдельно от ядра,
поэтому добавление новой игры не требует правок этого модуля.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core import paths
from core.errors import ConfigError
from core.identity import is_valid_login
from core.jsonio import read_json, write_json_atomic

CONFIG_VERSION = 1
DEFAULT_SYNCTHING_URL = "http://127.0.0.1:8384"
DEFAULT_TIMEOUT = 10.0

_FOLDER_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_PLUGIN_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,31}$")


def new_folder_id() -> str:
    """Генерирует идентификатор папки, общий для всех пиров."""
    return uuid.uuid4().hex


@dataclass(frozen=True)
class SyncthingConfig:
    """Параметры подключения к Syncthing REST API."""

    url: str = DEFAULT_SYNCTHING_URL
    api_key: str = ""
    timeout: float = DEFAULT_TIMEOUT

    def validate(self) -> None:
        """Проверяет URL и таймаут."""
        if not self.url.startswith(("http://", "https://")):
            raise ConfigError("URL Syncthing должен начинаться с http:// или https://.")
        if self.timeout <= 0:
            raise ConfigError("Таймаут Syncthing должен быть положительным числом.")

    def to_dict(self) -> dict[str, object]:
        return {"url": self.url, "api_key": self.api_key, "timeout": self.timeout}

    @classmethod
    def from_dict(cls, data: object) -> SyncthingConfig:
        if not isinstance(data, Mapping):
            raise ConfigError("Раздел syncthing должен быть JSON-объектом.")

        url = data.get("url", DEFAULT_SYNCTHING_URL)
        api_key = data.get("api_key", "")
        timeout = data.get("timeout", DEFAULT_TIMEOUT)
        if not isinstance(url, str):
            raise ConfigError("Поле syncthing.url должно быть строкой.")
        if not isinstance(api_key, str):
            raise ConfigError("Поле syncthing.api_key должно быть строкой.")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ConfigError("Поле syncthing.timeout должно быть числом.")

        config = cls(url=url, api_key=api_key, timeout=float(timeout))
        config.validate()
        return config


@dataclass
class FolderConfig:
    """Синхронизируемая папка."""

    folder_id: str
    label: str
    path: str
    peers: tuple[str, ...] = ()
    plugins: tuple[str, ...] = ()
    plugin_settings: dict[str, dict[str, Any]] = field(default_factory=dict)

    def validate(self) -> None:
        """Проверяет идентификатор, путь, пиров и плагины."""
        if not _FOLDER_ID_PATTERN.fullmatch(self.folder_id):
            raise ConfigError(
                f"Некорректный folder_id «{self.folder_id}»: ожидаются 32 hex-символа."
            )
        if not self.label.strip():
            raise ConfigError("Имя папки не может быть пустым.")
        if not os.path.isabs(os.path.expanduser(self.path)):
            raise ConfigError(f"Путь папки должен быть абсолютным: {self.path}")

        for login in self.peers:
            if not is_valid_login(login):
                raise ConfigError(f"Некорректный логин пира «{login}» в папке {self.label}.")
        if len(set(self.peers)) != len(self.peers):
            raise ConfigError(f"В папке {self.label} один и тот же пир указан дважды.")

        for plugin_id in self.plugins:
            if not _PLUGIN_ID_PATTERN.fullmatch(plugin_id):
                raise ConfigError(f"Некорректный идентификатор плагина «{plugin_id}».")
        if len(set(self.plugins)) != len(self.plugins):
            raise ConfigError(f"В папке {self.label} один и тот же плагин указан дважды.")

        _validate_plugin_settings(self.plugin_settings, f"папки {self.label}")

    def path_key(self) -> str:
        """Ключ для сравнения путей без учёта регистра на Windows."""
        expanded = os.path.expanduser(self.path)
        return os.path.normcase(os.path.abspath(expanded))

    def to_dict(self) -> dict[str, object]:
        return {
            "folder_id": self.folder_id,
            "label": self.label,
            "path": self.path,
            "peers": list(self.peers),
            "plugins": list(self.plugins),
            "plugin_settings": self.plugin_settings,
        }

    @classmethod
    def from_dict(cls, data: object) -> FolderConfig:
        if not isinstance(data, Mapping):
            raise ConfigError("Запись папки повреждена: ожидался JSON-объект.")

        folder = cls(
            folder_id=_require_str(data, "folder_id", "папки"),
            label=_require_str(data, "label", "папки"),
            path=_require_str(data, "path", "папки"),
            peers=tuple(_optional_str_list(data, "peers", "папки")),
            plugins=tuple(_optional_str_list(data, "plugins", "папки")),
            plugin_settings=_optional_plugin_settings(data, "plugin_settings"),
        )
        folder.validate()
        return folder


@dataclass
class AppConfig:
    """Корневая конфигурация приложения."""

    syncthing: SyncthingConfig = field(default_factory=SyncthingConfig)
    syncmeta_dir: str | None = None
    plugin_settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    folders: list[FolderConfig] = field(default_factory=list)
    version: int = CONFIG_VERSION

    def validate(self) -> None:
        """Проверяет версию, Syncthing, плагины и уникальность папок."""
        if self.version != CONFIG_VERSION:
            raise ConfigError(
                f"Неподдерживаемая версия конфигурации: {self.version}. Ожидается {CONFIG_VERSION}."
            )
        self.syncthing.validate()
        if self.syncmeta_dir is not None:
            if not isinstance(self.syncmeta_dir, str) or not self.syncmeta_dir.strip():
                raise ConfigError("Директория _syncmeta должна быть непустой строкой.")
            if not os.path.isabs(os.path.expanduser(self.syncmeta_dir)):
                raise ConfigError("Директория _syncmeta должна быть абсолютным путём.")
        _validate_plugin_settings(self.plugin_settings, "глобальных настроек")
        _validate_folders(self.folders)

    def get_folder(self, folder_id: str) -> FolderConfig | None:
        """Папка по идентификатору."""
        for folder in self.folders:
            if folder.folder_id == folder_id:
                return folder
        return None

    def folder_by_path(self, path: str) -> FolderConfig | None:
        """Папка по локальному пути."""
        key = os.path.normcase(os.path.abspath(os.path.expanduser(path)))
        for folder in self.folders:
            if folder.path_key() == key:
                return folder
        return None

    def upsert_folder(self, folder: FolderConfig) -> None:
        """Добавляет папку или заменяет её по folder_id."""
        folder.validate()
        candidate = [item for item in self.folders if item.folder_id != folder.folder_id]
        candidate.append(folder)
        _validate_folders(candidate)
        self.folders = candidate

    def remove_folder(self, folder_id: str) -> bool:
        """Удаляет папку; возвращает True, если запись была."""
        remaining = [item for item in self.folders if item.folder_id != folder_id]
        if len(remaining) == len(self.folders):
            return False
        self.folders = remaining
        return True

    def to_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "syncthing": self.syncthing.to_dict(),
            "syncmeta_dir": self.syncmeta_dir,
            "plugin_settings": self.plugin_settings,
            "folders": [folder.to_dict() for folder in self.folders],
        }

    @classmethod
    def from_dict(cls, data: object) -> AppConfig:
        if not isinstance(data, Mapping):
            raise ConfigError("Файл config.json повреждён: ожидался JSON-объект.")

        version = data.get("version")
        if isinstance(version, bool) or not isinstance(version, int):
            raise ConfigError("В config.json отсутствует числовое поле version.")
        if version != CONFIG_VERSION:
            raise ConfigError(
                f"Неподдерживаемая версия конфигурации: {version}. Ожидается {CONFIG_VERSION}."
            )

        syncmeta_dir = data.get("syncmeta_dir")
        if syncmeta_dir is not None and not isinstance(syncmeta_dir, str):
            raise ConfigError("Поле syncmeta_dir должно быть строкой или null.")

        raw_folders = data.get("folders", [])
        if not isinstance(raw_folders, list):
            raise ConfigError("Поле folders должно быть списком.")

        config = cls(
            syncthing=SyncthingConfig.from_dict(data.get("syncthing", {})),
            syncmeta_dir=syncmeta_dir,
            plugin_settings=_optional_plugin_settings(data, "plugin_settings"),
            folders=[FolderConfig.from_dict(item) for item in raw_folders],
            version=version,
        )
        config.validate()
        return config


def load_config(path: Path | None = None) -> AppConfig:
    """Читает config.json."""
    target = path or paths.config_path()
    try:
        data = read_json(target)
    except FileNotFoundError as exc:
        raise ConfigError(f"Файл конфигурации не найден: {target}") from exc
    except OSError as exc:
        raise ConfigError(f"Не удалось прочитать {target}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError("Файл config.json повреждён: это не корректный JSON.") from exc
    return AppConfig.from_dict(data)


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    """Атомарно сохраняет config.json как приватный файл."""
    config.validate()
    target = path or paths.config_path()
    try:
        return write_json_atomic(target, config.to_dict(), private=True)
    except OSError as exc:
        raise ConfigError(f"Не удалось сохранить {target}: {exc}") from exc


def load_or_create_config(path: Path | None = None) -> AppConfig:
    """Загружает конфигурацию или создаёт файл со значениями по умолчанию."""
    target = path or paths.config_path()
    if target.exists():
        return load_config(target)
    config = AppConfig()
    save_config(config, target)
    return config


def _validate_folders(folders: list[FolderConfig]) -> None:
    seen_ids: set[str] = set()
    seen_paths: set[str] = set()
    for folder in folders:
        folder.validate()
        if folder.folder_id in seen_ids:
            raise ConfigError(f"Папка с folder_id {folder.folder_id} указана дважды.")
        seen_ids.add(folder.folder_id)

        key = folder.path_key()
        if key in seen_paths:
            raise ConfigError(f"Путь {folder.path} указан у двух папок.")
        seen_paths.add(key)


def _validate_plugin_settings(
    settings: Mapping[str, Mapping[str, Any]],
    context: str,
) -> None:
    for plugin_id, values in settings.items():
        if not _PLUGIN_ID_PATTERN.fullmatch(plugin_id):
            raise ConfigError(f"Некорректный идентификатор плагина «{plugin_id}» в {context}.")
        if not isinstance(values, Mapping):
            raise ConfigError(f"Настройки плагина «{plugin_id}» в {context} должны быть объектом.")


def _require_str(data: Mapping[str, object], key: str, context: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"В настройках {context} отсутствует поле «{key}».")
    return value


def _optional_str_list(data: Mapping[str, object], key: str, context: str) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"Поле «{key}» в настройках {context} должно быть списком строк.")
    return list(value)


def _optional_plugin_settings(
    data: Mapping[str, object],
    key: str,
) -> dict[str, dict[str, Any]]:
    value = data.get(key, {})
    if not isinstance(value, Mapping):
        raise ConfigError(f"Поле «{key}» должно быть JSON-объектом.")

    result: dict[str, dict[str, Any]] = {}
    for plugin_id, settings in value.items():
        if not isinstance(plugin_id, str) or not isinstance(settings, Mapping):
            raise ConfigError(f"Настройки плагина в поле «{key}» повреждены.")
        result[plugin_id] = dict(settings)
    return result
