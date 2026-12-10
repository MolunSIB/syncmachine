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
from enum import StrEnum
from pathlib import Path
from typing import Any

from core import paths
from core.errors import ConfigError
from core.i18n import tr
from core.identity import is_valid_login
from core.jsonio import read_json, write_json_atomic

CONFIG_VERSION = 4
# Версия 1 не знала о режимах папок, версия 2 — о версионировании,
# версия 3 — об уведомлениях синхронизации: при чтении они мигрируют
# в текущую.
SUPPORTED_CONFIG_VERSIONS = (1, 2, 3, CONFIG_VERSION)
DEFAULT_SYNCTHING_URL = "http://127.0.0.1:8384"
DEFAULT_TIMEOUT = 10.0


class FolderMode(StrEnum):
    """Локальный режим синхронизации папки.

    Режим не передаётся другим пирам: на каждом устройстве он выбирается
    отдельно. ``sendreceive`` повторяет прежнее поведение.
    """

    SEND_RECEIVE = "sendreceive"
    SEND_ONLY = "sendonly"
    RECEIVE_ONLY = "receiveonly"


class VersioningMode(StrEnum):
    """Политика хранения предыдущих версий файлов в Syncthing.

    Версионирование локально для каждого устройства: настройка не уходит
    в ``_syncmeta``. ``none`` отключает хранение и повторяет прежнее поведение.
    """

    NONE = "none"
    TRASHCAN = "trashcan"
    SIMPLE = "simple"
    STAGGERED = "staggered"


VERSIONING_KEEP_MIN = 1
VERSIONING_KEEP_MAX = 1000
VERSIONING_MAX_AGE_DAYS_MIN = 1
VERSIONING_MAX_AGE_DAYS_MAX = 3650
VERSIONING_CLEANUP_HOURS_MIN = 1
VERSIONING_CLEANUP_HOURS_MAX = 8760
DEFAULT_VERSIONING_KEEP = 5
DEFAULT_VERSIONING_MAX_AGE_DAYS = 30
DEFAULT_VERSIONING_CLEANUP_HOURS = 24


@dataclass
class VersioningConfig:
    """Параметры хранения предыдущих версий файлов."""

    mode: VersioningMode = VersioningMode.NONE
    keep: int = DEFAULT_VERSIONING_KEEP
    max_age_days: int = DEFAULT_VERSIONING_MAX_AGE_DAYS
    cleanup_interval_hours: int = DEFAULT_VERSIONING_CLEANUP_HOURS

    def validate(self) -> None:
        """Проверяет режим и числовые границы параметров."""
        try:
            self.mode = VersioningMode(self.mode)
        except (TypeError, ValueError) as exc:
            raise ConfigError(tr("error.config.versioning_mode_invalid", mode=self.mode)) from exc

        _validate_int_range(
            self.keep,
            "error.config.versioning_keep_invalid",
            VERSIONING_KEEP_MIN,
            VERSIONING_KEEP_MAX,
        )
        _validate_int_range(
            self.max_age_days,
            "error.config.versioning_max_age_invalid",
            VERSIONING_MAX_AGE_DAYS_MIN,
            VERSIONING_MAX_AGE_DAYS_MAX,
        )
        _validate_int_range(
            self.cleanup_interval_hours,
            "error.config.versioning_cleanup_invalid",
            VERSIONING_CLEANUP_HOURS_MIN,
            VERSIONING_CLEANUP_HOURS_MAX,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": VersioningMode(self.mode).value,
            "keep": self.keep,
            "max_age_days": self.max_age_days,
            "cleanup_interval_hours": self.cleanup_interval_hours,
        }

    @classmethod
    def from_dict(cls, data: object) -> VersioningConfig:
        if not isinstance(data, Mapping):
            raise ConfigError(tr("error.config.versioning_not_object"))

        raw_mode = data.get("mode", VersioningMode.NONE.value)
        if not isinstance(raw_mode, str):
            raise ConfigError(tr("error.config.versioning_mode_invalid", mode=raw_mode))
        try:
            mode = VersioningMode(raw_mode)
        except ValueError as exc:
            raise ConfigError(tr("error.config.versioning_mode_invalid", mode=raw_mode)) from exc

        config = cls(
            mode=mode,
            keep=_versioning_int(
                data,
                "keep",
                DEFAULT_VERSIONING_KEEP,
                "error.config.versioning_keep_invalid",
                VERSIONING_KEEP_MIN,
                VERSIONING_KEEP_MAX,
            ),
            max_age_days=_versioning_int(
                data,
                "max_age_days",
                DEFAULT_VERSIONING_MAX_AGE_DAYS,
                "error.config.versioning_max_age_invalid",
                VERSIONING_MAX_AGE_DAYS_MIN,
                VERSIONING_MAX_AGE_DAYS_MAX,
            ),
            cleanup_interval_hours=_versioning_int(
                data,
                "cleanup_interval_hours",
                DEFAULT_VERSIONING_CLEANUP_HOURS,
                "error.config.versioning_cleanup_invalid",
                VERSIONING_CLEANUP_HOURS_MIN,
                VERSIONING_CLEANUP_HOURS_MAX,
            ),
        )
        config.validate()
        return config


_MANAGED_FOLDER_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
# Syncthing допускает произвольные идентификаторы папок (например,
# ``cpkn4-57ysy``), поэтому принятая извне папка сохраняет свой id.
_FOLDER_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_DEVICE_ID_COMPACT_PATTERN = re.compile(r"^[A-Z2-7]{56}$")
_PLUGIN_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
_LOCALE_PATTERN = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})?$")
_THEME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
_ACCENT_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")
_SECTION_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

DEFAULT_THEME = "system"
DEFAULT_SECTION = "folders"
CLOSE_MODES = ("quit", "tray", "ask")
DEFAULT_CLOSE_MODE = "quit"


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
            raise ConfigError(tr("error.config.url_invalid"))
        if self.timeout <= 0:
            raise ConfigError(tr("error.config.timeout_invalid"))

    def to_dict(self) -> dict[str, object]:
        return {"url": self.url, "api_key": self.api_key, "timeout": self.timeout}

    @classmethod
    def from_dict(cls, data: object) -> SyncthingConfig:
        if not isinstance(data, Mapping):
            raise ConfigError(tr("error.config.syncthing_not_object"))

        url = data.get("url", DEFAULT_SYNCTHING_URL)
        api_key = data.get("api_key", "")
        timeout = data.get("timeout", DEFAULT_TIMEOUT)
        if not isinstance(url, str):
            raise ConfigError(tr("error.config.syncthing_url_not_string"))
        if not isinstance(api_key, str):
            raise ConfigError(tr("error.config.syncthing_api_key_not_string"))
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ConfigError(tr("error.config.syncthing_timeout_not_number"))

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
    mode: FolderMode = FolderMode.SEND_RECEIVE
    versioning: VersioningConfig = field(default_factory=VersioningConfig)
    paused: bool = False
    remote_devices: tuple[str, ...] = ()

    def validate(self) -> None:
        """Проверяет идентификатор, путь, пиров, плагины, режим и версии."""
        if not _FOLDER_ID_PATTERN.fullmatch(self.folder_id):
            raise ConfigError(tr("error.config.folder_id_invalid", folder_id=self.folder_id))
        if not self.label.strip():
            raise ConfigError(tr("error.config.label_empty"))
        if not os.path.isabs(os.path.expanduser(self.path)):
            raise ConfigError(tr("error.config.path_not_absolute", path=self.path))
        try:
            self.mode = FolderMode(self.mode)
        except (TypeError, ValueError) as exc:
            raise ConfigError(tr("error.config.folder_mode_invalid", mode=self.mode)) from exc
        if not isinstance(self.versioning, VersioningConfig):
            raise ConfigError(tr("error.config.versioning_not_object"))
        self.versioning.validate()
        if not isinstance(self.paused, bool):
            raise ConfigError(tr("error.config.paused_not_bool", label=self.label))

        for login in self.peers:
            if not is_valid_login(login):
                raise ConfigError(
                    tr("error.config.peer_login_invalid", login=login, label=self.label)
                )
        if len(set(self.peers)) != len(self.peers):
            raise ConfigError(tr("error.config.peer_duplicate", label=self.label))

        normalized_devices = tuple(
            _normalize_device_id(item, folder_label=self.label) for item in self.remote_devices
        )
        if len(set(normalized_devices)) != len(normalized_devices):
            raise ConfigError(tr("error.config.device_duplicate", label=self.label))
        self.remote_devices = normalized_devices

        for plugin_id in self.plugins:
            if not _PLUGIN_ID_PATTERN.fullmatch(plugin_id):
                raise ConfigError(tr("error.config.plugin_id_invalid", plugin_id=plugin_id))
        if len(set(self.plugins)) != len(self.plugins):
            raise ConfigError(tr("error.config.plugin_duplicate", label=self.label))

        _validate_plugin_settings(
            self.plugin_settings,
            tr("context.folder", label=self.label),
        )

    def is_managed(self) -> bool:
        """Папка создана SyncMachine, а не принята из Syncthing."""
        return bool(_MANAGED_FOLDER_ID_PATTERN.fullmatch(self.folder_id))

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
            "mode": FolderMode(self.mode).value,
            "versioning": self.versioning.to_dict(),
            "paused": self.paused,
            "remote_devices": list(self.remote_devices),
        }

    @classmethod
    def from_dict(cls, data: object) -> FolderConfig:
        if not isinstance(data, Mapping):
            raise ConfigError(tr("error.config.folder_record_corrupt"))

        folder_context = tr("context.folder_generic")
        paused = data.get("paused", False)
        if not isinstance(paused, bool):
            raise ConfigError(tr("error.config.paused_not_bool", label=str(data.get("label", ""))))
        folder = cls(
            folder_id=_require_str(data, "folder_id", folder_context),
            label=_require_str(data, "label", folder_context),
            path=_require_str(data, "path", folder_context),
            peers=tuple(_optional_str_list(data, "peers", folder_context)),
            plugins=tuple(_optional_str_list(data, "plugins", folder_context)),
            plugin_settings=_optional_plugin_settings(data, "plugin_settings"),
            mode=_optional_folder_mode(data),
            versioning=_optional_versioning(data),
            paused=paused,
            remote_devices=tuple(_optional_str_list(data, "remote_devices", folder_context)),
        )
        folder.validate()
        return folder


@dataclass
class AppConfig:
    """Корневая конфигурация приложения."""

    syncthing: SyncthingConfig = field(default_factory=SyncthingConfig)
    syncmeta_dir: str | None = None
    locale: str | None = None
    theme: str = DEFAULT_THEME
    accent: str | None = None
    colorblind: bool = False
    window_geometry: str | None = None
    last_section: str = DEFAULT_SECTION
    allow_unsigned_plugins: bool = False
    sync_notifications: bool = True
    close_mode: str = DEFAULT_CLOSE_MODE
    plugin_settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    folders: list[FolderConfig] = field(default_factory=list)
    version: int = CONFIG_VERSION

    def validate(self) -> None:
        """Проверяет версию, Syncthing, плагины, оформление и папки."""
        if self.version != CONFIG_VERSION:
            raise ConfigError(
                tr(
                    "error.config.version_unsupported",
                    version=self.version,
                    expected=CONFIG_VERSION,
                )
            )
        self.syncthing.validate()
        if self.syncmeta_dir is not None:
            if not isinstance(self.syncmeta_dir, str) or not self.syncmeta_dir.strip():
                raise ConfigError(tr("error.config.syncmeta_dir_empty"))
            if not os.path.isabs(os.path.expanduser(self.syncmeta_dir)):
                raise ConfigError(tr("error.config.syncmeta_dir_not_absolute"))
        if self.locale is not None:
            if not isinstance(self.locale, str) or not _LOCALE_PATTERN.fullmatch(self.locale):
                raise ConfigError(tr("error.config.locale_invalid", locale=self.locale))
        if not isinstance(self.theme, str) or not _THEME_PATTERN.fullmatch(self.theme):
            raise ConfigError(tr("error.config.theme_invalid", theme=self.theme))
        if self.accent is not None and (
            not isinstance(self.accent, str) or not _ACCENT_PATTERN.fullmatch(self.accent)
        ):
            raise ConfigError(tr("error.config.accent_invalid", accent=self.accent))
        if not isinstance(self.colorblind, bool):
            raise ConfigError(tr("error.config.colorblind_not_bool"))
        if self.window_geometry is not None and not isinstance(self.window_geometry, str):
            raise ConfigError(tr("error.config.geometry_not_string"))
        if not isinstance(self.last_section, str) or not _SECTION_PATTERN.fullmatch(
            self.last_section
        ):
            raise ConfigError(tr("error.config.section_invalid", section=self.last_section))
        if not isinstance(self.allow_unsigned_plugins, bool):
            raise ConfigError(tr("error.config.unsigned_not_bool"))
        if not isinstance(self.sync_notifications, bool):
            raise ConfigError(tr("error.config.sync_notifications_not_bool"))
        if self.close_mode not in CLOSE_MODES:
            raise ConfigError(tr("error.config.close_mode_invalid", mode=self.close_mode))
        _validate_plugin_settings(
            self.plugin_settings,
            tr("context.global_settings"),
        )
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
            "locale": self.locale,
            "theme": self.theme,
            "accent": self.accent,
            "colorblind": self.colorblind,
            "window_geometry": self.window_geometry,
            "last_section": self.last_section,
            "allow_unsigned_plugins": self.allow_unsigned_plugins,
            "sync_notifications": self.sync_notifications,
            "close_mode": self.close_mode,
            "plugin_settings": self.plugin_settings,
            "folders": [folder.to_dict() for folder in self.folders],
        }

    @classmethod
    def from_dict(cls, data: object) -> AppConfig:
        if not isinstance(data, Mapping):
            raise ConfigError(tr("error.config.config_not_object"))

        version = data.get("version")
        if isinstance(version, bool) or not isinstance(version, int):
            raise ConfigError(tr("error.config.version_missing"))
        if version not in SUPPORTED_CONFIG_VERSIONS:
            raise ConfigError(
                tr(
                    "error.config.version_unsupported",
                    version=version,
                    expected=CONFIG_VERSION,
                )
            )

        syncmeta_dir = data.get("syncmeta_dir")
        if syncmeta_dir is not None and not isinstance(syncmeta_dir, str):
            raise ConfigError(tr("error.config.syncmeta_dir_not_string"))

        locale = data.get("locale")
        if locale is not None and not isinstance(locale, str):
            raise ConfigError(tr("error.config.locale_not_string"))

        theme = data.get("theme", DEFAULT_THEME)
        if not isinstance(theme, str):
            raise ConfigError(tr("error.config.theme_not_string"))

        accent = data.get("accent")
        if accent is not None and not isinstance(accent, str):
            raise ConfigError(tr("error.config.accent_not_string"))

        colorblind = data.get("colorblind", False)
        if not isinstance(colorblind, bool):
            raise ConfigError(tr("error.config.colorblind_not_bool"))

        window_geometry = data.get("window_geometry")
        if window_geometry is not None and not isinstance(window_geometry, str):
            raise ConfigError(tr("error.config.geometry_not_string"))

        last_section = data.get("last_section", DEFAULT_SECTION)
        if not isinstance(last_section, str):
            raise ConfigError(tr("error.config.section_not_string"))

        allow_unsigned_plugins = data.get("allow_unsigned_plugins", False)
        if not isinstance(allow_unsigned_plugins, bool):
            raise ConfigError(tr("error.config.unsigned_not_bool"))

        sync_notifications = data.get("sync_notifications", True)
        if not isinstance(sync_notifications, bool):
            raise ConfigError(tr("error.config.sync_notifications_not_bool"))

        close_mode = data.get("close_mode", DEFAULT_CLOSE_MODE)
        if not isinstance(close_mode, str):
            raise ConfigError(tr("error.config.close_mode_invalid", mode=close_mode))

        raw_folders = data.get("folders", [])
        if not isinstance(raw_folders, list):
            raise ConfigError(tr("error.config.folders_not_list"))

        config = cls(
            syncthing=SyncthingConfig.from_dict(data.get("syncthing", {})),
            syncmeta_dir=syncmeta_dir,
            locale=locale,
            theme=theme,
            accent=accent,
            colorblind=colorblind,
            window_geometry=window_geometry,
            last_section=last_section,
            allow_unsigned_plugins=allow_unsigned_plugins,
            sync_notifications=sync_notifications,
            close_mode=close_mode,
            plugin_settings=_optional_plugin_settings(data, "plugin_settings"),
            folders=[FolderConfig.from_dict(item) for item in raw_folders],
            # После миграции файл всегда сохраняется в актуальной версии.
            version=CONFIG_VERSION,
        )
        config.validate()
        return config


def load_config(path: Path | None = None) -> AppConfig:
    """Читает config.json."""
    target = path or paths.config_path()
    try:
        data = read_json(target)
    except FileNotFoundError as exc:
        raise ConfigError(tr("error.config.file_not_found", path=target)) from exc
    except OSError as exc:
        raise ConfigError(tr("error.config.file_read", path=target, error=exc)) from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(tr("error.config.json_invalid")) from exc
    return AppConfig.from_dict(data)


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    """Атомарно сохраняет config.json как приватный файл."""
    config.validate()
    target = path or paths.config_path()
    try:
        return write_json_atomic(target, config.to_dict(), private=True)
    except OSError as exc:
        raise ConfigError(tr("error.config.file_save", path=target, error=exc)) from exc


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
            raise ConfigError(tr("error.config.folder_id_duplicate", folder_id=folder.folder_id))
        seen_ids.add(folder.folder_id)

        key = folder.path_key()
        if key in seen_paths:
            raise ConfigError(tr("error.config.path_duplicate", path=folder.path))
        seen_paths.add(key)


def _validate_plugin_settings(
    settings: Mapping[str, Mapping[str, Any]],
    context: str,
) -> None:
    for plugin_id, values in settings.items():
        if not _PLUGIN_ID_PATTERN.fullmatch(plugin_id):
            raise ConfigError(
                tr("error.config.plugin_settings_invalid", plugin_id=plugin_id, context=context)
            )
        if not isinstance(values, Mapping):
            raise ConfigError(
                tr(
                    "error.config.plugin_settings_not_object",
                    plugin_id=plugin_id,
                    context=context,
                )
            )


def _optional_folder_mode(data: Mapping[str, object]) -> FolderMode:
    value = data.get("mode", FolderMode.SEND_RECEIVE.value)
    if not isinstance(value, str):
        raise ConfigError(tr("error.config.folder_mode_invalid", mode=value))
    try:
        return FolderMode(value)
    except ValueError as exc:
        raise ConfigError(tr("error.config.folder_mode_invalid", mode=value)) from exc


def _normalize_device_id(value: str, *, folder_label: str) -> str:
    """Приводит Syncthing device ID к каноническому виду с дефисами."""
    compact = value.strip().replace("-", "").replace(" ", "").upper()
    if not _DEVICE_ID_COMPACT_PATTERN.fullmatch(compact):
        raise ConfigError(tr("error.config.device_id_invalid", device_id=value, label=folder_label))
    return "-".join(compact[index : index + 7] for index in range(0, 56, 7))


def _optional_versioning(data: Mapping[str, object]) -> VersioningConfig:
    value = data.get("versioning", {})
    if not isinstance(value, Mapping):
        raise ConfigError(tr("error.config.versioning_not_object"))
    return VersioningConfig.from_dict(value)


def _versioning_int(
    data: Mapping[str, object],
    key: str,
    default: int,
    error_key: str,
    minimum: int,
    maximum: int,
) -> int:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(tr(error_key, min=minimum, max=maximum))
    return value


def _validate_int_range(value: object, error_key: str, minimum: int, maximum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(tr(error_key, min=minimum, max=maximum))
    if value < minimum or value > maximum:
        raise ConfigError(tr(error_key, min=minimum, max=maximum))


def _require_str(data: Mapping[str, object], key: str, context: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(tr("error.config.field_missing", context=context, key=key))
    return value


def _optional_str_list(data: Mapping[str, object], key: str, context: str) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(tr("error.config.field_str_list", key=key, context=context))
    return list(value)


def _optional_plugin_settings(
    data: Mapping[str, object],
    key: str,
) -> dict[str, dict[str, Any]]:
    value = data.get(key, {})
    if not isinstance(value, Mapping):
        raise ConfigError(tr("error.config.plugin_settings_field_not_object", key=key))

    result: dict[str, dict[str, Any]] = {}
    for plugin_id, settings in value.items():
        if not isinstance(plugin_id, str) or not isinstance(settings, Mapping):
            raise ConfigError(tr("error.config.plugin_settings_corrupt", key=key))
        result[plugin_id] = dict(settings)
    return result
