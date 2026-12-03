"""Указатель на каталоги данных, плагинов и Syncthing.

Сам указатель лежит в конфигурационном каталоге пользователя и не зависит от
каталога данных: его можно перенести на другой диск, не меняя ярлык. При
запуске приложение применяет пути через переменные окружения, поэтому
остальные модули продолжают работать с ``core.paths``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_config_dir, user_data_dir

from core import paths
from core.errors import BootstrapError
from core.i18n import tr
from core.jsonio import read_json, write_json_atomic
from core.plugin_registry import PLUGINS_ENV_VAR
from core.syncthing_install import syncthing_binary_name

BOOTSTRAP_VERSION = 1
BOOTSTRAP_FILE_NAME = "bootstrap.json"
SYNCTHING_SOURCES = ("embedded", "external", "downloaded")
DEFAULT_SOURCE = "embedded"


@dataclass(frozen=True)
class BootstrapConfig:
    """Выбранные пользователем каталоги и способ установки Syncthing."""

    data_dir: str
    plugins_dir: str
    syncthing_dir: str
    syncthing_source: str = DEFAULT_SOURCE
    version: int = BOOTSTRAP_VERSION

    def validate(self) -> None:
        """Проверяет абсолютные пути и известный источник Syncthing."""
        if self.version != BOOTSTRAP_VERSION:
            raise BootstrapError(
                tr(
                    "error.bootstrap.version_unsupported",
                    version=self.version,
                    expected=BOOTSTRAP_VERSION,
                )
            )
        for field_name in ("data_dir", "plugins_dir", "syncthing_dir"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise BootstrapError(tr("error.bootstrap.field_empty", field=field_name))
            if not os.path.isabs(os.path.expanduser(value)):
                raise BootstrapError(
                    tr("error.bootstrap.path_not_absolute", field=field_name, path=value)
                )
        if self.syncthing_source not in SYNCTHING_SOURCES:
            raise BootstrapError(
                tr(
                    "error.bootstrap.source_unknown",
                    source=self.syncthing_source,
                )
            )

    @property
    def data_path(self) -> Path:
        """Каталог данных приложения."""
        return Path(self.data_dir).expanduser()

    @property
    def plugins_path(self) -> Path:
        """Каталог внешних плагинов."""
        return Path(self.plugins_dir).expanduser()

    @property
    def syncthing_path(self) -> Path:
        """Каталог управляемого Syncthing."""
        return Path(self.syncthing_dir).expanduser()

    @property
    def syncthing_executable(self) -> Path:
        """Путь к управляемому двоичному файлу Syncthing."""
        return self.syncthing_path / syncthing_binary_name()

    def to_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "data_dir": self.data_dir,
            "plugins_dir": self.plugins_dir,
            "syncthing_dir": self.syncthing_dir,
            "syncthing_source": self.syncthing_source,
        }

    @classmethod
    def from_dict(cls, data: object) -> BootstrapConfig:
        """Читает и проверяет JSON-объект указателя."""
        if not isinstance(data, Mapping):
            raise BootstrapError(tr("error.bootstrap.not_object"))
        version = data.get("version")
        if isinstance(version, bool) or not isinstance(version, int):
            raise BootstrapError(tr("error.bootstrap.version_missing"))
        config = cls(
            data_dir=_require_str(data, "data_dir"),
            plugins_dir=_require_str(data, "plugins_dir"),
            syncthing_dir=_require_str(data, "syncthing_dir"),
            syncthing_source=_optional_str(data, "syncthing_source", DEFAULT_SOURCE),
            version=version,
        )
        config.validate()
        return config


def bootstrap_dir() -> Path:
    """Каталог указателя: ``%APPDATA%\\SyncMachine`` на Windows."""
    return Path(user_config_dir(paths.APP_NAME, appauthor=False, roaming=True)).resolve()


def bootstrap_path() -> Path:
    """Полный путь к ``bootstrap.json``."""
    return bootstrap_dir() / BOOTSTRAP_FILE_NAME


def default_bootstrap_config() -> BootstrapConfig:
    """Пути по умолчанию для первого запуска."""
    data = Path(user_data_dir(paths.APP_NAME, appauthor=False)).resolve()
    return BootstrapConfig(
        data_dir=str(data),
        plugins_dir=str(data / "plugins"),
        syncthing_dir=str(data / "syncthing"),
        syncthing_source=DEFAULT_SOURCE,
    )


def load_bootstrap(path: Path | None = None) -> BootstrapConfig | None:
    """Читает указатель; отсутствие файла означает первый запуск."""
    target = Path(path) if path is not None else bootstrap_path()
    if not target.exists():
        return None
    try:
        data = read_json(target)
    except OSError as exc:
        raise BootstrapError(tr("error.bootstrap.read_failed", path=target, error=exc)) from exc
    except ValueError as exc:
        raise BootstrapError(tr("error.bootstrap.invalid", path=target, error=exc)) from exc
    return BootstrapConfig.from_dict(data)


def save_bootstrap(config: BootstrapConfig, path: Path | None = None) -> Path:
    """Атомарно сохраняет указатель каталогов."""
    config.validate()
    target = Path(path) if path is not None else bootstrap_path()
    try:
        return write_json_atomic(target, config.to_dict(), private=True)
    except OSError as exc:
        raise BootstrapError(tr("error.bootstrap.save_failed", path=target, error=exc)) from exc


def apply_bootstrap(config: BootstrapConfig) -> None:
    """Передаёт выбранные каталоги остальным модулям через окружение."""
    config.validate()
    os.environ[paths.HOME_ENV_VAR] = str(config.data_path)
    os.environ[PLUGINS_ENV_VAR] = str(config.plugins_path)


def ensure_directories(config: BootstrapConfig) -> None:
    """Создаёт каталоги данных, плагинов и Syncthing."""
    config.validate()
    for directory in (config.data_path, config.plugins_path, config.syncthing_path):
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise BootstrapError(
                tr("error.bootstrap.create_failed", path=directory, error=exc)
            ) from exc


def is_configured(path: Path | None = None) -> bool:
    """Есть ли уже сохранённый указатель каталогов."""
    return (Path(path) if path is not None else bootstrap_path()).is_file()


def _require_str(data: Mapping[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise BootstrapError(tr("error.bootstrap.field_missing", field=key))
    return value


def _optional_str(data: Mapping[str, object], key: str, default: str) -> str:
    value = data.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise BootstrapError(tr("error.bootstrap.field_invalid", field=key))
    return value


__all__ = [
    "BOOTSTRAP_FILE_NAME",
    "BOOTSTRAP_VERSION",
    "DEFAULT_SOURCE",
    "SYNCTHING_SOURCES",
    "BootstrapConfig",
    "apply_bootstrap",
    "bootstrap_dir",
    "bootstrap_path",
    "default_bootstrap_config",
    "ensure_directories",
    "is_configured",
    "load_bootstrap",
    "save_bootstrap",
]
