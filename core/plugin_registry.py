"""Обнаружение, загрузка и изоляция плагинов из каталога ``plugins/``.

Падение одного плагина не должно ломать ядро: ошибка сохраняется рядом
с именем каталога, а остальные плагины продолжают загружаться.
"""

from __future__ import annotations

import hashlib
import importlib.util
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from core.errors import PluginError
from core.i18n import tr
from core.plugin_base import FolderPlugin

logger = logging.getLogger(__name__)

PLUGIN_ENTRY_FILE = "plugin.py"
PLUGIN_OBJECT_NAME = "PLUGIN"
PLUGIN_FACTORY_NAME = "create_plugin"
PLUGINS_ENV_VAR = "SYNCMACHINE_PLUGINS"


@dataclass(frozen=True)
class PluginFailure:
    """Плагин, который не удалось загрузить."""

    source: str
    message: str


class PluginRegistry:
    """Загруженные плагины и ошибки их загрузки."""

    def __init__(self, plugins_dir: Path | None = None) -> None:
        target = plugins_dir if plugins_dir is not None else default_plugins_dir()
        self._dir = Path(target).expanduser().resolve()
        self._plugins: dict[str, FolderPlugin] = {}
        self._failures: list[PluginFailure] = []

    @property
    def plugins_dir(self) -> Path:
        """Каталог, из которого загружаются плагины."""
        return self._dir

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
        self._plugins.clear()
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

    def get(self, plugin_id: str) -> FolderPlugin | None:
        """Плагин по идентификатору."""
        return self._plugins.get(plugin_id)

    def require(self, plugin_id: str) -> FolderPlugin:
        """Плагин по идентификатору или ошибка."""
        plugin = self.get(plugin_id)
        if plugin is None:
            raise PluginError(tr("error.plugin.not_found", plugin_id=plugin_id))
        return plugin

    def __contains__(self, plugin_id: object) -> bool:
        return isinstance(plugin_id, str) and plugin_id in self._plugins

    def _load_one(self, plugin_dir: Path, entry: Path) -> None:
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
            return

        if plugin.plugin_id in self._plugins:
            _forget_module(module.__name__)
            self._failures.append(
                PluginFailure(
                    source,
                    tr("error.plugin.duplicate_id", plugin_id=plugin.plugin_id),
                )
            )
            return

        self._plugins[plugin.plugin_id] = plugin
        logger.info(tr("log.plugin.loaded", plugin_id=plugin.plugin_id))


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
