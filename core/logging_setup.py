"""Логирование приложения.

События пишутся в ``app.log`` с ротацией, решения по доверию — в ``audit.log``
отдельными JSON-строками. Повторная настройка не создаёт дубликатов обработчиков.
"""

from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from core import paths

AUDIT_LOGGER_NAME = "syncmachine.audit"
LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
MAX_BYTES = 1_000_000
BACKUP_COUNT = 5

_installed: list[tuple[logging.Logger, RotatingFileHandler]] = []


def setup_logging(level: int = logging.INFO, log_dir: Path | None = None) -> Path:
    """Настраивает файловые логи и возвращает каталог логов."""
    directory = Path(log_dir) if log_dir is not None else paths.logs_dir()
    directory.mkdir(parents=True, exist_ok=True)
    shutdown_logging()

    root = logging.getLogger()
    root.setLevel(level)
    _attach(root, directory / "app.log", level, _text_formatter())

    audit = logging.getLogger(AUDIT_LOGGER_NAME)
    audit.setLevel(logging.INFO)
    audit.propagate = False
    _attach(audit, directory / "audit.log", logging.INFO, logging.Formatter("%(message)s"))
    return directory


def shutdown_logging() -> None:
    """Закрывает обработчики, установленные приложением."""
    while _installed:
        logger, handler = _installed.pop()
        logger.removeHandler(handler)
        handler.close()


def log_audit(event: str, **details: object) -> None:
    """Пишет решение в audit.log одной JSON-строкой."""
    payload = {"event": event, **details}
    logging.getLogger(AUDIT_LOGGER_NAME).info(
        json.dumps(payload, ensure_ascii=False, sort_keys=True)
    )


def _attach(
    logger: logging.Logger,
    path: Path,
    level: int,
    formatter: logging.Formatter,
) -> None:
    handler = RotatingFileHandler(
        path,
        maxBytes=MAX_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setLevel(level)
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    _installed.append((logger, handler))


def _text_formatter() -> logging.Formatter:
    return logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT)
