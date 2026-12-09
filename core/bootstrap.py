"""Указатель на каталоги данных, плагинов и Syncthing.

Сам указатель лежит в конфигурационном каталоге пользователя и не зависит от
каталога данных: его можно перенести на другой диск, не меняя ярлык. При
запуске приложение применяет пути через переменные окружения, поэтому
остальные модули продолжают работать с ``core.paths``.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from platformdirs import user_config_dir, user_data_dir

from core import paths
from core.errors import BootstrapError, SyncthingInstallError
from core.i18n import tr
from core.jsonio import read_json, write_json_atomic
from core.plugin_registry import PLUGINS_ENV_VAR
from core.syncthing_install import install_bundled_syncthing, syncthing_binary_name

BOOTSTRAP_VERSION = 1
BOOTSTRAP_FILE_NAME = "bootstrap.json"
PORTABLE_DIR_NAME = "SyncMachineData"
RECOVERY_FILES = ("identity.json", "config.json", "peer_store.json", "plugin_trust.json")
SYNCTHING_SOURCES = ("embedded", "external", "downloaded")
DEFAULT_SOURCE = "embedded"


@dataclass(frozen=True)
class BootstrapConfig:
    """Выбранные пользователем каталоги и способ установки Syncthing.

    ``base_dir`` не записывается в файл: он нужен только для переносимого
    режима, где пути хранятся относительными и вычисляются от каталога
    самого ``bootstrap.json``. Благодаря этому буква диска может меняться.
    """

    data_dir: str
    plugins_dir: str
    syncthing_dir: str
    syncthing_source: str = DEFAULT_SOURCE
    version: int = BOOTSTRAP_VERSION
    base_dir: Path | None = field(default=None, compare=False, repr=False)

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
            if self.base_dir is None and not os.path.isabs(os.path.expanduser(value)):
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

    def _resolve(self, value: str) -> Path:
        """Разрешает путь относительно ``base_dir`` в переносимом режиме."""
        path = Path(value).expanduser()
        if not path.is_absolute() and self.base_dir is not None:
            path = self.base_dir / path
        return path

    @property
    def is_portable(self) -> bool:
        """Хранится ли указатель рядом с программой и использует относительные пути."""
        return self.base_dir is not None

    @property
    def data_path(self) -> Path:
        """Каталог данных приложения."""
        return self._resolve(self.data_dir)

    @property
    def plugins_path(self) -> Path:
        """Каталог внешних плагинов."""
        return self._resolve(self.plugins_dir)

    @property
    def syncthing_path(self) -> Path:
        """Каталог управляемого Syncthing."""
        return self._resolve(self.syncthing_dir)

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
    def from_dict(cls, data: object, *, base_dir: Path | None = None) -> BootstrapConfig:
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
            base_dir=Path(base_dir) if base_dir is not None else None,
        )
        config.validate()
        return config


def bootstrap_dir() -> Path:
    """Каталог указателя: ``%APPDATA%\\SyncMachine`` на Windows."""
    return Path(user_config_dir(paths.APP_NAME, appauthor=False, roaming=True)).resolve()


def bootstrap_path() -> Path:
    """Полный путь к ``bootstrap.json`` в профиле пользователя."""
    return bootstrap_dir() / BOOTSTRAP_FILE_NAME


def runtime_dir() -> Path:
    """Каталог, рядом с которым может лежать переносимая папка данных."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def portable_data_dir() -> Path:
    """Каталог переносимого режима рядом с исполняемым файлом."""
    return runtime_dir() / PORTABLE_DIR_NAME


def portable_bootstrap_path() -> Path:
    """Путь к указателю внутри переносимой папки данных."""
    return portable_data_dir() / BOOTSTRAP_FILE_NAME


def active_bootstrap_path() -> Path:
    """Указатель, который приложение использует при запуске.

    Переносимая папка рядом с программой важнее профиля пользователя:
    так одна и та же флешка работает на разных компьютерах.
    """
    portable = portable_bootstrap_path()
    if portable.is_file():
        return portable
    return bootstrap_path()


def default_bootstrap_config() -> BootstrapConfig:
    """Пути по умолчанию для первого запуска."""
    data = Path(user_data_dir(paths.APP_NAME, appauthor=False)).resolve()
    return BootstrapConfig(
        data_dir=str(data),
        plugins_dir=str(data / "plugins"),
        syncthing_dir=str(data / "syncthing"),
        syncthing_source=DEFAULT_SOURCE,
    )


def portable_config(data_dir: Path | None = None) -> BootstrapConfig:
    """Указатель для переносимого режима с относительными путями."""
    root = Path(data_dir).expanduser().resolve() if data_dir is not None else portable_data_dir()
    return BootstrapConfig(
        data_dir=".",
        plugins_dir="plugins",
        syncthing_dir="syncthing",
        syncthing_source=DEFAULT_SOURCE,
        base_dir=root,
    )


def recover_existing_config() -> BootstrapConfig | None:
    """Находит данные без указателя и пересоздаёт файл.

    Если пользователь удалил ``bootstrap.json`` или каталог профиля, но сами
    данные остались, приложение не должно открывать мастер заново.
    """
    candidates = (
        (portable_data_dir(), True),
        (default_bootstrap_config().data_path, False),
    )
    for directory, portable in candidates:
        if not directory.is_dir():
            continue
        if not any((directory / name).is_file() for name in RECOVERY_FILES):
            continue
        config = portable_config(directory) if portable else default_bootstrap_config()
        target = portable_bootstrap_path() if portable else bootstrap_path()
        try:
            save_bootstrap(config, target)
        except BootstrapError:
            continue
        return config
    return None


def load_bootstrap(path: Path | None = None) -> BootstrapConfig | None:
    """Читает указатель; отсутствие файла означает первый запуск."""
    target = Path(path) if path is not None else active_bootstrap_path()
    if not target.exists():
        return None
    try:
        data = read_json(target)
    except OSError as exc:
        raise BootstrapError(tr("error.bootstrap.read_failed", path=target, error=exc)) from exc
    except ValueError as exc:
        raise BootstrapError(tr("error.bootstrap.invalid", path=target, error=exc)) from exc
    base_dir = target.parent if _has_relative_paths(data) else None
    return BootstrapConfig.from_dict(data, base_dir=base_dir)


def save_bootstrap(config: BootstrapConfig, path: Path | None = None) -> Path:
    """Атомарно сохраняет указатель каталогов."""
    config.validate()
    if path is not None:
        target = Path(path)
    elif config.is_portable:
        target = portable_bootstrap_path()
    else:
        target = bootstrap_path()
    try:
        return write_json_atomic(target, config.to_dict(), private=True)
    except OSError as exc:
        raise BootstrapError(tr("error.bootstrap.save_failed", path=target, error=exc)) from exc


def _absolute_config(current: BootstrapConfig, target: Path) -> BootstrapConfig:
    """Собирает обычный указатель на каталог данных с абсолютными путями.

    Каталоги плагинов и Syncthing переносятся вместе с данными, только если
    они лежали внутри старого каталога данных.
    """
    source = current.data_path.resolve()
    plugins = (
        target / "plugins" if current.plugins_path.is_relative_to(source) else current.plugins_path
    )
    syncthing = (
        target / "syncthing"
        if current.syncthing_path.is_relative_to(source)
        else current.syncthing_path
    )
    return BootstrapConfig(
        data_dir=str(target),
        plugins_dir=str(plugins),
        syncthing_dir=str(syncthing),
        syncthing_source=current.syncthing_source,
    )


def relocate_data(
    current: BootstrapConfig,
    target_dir: Path,
    *,
    portable: bool,
    copy: bool = True,
) -> tuple[BootstrapConfig, Path]:
    """Переносит данные в новый каталог и переключает на него указатель.

    Копирование выполняется до записи указателя: при ошибке приложение
    продолжит работать со старым каталогом. Переносимый указатель хранится
    внутри нового каталога и содержит относительные пути.
    """
    source = current.data_path.resolve()
    target = portable_data_dir().resolve() if portable else Path(target_dir).expanduser().resolve()
    if source == target:
        if portable:
            config = portable_config(target)
            path = save_bootstrap(config, portable_bootstrap_path())
        else:
            config = _absolute_config(current, target)
            path = save_bootstrap(config)
            portable_bootstrap_path().unlink(missing_ok=True)
        return config, path
    if target.is_relative_to(source) or source.is_relative_to(target):
        raise BootstrapError(tr("error.bootstrap.path_nested", source=source, target=target))
    try:
        target.mkdir(parents=True, exist_ok=True)
        if copy and source.is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
    except OSError as exc:
        raise BootstrapError(
            tr("error.bootstrap.copy_failed", source=source, target=target, error=exc)
        ) from exc

    if portable:
        config = portable_config(target)
        path = save_bootstrap(config, target / BOOTSTRAP_FILE_NAME)
        portable_bootstrap_path().parent.mkdir(parents=True, exist_ok=True)
    else:
        config = _absolute_config(current, target)
        path = save_bootstrap(config)
        portable_bootstrap_path().unlink(missing_ok=True)
    return config, path


def ensure_managed_syncthing(
    config: BootstrapConfig,
    *,
    bundled: Path | None = None,
) -> Path:
    """Восстанавливает управляемый Syncthing, если каталог данных удалили.

    Встроенная копия есть в поставке, поэтому отсутствие бинарника не должно
    превращаться в ``WinError 2``. Если восстановить нечем, сообщение
    объясняет, что делать дальше.
    """
    config.validate()
    executable = config.syncthing_executable
    if executable.is_file():
        return executable
    try:
        config.syncthing_path.mkdir(parents=True, exist_ok=True)
        return install_bundled_syncthing(config.syncthing_path, bundled=bundled)
    except (SyncthingInstallError, OSError) as exc:
        raise BootstrapError(
            tr(
                "error.bootstrap.syncthing_restore_failed",
                path=executable,
                error=exc,
            )
        ) from exc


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
    return (Path(path) if path is not None else active_bootstrap_path()).is_file()


def _has_relative_paths(data: object) -> bool:
    """Есть ли в указателе относительные пути переносимого режима."""
    if not isinstance(data, Mapping):
        return False
    for key in ("data_dir", "plugins_dir", "syncthing_dir"):
        value = data.get(key)
        if isinstance(value, str) and not os.path.isabs(os.path.expanduser(value)):
            return True
    return False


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
    "PORTABLE_DIR_NAME",
    "RECOVERY_FILES",
    "SYNCTHING_SOURCES",
    "BootstrapConfig",
    "active_bootstrap_path",
    "apply_bootstrap",
    "bootstrap_dir",
    "bootstrap_path",
    "default_bootstrap_config",
    "ensure_directories",
    "ensure_managed_syncthing",
    "is_configured",
    "load_bootstrap",
    "portable_bootstrap_path",
    "portable_config",
    "portable_data_dir",
    "recover_existing_config",
    "relocate_data",
    "runtime_dir",
    "save_bootstrap",
]
