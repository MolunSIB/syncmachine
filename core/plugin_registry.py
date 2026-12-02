"""Обнаружение, загрузка и изоляция плагинов из каталога ``plugins/``.

Падение одного плагина не должно ломать ядро: ошибка сохраняется рядом
с именем каталога, а остальные плагины продолжают загружаться.
Отключённые плагины лежат в ``plugins/_disabled`` и не попадают в загрузку.
"""

from __future__ import annotations

import hashlib
import importlib.util
import logging
import os
import shutil
import sys
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from core.errors import PluginError
from core.i18n import tr
from core.jsonio import read_json
from core.plugin_base import FolderPlugin

logger = logging.getLogger(__name__)

PLUGIN_ENTRY_FILE = "plugin.py"
PLUGIN_OBJECT_NAME = "PLUGIN"
PLUGIN_FACTORY_NAME = "create_plugin"
PLUGINS_ENV_VAR = "SYNCMACHINE_PLUGINS"
DISABLED_DIR_NAME = "_disabled"
MANIFEST_FILE = "plugin.json"


@dataclass(frozen=True)
class PluginFailure:
    """Плагин, который не удалось загрузить."""

    source: str
    message: str


@dataclass(frozen=True)
class DisabledPlugin:
    """Плагин, выключенный пользователем."""

    plugin_id: str
    title: str
    version: str
    path: Path


class PluginRegistry:
    """Загруженные плагины и ошибки их загрузки."""

    def __init__(self, plugins_dir: Path | None = None) -> None:
        target = plugins_dir if plugins_dir is not None else default_plugins_dir()
        self._dir = Path(target).expanduser().resolve()
        self._plugins: dict[str, FolderPlugin] = {}
        self._plugin_dirs: dict[str, Path] = {}
        self._module_names: list[str] = []
        self._failures: list[PluginFailure] = []

    @property
    def plugins_dir(self) -> Path:
        """Каталог, из которого загружаются плагины."""
        return self._dir

    @property
    def disabled_dir(self) -> Path:
        """Каталог выключенных плагинов."""
        return self._dir / DISABLED_DIR_NAME

    @property
    def plugins(self) -> tuple[FolderPlugin, ...]:
        """Успешно загруженные плагины в порядке обнаружения."""
        return tuple(self._plugins.values())

    @property
    def failures(self) -> tuple[PluginFailure, ...]:
        """Плагины, которые не загрузились, и причины."""
        return tuple(self._failures)

    def discover(self) -> None:
        """Загружает плагины заново, очищая предыдущий результат."""
        self._forget_modules()
        self._plugins.clear()
        self._plugin_dirs.clear()
        self._failures.clear()

        if not self._dir.is_dir():
            self._failures.append(
                PluginFailure(str(self._dir), tr("error.plugin.dir_missing", path=self._dir))
            )
            return

        for plugin_dir in sorted(self._dir.iterdir(), key=lambda path: path.name):
            if not plugin_dir.is_dir() or plugin_dir.name.startswith((".", "_")):
                continue
            entry = plugin_dir / PLUGIN_ENTRY_FILE
            if entry.is_file():
                self._load_one(plugin_dir, entry)

    def reload(self) -> None:
        """Перечитывает каталог плагинов."""
        self.discover()

    def get(self, plugin_id: str) -> FolderPlugin | None:
        """Плагин по идентификатору."""
        return self._plugins.get(plugin_id)

    def __contains__(self, plugin_id: object) -> bool:
        """Проверяет, загружен ли плагин с таким идентификатором."""
        return isinstance(plugin_id, str) and plugin_id in self._plugins

    def require(self, plugin_id: str) -> FolderPlugin:
        """Плагин по идентификатору или ошибка."""
        plugin = self.get(plugin_id)
        if plugin is None:
            raise PluginError(tr("error.plugin.not_found", plugin_id=plugin_id))
        return plugin

    def source_dir(self, plugin_id: str) -> Path | None:
        """Каталог, из которого загружен плагин."""
        return self._plugin_dirs.get(plugin_id)

    def load_from_directory(self, plugin_dir: Path) -> FolderPlugin:
        """Загружает плагин из произвольного каталога и регистрирует его."""
        path = Path(plugin_dir).expanduser().resolve()
        entry = path / PLUGIN_ENTRY_FILE
        if not entry.is_file():
            raise PluginError(tr("error.plugin.load_dir_invalid", path=path))
        plugin = self._load_one(path, entry)
        if plugin is None:
            detail = self._failures[-1].message if self._failures else str(path)
            raise PluginError(detail)
        return plugin

    def set_enabled(self, plugin_id: str, enabled: bool) -> None:
        """Включает или выключает плагин, перемещая его каталог."""
        if enabled:
            self._enable(plugin_id)
        else:
            self._disable(plugin_id)
        self.discover()

    def disabled_plugins(self) -> tuple[DisabledPlugin, ...]:
        """Список выключенных плагинов."""
        if not self.disabled_dir.is_dir():
            return ()

        result: list[DisabledPlugin] = []
        for path in sorted(self.disabled_dir.iterdir(), key=lambda item: item.name):
            if not path.is_dir() or path.name.startswith("."):
                continue
            metadata = _read_manifest_meta(path)
            plugin_id = metadata.get("plugin_id") or path.name
            title = metadata.get("title") or plugin_id
            version = metadata.get("version") or ""
            result.append(
                DisabledPlugin(
                    plugin_id=plugin_id,
                    title=title,
                    version=version,
                    path=path,
                )
            )
        return tuple(result)

    def remove(self, plugin_id: str) -> None:
        """Удаляет каталог загруженного плагина."""
        path = self._plugin_dirs.get(plugin_id)
        if path is None:
            raise PluginError(tr("error.plugin.not_found", plugin_id=plugin_id))
        self._remove_tree(path)
        logger.info(tr("log.plugin.removed", plugin_id=plugin_id))
        self.discover()

    def remove_disabled(self, plugin_id: str) -> None:
        """Удаляет каталог выключенного плагина."""
        path = self._find_disabled(plugin_id)
        if path is None:
            raise PluginError(tr("error.plugin.disabled_missing", plugin_id=plugin_id))
        self._remove_tree(path)
        logger.info(tr("log.plugin.removed", plugin_id=plugin_id))
        self.discover()

    def _enable(self, plugin_id: str) -> None:
        if plugin_id in self._plugins:
            return
        source = self._find_disabled(plugin_id)
        if source is None:
            raise PluginError(tr("error.plugin.disabled_missing", plugin_id=plugin_id))
        target = self._dir / source.name
        if target.exists():
            raise PluginError(tr("error.plugin.dir_exists", path=target))
        self._dir.mkdir(parents=True, exist_ok=True)
        source.rename(target)
        logger.info(tr("log.plugin.enabled", plugin_id=plugin_id))

    def _disable(self, plugin_id: str) -> None:
        source = self._plugin_dirs.get(plugin_id)
        if source is None:
            raise PluginError(tr("error.plugin.not_found", plugin_id=plugin_id))
        self.disabled_dir.mkdir(parents=True, exist_ok=True)
        target = self.disabled_dir / source.name
        if target.exists():
            target = self.disabled_dir / f"{source.name}-{uuid.uuid4().hex[:8]}"
        source.rename(target)
        logger.info(tr("log.plugin.disabled", plugin_id=plugin_id))

    def _find_disabled(self, plugin_id: str) -> Path | None:
        if not self.disabled_dir.is_dir():
            return None
        for path in sorted(self.disabled_dir.iterdir(), key=lambda item: item.name):
            if not path.is_dir() or path.name.startswith("."):
                continue
            metadata = _read_manifest_meta(path)
            if metadata.get("plugin_id") == plugin_id or path.name == plugin_id:
                return path
        return None

    def _remove_tree(self, path: Path) -> None:
        try:
            if path.is_symlink():
                path.unlink()
            else:
                shutil.rmtree(path)
        except OSError as exc:
            raise PluginError(tr("error.plugin.remove_failed", path=path, error=exc)) from exc

    def _load_one(self, plugin_dir: Path, entry: Path) -> FolderPlugin | None:
        source = plugin_dir.name
        module: ModuleType | None = None
        try:
            module = _load_module(plugin_dir, entry)
            plugin = _create_plugin(module)
            plugin.validate_contract()
        except Exception as exc:
            if module is not None:
                _forget_module(module.__name__)
            logger.exception(tr("log.plugin.load_failed", source=source))
            self._failures.append(PluginFailure(source, _failure_message(source, exc)))
            return None

        if plugin.plugin_id in self._plugins:
            _forget_module(module.__name__)
            self._failures.append(
                PluginFailure(
                    source,
                    tr("error.plugin.duplicate_id", plugin_id=plugin.plugin_id),
                )
            )
            return None

        self._plugins[plugin.plugin_id] = plugin
        self._plugin_dirs[plugin.plugin_id] = plugin_dir
        self._module_names.append(module.__name__)
        logger.info(tr("log.plugin.loaded", plugin_id=plugin.plugin_id))
        return plugin

    def _forget_modules(self) -> None:
        for name in self._module_names:
            _forget_module(name)
        self._module_names.clear()


def _read_manifest_meta(path: Path) -> dict[str, str]:
    """Читает необязательный plugin.json отключённого плагина."""
    manifest = path / MANIFEST_FILE
    if not manifest.is_file():
        return {}
    try:
        data = read_json(manifest)
    except (OSError, ValueError) as exc:
        logger.warning(tr("error.plugin.manifest_read", path=manifest, error=exc))
        return {}
    if not isinstance(data, Mapping):
        return {}
    result: dict[str, str] = {}
    for key in ("plugin_id", "title", "version"):
        value = data.get(key)
        if isinstance(value, str) and value:
            result[key] = value
    return result


def default_plugins_dir() -> Path:
    """Каталог плагинов: переменная окружения, внешний или встроенный.

    После сборки приложения плагины удобнее держать рядом с исполняемым
    файлом: их можно обновить без пересборки. Если такого каталога нет,
    используется встроенный, упакованный вместе с приложением.
    """
    override = os.environ.get(PLUGINS_ENV_VAR)
    if override:
        return Path(override).expanduser().resolve()

    if getattr(sys, "frozen", False):
        external = Path(sys.executable).resolve().parent / "plugins"
        if external.is_dir():
            return external

    return bundled_plugins_dir()


def bundled_plugins_dir() -> Path:
    """Встроенный каталог плагинов рядом с пакетом ``core``."""
    return Path(__file__).resolve().parent.parent / "plugins"


def _load_module(plugin_dir: Path, entry: Path) -> ModuleType:
    module_name = _module_name(plugin_dir)
    spec = importlib.util.spec_from_file_location(
        module_name,
        entry,
        submodule_search_locations=[str(plugin_dir)],
    )
    if spec is None or spec.loader is None:
        raise PluginError(tr("error.plugin.spec_failed", path=entry))

    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        _forget_module(module_name)
        raise
    return module


def _create_plugin(module: ModuleType) -> FolderPlugin:
    candidate = getattr(module, PLUGIN_OBJECT_NAME, None)
    if candidate is None:
        factory = getattr(module, PLUGIN_FACTORY_NAME, None)
        if not callable(factory):
            raise PluginError(tr("error.plugin.entrypoint_missing"))
        candidate = factory()

    if not isinstance(candidate, FolderPlugin):
        raise PluginError(tr("error.plugin.not_a_plugin"))
    return candidate


def _module_name(plugin_dir: Path) -> str:
    digest = hashlib.sha256(str(plugin_dir).encode("utf-8")).hexdigest()[:12]
    return f"_syncmachine_plugin_{digest}"


def _forget_module(name: str) -> None:
    prefix = f"{name}."
    for key in [key for key in sys.modules if key == name or key.startswith(prefix)]:
        sys.modules.pop(key, None)


def _failure_message(source: str, exc: Exception) -> str:
    detail = str(exc).strip() or exc.__class__.__name__
    return tr("error.plugin.load_failed", source=source, error=detail)


__all__ = [
    "DISABLED_DIR_NAME",
    "DisabledPlugin",
    "PluginFailure",
    "PluginRegistry",
    "bundled_plugins_dir",
    "default_plugins_dir",
]
