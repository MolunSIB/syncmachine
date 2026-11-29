"""Плагин Minecraft Server: поля папки, проверки, действия."""

from __future__ import annotations

from collections.abc import Sequence

from core.plugin_base import FieldSpec, FolderPlugin

MINECRAFT_EXCLUDES: tuple[str, ...] = (
    "session.lock",
    "logs/*",
    "crash-reports/*",
)


class MinecraftPlugin(FolderPlugin):
    """Управление сервером Minecraft в синхронизируемой папке."""

    plugin_id = "minecraft"
    title = "Minecraft Server"

    def folder_schema(self) -> Sequence[FieldSpec]:
        """Поля появятся вместе с проверками и действиями плагина."""
        return ()

    def default_excludes(self) -> tuple[str, ...]:
        """Служебные файлы сервера не участвуют в сравнении манифестов."""
        return MINECRAFT_EXCLUDES


PLUGIN = MinecraftPlugin()
