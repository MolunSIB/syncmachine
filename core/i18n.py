"""Локализация пользовательских сообщений.

Код ссылается на ключи вида ``error.config.url_invalid``, а текст берётся
из ``locales/<lang>.json``. Документация и комментарии остаются на русском:
они не показываются пользователю.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

from core.errors import LocalizationError

DEFAULT_LOCALE = "ru"
SUPPORTED_LOCALES: tuple[str, ...] = ("ru", "en")
LOCALE_ENV_VAR = "SYNCMACHINE_LANG"
LOCALES_DIR = Path(__file__).resolve().parent.parent / "locales"

_MESSAGE_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")

logger = logging.getLogger(__name__)
_current_locale: str | None = None
_catalogs: dict[str, dict[str, str]] = {}


def available_locales() -> tuple[str, ...]:
    """Языки, для которых есть файл локализации."""
    if not LOCALES_DIR.is_dir():
        return ()
    return tuple(
        locale for locale in SUPPORTED_LOCALES if (LOCALES_DIR / f"{locale}.json").is_file()
    )


def get_locale() -> str:
    """Текущий язык; до первого выбора берётся из окружения."""
    global _current_locale
    if _current_locale is None:
        requested = os.environ.get(LOCALE_ENV_VAR, DEFAULT_LOCALE).strip().lower()
        if requested not in SUPPORTED_LOCALES:
            logger.warning("Неизвестный язык %r, используется %s", requested, DEFAULT_LOCALE)
            requested = DEFAULT_LOCALE
        _current_locale = requested
    return _current_locale


def set_locale(locale: str) -> str:
    """Выбирает язык и заранее проверяет его каталог."""
    normalized = locale.strip().lower()
    if normalized not in SUPPORTED_LOCALES:
        raise LocalizationError(
            f"Неподдерживаемый язык: {locale!r}. Доступны: {', '.join(SUPPORTED_LOCALES)}."
        )
    _load_catalog(normalized)
    global _current_locale
    _current_locale = normalized
    return normalized


def tr(key: str, /, **params: object) -> str:
    """Возвращает сообщение по ключу и подставляет именованные параметры."""
    message = _message(key)
    if not params:
        if "{" in message:
            raise LocalizationError(f"Для сообщения «{key}» не переданы параметры.")
        return message
    try:
        return message.format(**params)
    except (KeyError, IndexError, ValueError) as exc:
        raise LocalizationError(f"Ошибка в шаблоне сообщения «{key}»: {exc}") from exc


def reset() -> None:
    """Сбрасывает выбранный язык и кэш каталогов (используется тестами)."""
    global _current_locale
    _current_locale = None
    _catalogs.clear()


def _message(key: str) -> str:
    locale = get_locale()
    for candidate in dict.fromkeys((locale, DEFAULT_LOCALE)):
        message = _load_catalog(candidate).get(key)
        if message is not None:
            return message
    logger.error("Нет перевода для ключа %s (язык %s)", key, locale)
    return key


def _load_catalog(locale: str) -> dict[str, str]:
    cached = _catalogs.get(locale)
    if cached is not None:
        return cached

    path = LOCALES_DIR / f"{locale}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise LocalizationError(f"Файл локализации не найден: {path}") from exc
    except OSError as exc:
        raise LocalizationError(f"Не удалось прочитать файл локализации {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise LocalizationError(
            f"Файл локализации {path} повреждён: это не корректный JSON."
        ) from exc

    if not isinstance(data, dict):
        raise LocalizationError(f"Файл локализации {path} должен содержать JSON-объект.")
    messages = data.get("messages")
    if not isinstance(messages, dict):
        raise LocalizationError(f"В файле локализации {path} нет объекта messages.")

    catalog: dict[str, str] = {}
    for key, value in messages.items():
        if not isinstance(key, str) or not _MESSAGE_KEY_PATTERN.fullmatch(key):
            raise LocalizationError(f"Некорректный ключ сообщения в {path}: {key!r}.")
        if not isinstance(value, str) or not value.strip():
            raise LocalizationError(f"Пустое сообщение для ключа «{key}» в {path}.")
        catalog[key] = value

    _catalogs[locale] = catalog
    return catalog
