"""Тесты обнаружения и изоляции плагинов (шаг 7)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from core.errors import PluginError
from core.plugin_registry import (
    PLUGINS_ENV_VAR,
    PluginRegistry,
    bundled_plugins_dir,
    default_plugins_dir,
)


def make_plugin(
    root: Path,
    name: str,
    source: str,
    helper: str | None = None,
) -> Path:
    """Создаёт каталог плагина с plugin.py и необязательным helper.py."""
    package = root / name
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "plugin.py").write_text(source, encoding="utf-8")
    if helper is not None:
        (package / "helper.py").write_text(helper, encoding="utf-8")
    return package


GOOD_SOURCE = """
from core.plugin_base import FieldSpec, FolderPlugin

from .helper import TITLE


class Demo(FolderPlugin):
    plugin_id = "demo"
    title = TITLE

    def folder_schema(self):
        return (FieldSpec("world", "Мир"),)


PLUGIN = Demo()
"""


def test_discovers_plugin_with_relative_import(tmp_path: Path) -> None:
    """Плагин загружается как пакет и может импортировать свои модули."""
    make_plugin(tmp_path, "demo", GOOD_SOURCE, 'TITLE = "Демо"\n')

    registry = PluginRegistry(tmp_path)
    registry.discover()

    assert registry.failures == ()
    assert [plugin.plugin_id for plugin in registry.plugins] == ["demo"]
    assert "demo" in registry
    assert registry.get("demo") is not None
    assert registry.require("demo").title == "Демо"


def test_supports_factory(tmp_path: Path) -> None:
    """Вместо PLUGIN можно объявить create_plugin()."""
    source = GOOD_SOURCE.replace(
        "PLUGIN = Demo()",
        "def create_plugin():\n    return Demo()\n",
    )
    make_plugin(tmp_path, "demo", source, 'TITLE = "Демо"\n')

    registry = PluginRegistry(tmp_path)
    registry.discover()

    assert registry.failures == ()
    assert "demo" in registry


def test_broken_plugin_does_not_break_others(tmp_path: Path) -> None:
    """Ошибка импорта одного плагина не мешает загрузить остальные."""
    make_plugin(tmp_path, "a_broken", 'raise RuntimeError("boom")\n')
    make_plugin(tmp_path, "b_good", GOOD_SOURCE, 'TITLE = "Демо"\n')

    registry = PluginRegistry(tmp_path)
    registry.discover()

    assert "demo" in registry
    assert len(registry.failures) == 1
    failure = registry.failures[0]
    assert failure.source == "a_broken"
    assert "boom" in failure.message


def test_duplicate_plugin_id(tmp_path: Path) -> None:
    """Второй плагин с тем же идентификатором не загружается."""
    make_plugin(tmp_path, "a_first", GOOD_SOURCE, 'TITLE = "Первый"\n')
    make_plugin(tmp_path, "b_second", GOOD_SOURCE, 'TITLE = "Второй"\n')

    registry = PluginRegistry(tmp_path)
    registry.discover()

    assert len(registry.plugins) == 1
    assert registry.require("demo").title == "Первый"
    assert len(registry.failures) == 1
    assert registry.failures[0].source == "b_second"


def test_missing_entrypoint(tmp_path: Path) -> None:
    """Без PLUGIN и create_plugin() плагин считается сломанным."""
    make_plugin(tmp_path, "demo", "VALUE = 1\n")

    registry = PluginRegistry(tmp_path)
    registry.discover()

    assert registry.plugins == ()
    assert len(registry.failures) == 1


def test_plugin_object_has_wrong_type(tmp_path: Path) -> None:
    """PLUGIN должен быть экземпляром FolderPlugin."""
    make_plugin(tmp_path, "demo", "PLUGIN = object()\n")

    registry = PluginRegistry(tmp_path)
    registry.discover()

    assert registry.plugins == ()
    assert len(registry.failures) == 1


def test_invalid_contract_is_isolated(tmp_path: Path) -> None:
    """Нарушение контракта фиксируется как ошибка загрузки."""
    source = GOOD_SOURCE.replace('plugin_id = "demo"', 'plugin_id = "Bad"')
    make_plugin(tmp_path, "demo", source, 'TITLE = "Демо"\n')

    registry = PluginRegistry(tmp_path)
    registry.discover()

    assert registry.plugins == ()
    assert len(registry.failures) == 1


def test_missing_plugins_dir(tmp_path: Path) -> None:
    """Отсутствующий каталог плагинов не роняет приложение."""
    registry = PluginRegistry(tmp_path / "missing")
    registry.discover()

    assert registry.plugins == ()
    assert len(registry.failures) == 1


def test_directory_without_entry_file_is_skipped(tmp_path: Path) -> None:
    """Каталог без plugin.py не считается плагином."""
    (tmp_path / "data").mkdir()
    registry = PluginRegistry(tmp_path)
    registry.discover()

    assert registry.plugins == ()
    assert registry.failures == ()


def test_require_missing_plugin(tmp_path: Path) -> None:
    """Запрос незагруженного плагина даёт понятную ошибку."""
    registry = PluginRegistry(tmp_path)
    registry.discover()

    with pytest.raises(PluginError):
        registry.require("missing")


def test_repeated_discovery_has_no_duplicates(tmp_path: Path) -> None:
    """Повторный discover() начинает с чистого состояния."""
    make_plugin(tmp_path, "demo", GOOD_SOURCE, 'TITLE = "Демо"\n')
    registry = PluginRegistry(tmp_path)

    registry.discover()
    registry.discover()

    assert len(registry.plugins) == 1
    assert registry.failures == ()


def test_builtin_minecraft_plugin(project_root: Path) -> None:
    """Встроенный плагин Minecraft загружается и отдаёт свои исключения."""
    registry = PluginRegistry(project_root / "plugins")
    registry.discover()

    assert registry.failures == ()
    plugin = registry.require("minecraft")
    assert "session.lock" in plugin.default_excludes()


def test_plugins_dir_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Переменная окружения задаёт каталог плагинов без пересборки."""
    custom = tmp_path / "custom_plugins"
    custom.mkdir()
    monkeypatch.setenv(PLUGINS_ENV_VAR, str(custom))

    assert default_plugins_dir() == custom.resolve()


def test_plugins_dir_bundled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Без сборки и переменной используется встроенный каталог."""
    monkeypatch.delenv(PLUGINS_ENV_VAR, raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)

    assert default_plugins_dir() == bundled_plugins_dir()


def test_plugins_dir_next_to_executable_when_frozen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """После сборки внешний ``plugins`` рядом с exe имеет приоритет."""
    executable = tmp_path / "SyncMachine.exe"
    external = tmp_path / "plugins"
    external.mkdir()
    monkeypatch.delenv(PLUGINS_ENV_VAR, raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))

    assert default_plugins_dir() == external.resolve()


def test_plugins_dir_bundled_when_frozen_without_external(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без внешнего каталога собранное приложение берёт встроенные плагины."""
    monkeypatch.delenv(PLUGINS_ENV_VAR, raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "SyncMachine.exe"))

    assert default_plugins_dir() == bundled_plugins_dir()


def write_manifest(
    package: Path,
    *,
    plugin_id: str = "demo",
    title: str = "Демо",
    version: str = "1.0.0",
) -> None:
    """Пишет plugin.json рядом с plugin.py."""
    (package / "plugin.json").write_text(
        json.dumps(
            {
                "plugin_id": plugin_id,
                "title": title,
                "version": version,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_source_dir_and_load_from_directory(tmp_path: Path) -> None:
    """Плагин можно загрузить из произвольного каталога."""
    external = make_plugin(tmp_path / "external", "demo", GOOD_SOURCE, 'TITLE = "Демо"\n')
    write_manifest(external)
    registry = PluginRegistry(tmp_path / "plugins")

    plugin = registry.load_from_directory(external)

    assert plugin.plugin_id == "demo"
    assert registry.get("demo") is plugin
    assert registry.source_dir("demo") == external.resolve()
    assert registry.failures == ()


def test_load_from_directory_without_entry(tmp_path: Path) -> None:
    """Каталог без plugin.py не загружается."""
    empty = tmp_path / "empty"
    empty.mkdir()
    registry = PluginRegistry(tmp_path / "plugins")

    with pytest.raises(PluginError):
        registry.load_from_directory(empty)


def test_disable_and_enable_moves_directory(tmp_path: Path) -> None:
    """Отключение переносит каталог в _disabled и возвращает обратно."""
    package = make_plugin(tmp_path, "demo", GOOD_SOURCE, 'TITLE = "Демо"\n')
    write_manifest(package, title="Демо", version="2.1.0")
    registry = PluginRegistry(tmp_path)
    registry.discover()

    registry.set_enabled("demo", False)

    assert registry.get("demo") is None
    assert not package.exists()
    disabled = registry.disabled_plugins()
    assert len(disabled) == 1
    assert disabled[0].plugin_id == "demo"
    assert disabled[0].title == "Демо"
    assert disabled[0].version == "2.1.0"
    assert disabled[0].path == registry.disabled_dir / "demo"

    registry.set_enabled("demo", True)

    assert registry.require("demo").title == "Демо"
    assert registry.disabled_plugins() == ()
    assert (tmp_path / "demo" / "plugin.py").is_file()


def test_set_enabled_unknown_plugin(tmp_path: Path) -> None:
    """Неизвестный плагин нельзя включить или выключить."""
    registry = PluginRegistry(tmp_path)
    registry.discover()

    with pytest.raises(PluginError):
        registry.set_enabled("missing", False)
    with pytest.raises(PluginError):
        registry.set_enabled("missing", True)


def test_remove_plugin_deletes_directory(tmp_path: Path) -> None:
    """Удаление установленного плагина стирает его каталог."""
    package = make_plugin(tmp_path, "demo", GOOD_SOURCE, 'TITLE = "Демо"\n')
    write_manifest(package)
    registry = PluginRegistry(tmp_path)
    registry.discover()

    registry.remove("demo")

    assert not package.exists()
    assert registry.plugins == ()
    assert registry.get("demo") is None


def test_remove_disabled_plugin(tmp_path: Path) -> None:
    """Удаление отключённого плагина стирает каталог в _disabled."""
    package = make_plugin(tmp_path, "demo", GOOD_SOURCE, 'TITLE = "Демо"\n')
    write_manifest(package)
    registry = PluginRegistry(tmp_path)
    registry.discover()
    registry.set_enabled("demo", False)

    registry.remove_disabled("demo")

    assert registry.disabled_plugins() == ()
    assert not (registry.disabled_dir / "demo").exists()


def test_remove_unknown_plugin(tmp_path: Path) -> None:
    """Удаление неизвестного плагина даёт ошибку."""
    registry = PluginRegistry(tmp_path)
    registry.discover()

    with pytest.raises(PluginError):
        registry.remove("missing")
    with pytest.raises(PluginError):
        registry.remove_disabled("missing")


def test_reload_picks_up_new_plugin(tmp_path: Path) -> None:
    """reload() перечитывает каталог после установки нового плагина."""
    registry = PluginRegistry(tmp_path)
    registry.discover()
    assert registry.plugins == ()

    make_plugin(tmp_path, "demo", GOOD_SOURCE, 'TITLE = "Демо"\n')
    registry.reload()

    assert [plugin.plugin_id for plugin in registry.plugins] == ["demo"]


def test_disabled_plugin_without_manifest_uses_dir_name(tmp_path: Path) -> None:
    """Без plugin.json отключённый плагин показывается по имени каталога."""
    package = make_plugin(tmp_path, "demo", GOOD_SOURCE, 'TITLE = "Демо"\n')
    registry = PluginRegistry(tmp_path)
    registry.discover()
    registry.set_enabled("demo", False)

    disabled = registry.disabled_plugins()

    assert len(disabled) == 1
    assert disabled[0].plugin_id == "demo"
    assert disabled[0].title == "demo"
    assert disabled[0].version == ""
    assert package.exists() is False
