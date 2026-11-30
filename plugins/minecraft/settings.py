"""Общие правила настроек плагина Minecraft.

Локальные пути (Java, Porthole) остаются на машине, а относительные имена
jar-файла и скрипта запуска можно передавать другим пирам через ``_syncmeta``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core.errors import PluginError
from core.i18n import tr

ROLES: tuple[str, ...] = ("host", "receiver")
SCRIPT_SUFFIXES: tuple[str, ...] = (".bat", ".cmd", ".sh")
SHARED_FIELDS: tuple[str, ...] = (
    "role",
    "server_jar",
    "start_script",
    "memory_mb",
    "port",
)
DEFAULT_PORT = 25565
DEFAULT_MEMORY_MB = 1024


def text(value: object) -> str:
    """Строковое значение настройки без пробелов по краям."""
    return value.strip() if isinstance(value, str) else ""


def is_host(settings: Mapping[str, Any]) -> bool:
    """Папка управляет сервером, а не только принимает мир."""
    return settings.get("role", "host") == "host"


def ensure_relative(field: str, value: str) -> Path:
    """Проверяет, что путь относительный и не выходит из папки.

    ``Path.is_absolute`` на Windows не считает абсолютным путь вида
    ``/server.jar``, поэтому дополнительно отсекаются ведущие слэши и диск.
    """
    path = Path(value)
    if (
        not value
        or path == Path(".")
        or path.is_absolute()
        or path.drive
        or value.startswith(("/", "\\"))
        or ".." in path.parts
    ):
        raise PluginError(tr("plugin.minecraft.error.relative_path", field=field, path=value))
    return path


def validate_settings(settings: Mapping[str, Any]) -> None:
    """Проверяет роль, пути, скрипт, порт и память."""
    role = settings.get("role", "host")
    if role not in ROLES:
        raise PluginError(tr("plugin.minecraft.error.role_invalid", role=role))

    for field in ("server_jar", "start_script"):
        value = text(settings.get(field))
        if value:
            ensure_relative(field, value)

    script = text(settings.get("start_script"))
    if script and Path(script).suffix.lower() not in SCRIPT_SUFFIXES:
        raise PluginError(tr("plugin.minecraft.error.script_type", path=script))

    port = settings.get("port")
    if port is not None and (
        isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535
    ):
        raise PluginError(tr("plugin.minecraft.error.port_range", port=port))

    memory = settings.get("memory_mb")
    if memory is not None and (
        isinstance(memory, bool) or not isinstance(memory, int) or memory <= 0
    ):
        raise PluginError(tr("plugin.minecraft.error.memory_range", memory=memory))
