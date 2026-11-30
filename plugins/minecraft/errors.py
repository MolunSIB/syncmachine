"""Ошибки плагина Minecraft."""

from __future__ import annotations

from core.errors import SyncMachineError


class MinecraftError(SyncMachineError):
    """Сервер Minecraft не удалось запустить, остановить или прочитать."""
