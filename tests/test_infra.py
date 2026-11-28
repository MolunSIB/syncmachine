"""Тесты инфраструктуры: пути, логирование, доменные ошибки (шаг 2)."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from core import paths
from core.errors import IdentityError, SyncMachineError
from core.logging_setup import (
    AUDIT_LOGGER_NAME,
    log_audit,
    setup_logging,
    shutdown_logging,
)


@pytest.fixture(autouse=True)
def _close_handlers() -> Iterator[None]:
    """Закрывает файловые обработчики, чтобы Windows отпустил файлы."""
    yield
    shutdown_logging()


def test_app_home_respects_override(app_home: Path) -> None:
    """Переменная окружения полностью определяет каталог данных."""
    assert paths.app_home() == app_home.resolve()
    assert paths.identity_path() == app_home.resolve() / "identity.json"
    assert paths.config_path() == app_home.resolve() / "config.json"
    assert paths.peer_store_path() == app_home.resolve() / "peer_store.json"
    assert paths.logs_dir() == app_home.resolve() / "logs"
    assert paths.syncmeta_dir() == app_home.resolve() / "_syncmeta"


def test_getters_do_not_touch_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Получение путей не создаёт каталоги."""
    target = tmp_path / "data"
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(target))
    paths.identity_path()
    paths.logs_dir()
    assert not target.exists()


def test_ensure_app_home_creates_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ensure_app_home создаёт каталог и возвращает его."""
    target = tmp_path / "data"
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(target))
    assert paths.ensure_app_home() == target.resolve()
    assert target.is_dir()


def test_default_home_is_absolute(monkeypatch: pytest.MonkeyPatch) -> None:
    """Без override используется платформенный абсолютный путь."""
    monkeypatch.delenv(paths.HOME_ENV_VAR, raising=False)
    assert paths.app_home().is_absolute()


def test_setup_logging_replaces_handlers(tmp_path: Path) -> None:
    """Повторная настройка не дублирует обработчики."""
    setup_logging(log_dir=tmp_path / "first")
    second = setup_logging(log_dir=tmp_path / "second")
    handlers = [
        handler
        for handler in logging.getLogger().handlers
        if isinstance(handler, RotatingFileHandler)
    ]
    assert len(handlers) == 1
    assert Path(handlers[0].baseFilename).resolve() == (second / "app.log").resolve()


def test_app_log_receives_records(tmp_path: Path) -> None:
    """Записи приложения попадают в app.log."""
    log_dir = setup_logging(log_dir=tmp_path / "logs")
    logging.getLogger("core.test").info("проверка записи")
    _flush_handlers()
    assert "проверка записи" in (log_dir / "app.log").read_text(encoding="utf-8")


def test_audit_writes_json_line(tmp_path: Path) -> None:
    """Решение по доверию сохраняется одной JSON-строкой."""
    log_dir = setup_logging(log_dir=tmp_path / "logs")
    log_audit("peer_trusted", login="abc123", decision="allow")
    _flush_handlers()
    line = (log_dir / "audit.log").read_text(encoding="utf-8").strip().splitlines()[-1]
    assert json.loads(line) == {
        "event": "peer_trusted",
        "login": "abc123",
        "decision": "allow",
    }


def test_error_message_is_user_facing() -> None:
    """Исключения хранят готовое сообщение и наследуются от базового."""
    error = IdentityError("Файл идентификации повреждён.")
    assert str(error) == "Файл идентификации повреждён."
    assert isinstance(error, SyncMachineError)


def _flush_handlers() -> None:
    for logger in (logging.getLogger(), logging.getLogger(AUDIT_LOGGER_NAME)):
        for handler in logger.handlers:
            handler.flush()
