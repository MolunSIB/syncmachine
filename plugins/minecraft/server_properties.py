"""Чтение ``server.properties`` из папки сервера Minecraft.

Порт берётся из файла, который создаёт сам сервер. Поле ``port`` в настройках
плагина — только запасной вариант, пока файла ещё нет.
"""

from __future__ import annotations

from pathlib import Path

from core.i18n import tr

from .errors import MinecraftError
from .settings import DEFAULT_PORT

SERVER_PROPERTIES_FILE = "server.properties"
PORT_KEY = "server-port"


def read_server_properties(folder_path: Path) -> dict[str, str]:
    """Читает файл свойств; отсутствие файла даёт пустой словарь."""
    path = Path(folder_path) / SERVER_PROPERTIES_FILE
    try:
        content = path.read_text(encoding="utf-8-sig", errors="replace")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise MinecraftError(
            tr("plugin.minecraft.error.properties_read", path=path, error=exc)
        ) from exc

    result: dict[str, str] = {}
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        result[key.strip()] = value.strip()
    return result


def read_server_port(folder_path: Path) -> int | None:
    """Порт из ``server.properties`` или ``None``, если он отсутствует/некорректен."""
    raw = read_server_properties(folder_path).get(PORT_KEY)
    if raw is None:
        return None
    try:
        port = int(raw)
    except ValueError:
        return None
    return port if 1 <= port <= 65535 else None


def effective_port(folder_path: Path, configured: object) -> int:
    """Порт из файла сервера, иначе из настроек, иначе стандартный."""
    from_file = read_server_port(folder_path)
    if from_file is not None:
        return from_file
    if (
        isinstance(configured, int)
        and not isinstance(configured, bool)
        and 1 <= configured <= 65535
    ):
        return configured
    return DEFAULT_PORT
