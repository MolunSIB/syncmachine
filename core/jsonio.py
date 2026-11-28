"""Атомарная работа с JSON-файлами приложения.

Запись идёт через временный файл и ``os.replace``: прерванный процесс не
оставляет недописанный конфиг. Ошибки файловой системы и разбора не
переводятся — доменный модуль сам оборачивает их в понятное исключение.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any

PRIVATE_FILE_MODE = 0o600


def read_json(path: Path) -> Any:
    """Читает JSON-файл целиком."""
    return json.loads(path.read_text(encoding="utf-8"))


def write_json_atomic(path: Path, payload: Any, *, private: bool = False) -> Path:
    """Записывает JSON через временный файл и возвращает путь."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        if private and os.name == "posix":
            os.chmod(temporary, PRIVATE_FILE_MODE)
        os.replace(temporary, path)
    except OSError:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise
    return path
