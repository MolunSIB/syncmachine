"""Платформенные каталоги приложения.

Все данные лежат в одном каталоге: идентификация, конфиг, пиры, логи и
служебная папка ``_syncmeta``. Переменная окружения ``SYNCMACHINE_HOME``
переопределяет каталог — это используют тесты и переносимые сборки.
"""

from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_data_dir

APP_NAME = "SyncMachine"
HOME_ENV_VAR = "SYNCMACHINE_HOME"


def app_home() -> Path:
    """Возвращает каталог данных приложения, ничего не создавая."""
    override = os.environ.get(HOME_ENV_VAR)
    if override:
        return Path(override).expanduser().resolve()
    return Path(user_data_dir(APP_NAME, appauthor=False)).resolve()


def ensure_app_home() -> Path:
    """Создаёт каталог данных при необходимости и возвращает его."""
    home = app_home()
    home.mkdir(parents=True, exist_ok=True)
    return home


def identity_path() -> Path:
    """Путь к файлу идентификации узла."""
    return app_home() / "identity.json"


def config_path() -> Path:
    """Путь к файлу конфигурации приложения."""
    return app_home() / "config.json"


def peer_store_path() -> Path:
    """Путь к хранилищу известных пиров."""
    return app_home() / "peer_store.json"


def logs_dir() -> Path:
    """Каталог логов."""
    return app_home() / "logs"


def cache_dir() -> Path:
    """Каталог локальных кэшей (хеши манифестов и прочее)."""
    return app_home() / "cache"


def manifest_cache_path(folder_id: str) -> Path:
    """Путь к кэшу хешей конкретной папки."""
    return cache_dir() / "manifests" / f"{folder_id}.json"


def app_log_path() -> Path:
    """Путь к основному логу приложения."""
    return logs_dir() / "app.log"


def audit_log_path() -> Path:
    """Путь к журналу решений по доверию."""
    return logs_dir() / "audit.log"


def plugin_trust_path() -> Path:
    """Путь к хранилищу доверия издателей плагинов."""
    return app_home() / "plugin_trust.json"


def syncmeta_dir() -> Path:
    """Путь к служебной папке метаданных, которую синхронизирует Syncthing."""
    return app_home() / "_syncmeta"
