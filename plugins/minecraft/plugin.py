"""Плагин Minecraft Server: поля папки, проверки, действия."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from core.checks import require_checks
from core.errors import PluginError
from core.i18n import tr
from core.plugin_base import (
    Action,
    Check,
    FieldKind,
    FieldSpec,
    FolderPlugin,
    PluginContext,
)

from .checks import build_checks
from .errors import MinecraftError
from .server_process import ServerProcess, build_command, is_port_open
from .server_properties import effective_port
from .settings import (
    DEFAULT_MEMORY_MB,
    DEFAULT_PORT,
    ROLES,
    SHARED_FIELDS,
    is_host,
    validate_settings,
)

MINECRAFT_EXCLUDES: tuple[str, ...] = (
    "session.lock",
    "logs/*",
    "crash-reports/*",
)


class MinecraftPlugin(FolderPlugin):
    """Управление сервером Minecraft в синхронизируемой папке."""

    plugin_id = "minecraft"
    title = "Minecraft Server"

    def __init__(self) -> None:
        self._server = ServerProcess()

    def folder_schema(self) -> Sequence[FieldSpec]:
        """Поля папки: роль, файлы запуска и локальные пути."""
        return (
            FieldSpec(
                "role",
                tr("plugin.minecraft.field.role.title"),
                default="host",
                hint=tr("plugin.minecraft.field.role.hint"),
            ),
            FieldSpec(
                "server_jar",
                tr("plugin.minecraft.field.server_jar.title"),
                default="server.jar",
                hint=tr("plugin.minecraft.field.server_jar.hint"),
            ),
            FieldSpec(
                "start_script",
                tr("plugin.minecraft.field.start_script.title"),
                hint=tr("plugin.minecraft.field.start_script.hint"),
            ),
            FieldSpec(
                "java_path",
                tr("plugin.minecraft.field.java_path.title"),
                kind=FieldKind.PATH,
                hint=tr("plugin.minecraft.field.java_path.hint"),
            ),
            FieldSpec(
                "memory_mb",
                tr("plugin.minecraft.field.memory_mb.title"),
                kind=FieldKind.INTEGER,
                default=DEFAULT_MEMORY_MB,
                hint=tr("plugin.minecraft.field.memory_mb.hint"),
            ),
            FieldSpec(
                "port",
                tr("plugin.minecraft.field.port.title"),
                kind=FieldKind.INTEGER,
                default=DEFAULT_PORT,
                hint=tr("plugin.minecraft.field.port.hint"),
            ),
            FieldSpec(
                "porthole_path",
                tr("plugin.minecraft.field.porthole_path.title"),
                kind=FieldKind.PATH,
                hint=tr("plugin.minecraft.field.porthole_path.hint"),
            ),
        )

    def default_excludes(self) -> tuple[str, ...]:
        """Служебные файлы сервера не участвуют в сравнении манифестов."""
        return MINECRAFT_EXCLUDES

    def register_checks(self) -> Sequence[Check]:
        """Проверки Java, файлов, server.properties и порта."""
        return build_checks()

    def register_actions(self) -> Sequence[Action]:
        """Запуск, остановка и перезапуск сервера."""
        return (
            Action("start", tr("plugin.minecraft.action.start.title"), self._start),
            Action("stop", tr("plugin.minecraft.action.stop.title"), self._stop),
            Action(
                "restart",
                tr("plugin.minecraft.action.restart.title"),
                self._restart,
            ),
        )

    def validate_settings(self, settings: Mapping[str, Any]) -> None:
        """Дополнительно проверяет роль, пути, скрипт, порт и память."""
        super().validate_settings(settings)
        validate_settings(settings)

    def serialize_meta(self, settings: Mapping[str, Any]) -> dict[str, Any]:
        """В общие метаданные уходят только переносимые поля."""
        meta: dict[str, Any] = {}
        for field in SHARED_FIELDS:
            value = settings.get(field)
            if value is None or value == "":
                continue
            meta[field] = value
        return meta

    def deserialize_meta(self, data: object) -> dict[str, Any]:
        """Читает переносимые поля и проверяет их типы."""
        base = super().deserialize_meta(data)
        role = base.get("role", "host")
        if role not in ROLES:
            raise PluginError(tr("plugin.minecraft.error.meta_role", role=role))

        result: dict[str, Any] = {"role": role}
        for field in ("server_jar", "start_script"):
            value = base.get(field)
            if value is None:
                continue
            if not isinstance(value, str) or not value.strip():
                raise PluginError(tr("plugin.minecraft.error.meta_type", field=field))
            result[field] = value.strip()
        for field in ("memory_mb", "port"):
            value = base.get(field)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                raise PluginError(tr("plugin.minecraft.error.meta_type", field=field))
            result[field] = value
        return result

    def _start(self, context: PluginContext) -> str:
        self._require_host(context)
        if self._server.is_running():
            raise MinecraftError(tr("plugin.minecraft.error.already_running"))
        require_checks(self, context)
        command = build_command(context.folder_path, context.folder_settings)
        pid = self._server.start(context.folder_path, command)
        return tr("plugin.minecraft.action.started", pid=pid)

    def _stop(self, context: PluginContext) -> str:
        self._require_host(context)
        if not self._server.is_running():
            port = effective_port(
                context.folder_path,
                context.folder_settings.get("port"),
            )
            if is_port_open(port):
                raise MinecraftError(tr("plugin.minecraft.error.external_server"))
            raise MinecraftError(tr("plugin.minecraft.error.not_running"))
        self._server.stop()
        return tr("plugin.minecraft.action.stopped")

    def _restart(self, context: PluginContext) -> str:
        self._require_host(context)
        if self._server.is_running():
            self._server.stop()
        require_checks(self, context)
        command = build_command(context.folder_path, context.folder_settings)
        pid = self._server.start(context.folder_path, command)
        return tr("plugin.minecraft.action.restarted", pid=pid)

    def _require_host(self, context: PluginContext) -> None:
        if not is_host(context.folder_settings):
            raise MinecraftError(tr("plugin.minecraft.error.not_host"))


PLUGIN = MinecraftPlugin()
