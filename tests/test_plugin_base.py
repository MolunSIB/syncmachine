"""Тесты интерфейса плагинов (шаг 7)."""

from __future__ import annotations

import pytest

from core.errors import PluginError
from core.plugin_base import (
    Action,
    Check,
    CheckResult,
    FieldKind,
    FieldSpec,
    FolderPlugin,
    PluginContext,
)


class DemoPlugin(FolderPlugin):
    """Плагин с полным набором полей, проверок и действий."""

    plugin_id = "demo"
    title = "Демо"

    def folder_schema(self) -> tuple[FieldSpec, ...]:
        return (
            FieldSpec("world", "Мир", required=True),
            FieldSpec("port", "Порт", kind=FieldKind.INTEGER, default=25565),
            FieldSpec("enabled", "Включён", kind=FieldKind.BOOLEAN, default=True),
            FieldSpec("data", "Данные", kind=FieldKind.PATH, default="/tmp"),
        )

    def default_excludes(self) -> tuple[str, ...]:
        return ("*.tmp",)

    def register_checks(self) -> tuple[Check, ...]:
        return (Check("port_free", "Порт свободен", lambda context: CheckResult(True)),)

    def register_actions(self) -> tuple[Action, ...]:
        return (Action("start", "Запустить", lambda context: "готово"),)


def test_valid_contract() -> None:
    """Корректный плагин проходит проверку контракта."""
    DemoPlugin().validate_contract()


def test_invalid_plugin_id() -> None:
    """Идентификатор плагина должен быть в нижнем регистре."""
    plugin = DemoPlugin()
    plugin.plugin_id = "Bad"
    with pytest.raises(PluginError):
        plugin.validate_contract()


def test_empty_title() -> None:
    """Название плагина не может быть пустым."""
    plugin = DemoPlugin()
    plugin.title = "  "
    with pytest.raises(PluginError):
        plugin.validate_contract()


def test_duplicate_field() -> None:
    """Одно и то же поле нельзя описать дважды."""

    class DuplicateFieldPlugin(DemoPlugin):
        def folder_schema(self) -> tuple[FieldSpec, ...]:
            return (FieldSpec("world", "Мир"), FieldSpec("world", "Мир снова"))

    with pytest.raises(PluginError):
        DuplicateFieldPlugin().validate_contract()


def test_duplicate_check() -> None:
    """Одну и ту же проверку нельзя объявить дважды."""

    class DuplicateCheckPlugin(DemoPlugin):
        def register_checks(self) -> tuple[Check, ...]:
            return (
                Check("port_free", "Порт свободен", lambda context: CheckResult(True)),
                Check("port_free", "Порт свободен", lambda context: CheckResult(True)),
            )

    with pytest.raises(PluginError):
        DuplicateCheckPlugin().validate_contract()


def test_check_without_runner() -> None:
    """У проверки должна быть функция запуска."""

    class BrokenCheckPlugin(DemoPlugin):
        def register_checks(self) -> tuple[Check, ...]:
            return (Check("port_free", "Порт свободен", None),)  # type: ignore[arg-type]

    with pytest.raises(PluginError):
        BrokenCheckPlugin().validate_contract()


def test_field_spec_validates_key_and_default() -> None:
    """Описание поля проверяет ключ и значение по умолчанию."""
    with pytest.raises(PluginError):
        FieldSpec("Плохой", "Поле").validate()
    with pytest.raises(PluginError):
        FieldSpec("port", "Порт", kind=FieldKind.INTEGER, default="25565").validate()


def test_validate_settings() -> None:
    """Настройки проверяются по схеме плагина."""
    plugin = DemoPlugin()
    plugin.validate_settings({"world": "world", "port": 25565, "enabled": True, "data": "/srv"})

    with pytest.raises(PluginError):
        plugin.validate_settings({"port": 25565})
    with pytest.raises(PluginError):
        plugin.validate_settings({"world": "world", "unknown": 1})
    with pytest.raises(PluginError):
        plugin.validate_settings({"world": "world", "port": "25565"})


def test_meta_roundtrip() -> None:
    """Метаданные по умолчанию сохраняются и читаются как объект."""
    plugin = DemoPlugin()
    meta = plugin.serialize_meta({"world": "world"})
    assert meta == {"world": "world"}
    assert plugin.deserialize_meta(meta) == {"world": "world"}

    with pytest.raises(PluginError):
        plugin.deserialize_meta(["world"])


def test_hooks_accept_context(tmp_path) -> None:
    """Хуки получают контекст папки и ничего не ломают."""
    plugin = DemoPlugin()
    context = PluginContext(folder_id="a" * 32, folder_path=tmp_path)
    plugin.on_folder_added(context)
    plugin.on_folder_removed(context)
