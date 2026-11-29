"""Интерфейс плагинов: поля папки, проверки, действия и метаданные.

Плагин расширяет папку, но не меняет ядро. Ядро передаёт плагину только
контекст папки и настройки, а все игровые правила остаются внутри плагина.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from core.errors import PluginError
from core.i18n import tr

PLUGIN_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
FIELD_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class FieldKind(StrEnum):
    """Тип значения поля настроек."""

    TEXT = "text"
    PATH = "path"
    INTEGER = "integer"
    BOOLEAN = "boolean"


@dataclass(frozen=True)
class FieldSpec:
    """Описание поля настроек, которое плагин добавляет в диалог папки."""

    key: str
    title: str
    kind: FieldKind = FieldKind.TEXT
    required: bool = False
    default: object | None = None
    hint: str = ""

    def validate(self) -> None:
        """Проверяет ключ, название, тип и значение по умолчанию."""
        if not isinstance(self.key, str) or not FIELD_KEY_PATTERN.fullmatch(self.key):
            raise PluginError(tr("error.plugin.field_key_invalid", key=self.key))
        if not isinstance(self.title, str) or not self.title.strip():
            raise PluginError(tr("error.plugin.field_title_empty", key=self.key))
        if not isinstance(self.kind, FieldKind):
            raise PluginError(tr("error.plugin.field_kind_unknown", key=self.key, kind=self.kind))
        if self.hint is not None and not isinstance(self.hint, str):
            raise PluginError(tr("error.plugin.field_hint_invalid", key=self.key))
        if self.default is not None and not _matches_kind(self.default, self.kind):
            raise PluginError(
                tr("error.plugin.field_default_type", title=self.title, kind=self.kind.value)
            )


@dataclass(frozen=True)
class PluginContext:
    """Данные папки, которые ядро передаёт плагину."""

    folder_id: str
    folder_path: Path
    folder_settings: Mapping[str, Any] = field(default_factory=dict)
    app_settings: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CheckResult:
    """Результат одной проверки перед действием."""

    ok: bool
    message: str = ""


@dataclass(frozen=True)
class Check:
    """Проверка состояния папки, специфичная для плагина."""

    check_id: str
    title: str
    run: Callable[[PluginContext], CheckResult]


@dataclass(frozen=True)
class Action:
    """Действие над папкой, специфичное для плагина."""

    action_id: str
    title: str
    run: Callable[[PluginContext], str | None]


class FolderPlugin(ABC):
    """Базовый класс плагина, привязанного к синхронизируемой папке."""

    plugin_id: str = ""
    title: str = ""

    @abstractmethod
    def folder_schema(self) -> Sequence[FieldSpec]:
        """Поля настроек, которые плагин добавляет в диалог папки."""

    def default_excludes(self) -> tuple[str, ...]:
        """Шаблоны файлов, которые плагин просит не включать в манифест."""
        return ()

    def register_checks(self) -> Sequence[Check]:
        """Проверки, доступные для папок с этим плагином."""
        return ()

    def register_actions(self) -> Sequence[Action]:
        """Действия, доступные для папок с этим плагином."""
        return ()

    def validate_settings(self, settings: Mapping[str, Any]) -> None:
        """Проверяет настройки папки по схеме плагина."""
        if not isinstance(settings, Mapping):
            raise PluginError(tr("error.plugin.settings_not_object", title=self.title))

        schema = tuple(self.folder_schema())
        known = {spec.key: spec for spec in schema}
        unknown = sorted(set(settings) - set(known))
        if unknown:
            raise PluginError(
                tr(
                    "error.plugin.settings_unknown_fields",
                    title=self.title,
                    fields=", ".join(unknown),
                )
            )

        for spec in schema:
            if spec.key not in settings:
                if spec.required:
                    raise PluginError(
                        tr(
                            "error.plugin.settings_required_missing",
                            title=self.title,
                            field=spec.title,
                        )
                    )
                continue
            value = settings[spec.key]
            if not _matches_kind(value, spec.kind):
                raise PluginError(
                    tr(
                        "error.plugin.settings_type_invalid",
                        title=self.title,
                        field=spec.title,
                    )
                )

    def serialize_meta(self, settings: Mapping[str, Any]) -> dict[str, Any]:
        """Готовит метаданные папки для записи в ``_syncmeta``."""
        return dict(settings)

    def deserialize_meta(self, data: object) -> dict[str, Any]:
        """Читает метаданные папки из ``_syncmeta``."""
        if not isinstance(data, Mapping):
            raise PluginError(tr("error.plugin.meta_not_object", title=self.title))
        return dict(data)

    def on_folder_added(self, context: PluginContext) -> None:
        """Вызывается после добавления папки в конфигурацию."""
        return None

    def on_folder_removed(self, context: PluginContext) -> None:
        """Вызывается после удаления папки из конфигурации."""
        return None

    def validate_contract(self) -> None:
        """Проверяет, что плагин соблюдает интерфейс ядра."""
        if not isinstance(self.plugin_id, str) or not PLUGIN_ID_PATTERN.fullmatch(self.plugin_id):
            raise PluginError(tr("error.plugin.id_invalid", plugin_id=self.plugin_id))
        if not isinstance(self.title, str) or not self.title.strip():
            raise PluginError(tr("error.plugin.title_empty", plugin_id=self.plugin_id))

        seen_fields: set[str] = set()
        for spec in self.folder_schema():
            if not isinstance(spec, FieldSpec):
                raise PluginError(
                    tr("error.plugin.field_description_invalid", plugin_id=self.plugin_id)
                )
            spec.validate()
            if spec.key in seen_fields:
                raise PluginError(
                    tr("error.plugin.field_duplicate", plugin_id=self.plugin_id, key=spec.key)
                )
            seen_fields.add(spec.key)

        for pattern in self.default_excludes():
            if not isinstance(pattern, str) or not pattern.strip():
                raise PluginError(tr("error.plugin.exclude_invalid", plugin_id=self.plugin_id))

        _validate_entries(self.register_checks(), Check, "check", self.plugin_id)
        _validate_entries(self.register_actions(), Action, "action", self.plugin_id)


def _matches_kind(value: object, kind: FieldKind) -> bool:
    if kind in (FieldKind.TEXT, FieldKind.PATH):
        return isinstance(value, str)
    if kind is FieldKind.INTEGER:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, bool)


def _validate_entries(
    entries: Sequence[Check] | Sequence[Action],
    expected_type: type[Check] | type[Action],
    kind: str,
    plugin_id: str,
) -> None:
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, expected_type):
            raise PluginError(tr(f"error.plugin.{kind}_invalid", plugin_id=plugin_id))
        entry_id = entry.check_id if isinstance(entry, Check) else entry.action_id
        if not FIELD_KEY_PATTERN.fullmatch(entry_id):
            raise PluginError(
                tr(
                    f"error.plugin.{kind}_id_invalid",
                    plugin_id=plugin_id,
                    entry_id=entry_id,
                )
            )
        if not isinstance(entry.title, str) or not entry.title.strip():
            raise PluginError(
                tr(
                    f"error.plugin.{kind}_title_empty",
                    plugin_id=plugin_id,
                    entry_id=entry_id,
                )
            )
        if not callable(entry.run):
            raise PluginError(
                tr(
                    f"error.plugin.{kind}_no_runner",
                    plugin_id=plugin_id,
                    entry_id=entry_id,
                )
            )
        if entry_id in seen:
            raise PluginError(
                tr(
                    f"error.plugin.{kind}_duplicate",
                    plugin_id=plugin_id,
                    entry_id=entry_id,
                )
            )
        seen.add(entry_id)
