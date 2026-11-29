"""Локализация пользовательских сообщений.

Код ссылается на ключи вида ``error.config.url_invalid``, а текст берётся
из любого файла ``locales/<lang>.json``. Недостающие ключи ищутся в
английском каталоге. Документация и комментарии остаются на русском:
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
FALLBACK_LOCALE = "en"
LOCALE_ENV_VAR = "SYNCMACHINE_LANG"
LOCALES_DIR = Path(__file__).resolve().parent.parent / "locales"

_LOCALE_CODE_PATTERN = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})?$")
_MESSAGE_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")

logger = logging.getLogger(__name__)
_current_locale: str | None = None
_catalogs: dict[str, dict[str, str]] = {}


def available_locales() -> tuple[str, ...]:
    """Автоматически находит каталоги в ``locales/``."""
    if not LOCALES_DIR.is_dir():
        return ()
    return tuple(
        sorted(
            path.stem
            for path in LOCALES_DIR.glob("*.json")
            if _LOCALE_CODE_PATTERN.fullmatch(path.stem)
        )
    )


def get_locale() -> str:
    """Текущий язык; до первого выбора берётся из окружения."""
    global _current_locale
    if _current_locale is None:
        requested = os.environ.get(LOCALE_ENV_VAR, DEFAULT_LOCALE).strip().lower()
        locales = available_locales()
        if requested in locales:
            _current_locale = requested
        else:
            if requested != DEFAULT_LOCALE:
                logger.warning("Неизвестный язык %r, используется %s", requested, DEFAULT_LOCALE)
            if DEFAULT_LOCALE in locales:
                _current_locale = DEFAULT_LOCALE
            elif locales:
                _current_locale = locales[0]
            else:
                raise LocalizationError(f"Каталоги локализации не найдены: {LOCALES_DIR}")
    return _current_locale


def set_locale(locale: str) -> str:
    """Выбирает язык и заранее проверяет его каталог."""
    normalized = locale.strip().lower()
    locales = available_locales()
    if normalized not in locales:
        available = ", ".join(locales) or "нет"
        raise LocalizationError(f"Неподдерживаемый язык: {locale!r}. Доступны: {available}.")
    _load_catalog(normalized)
    global _current_locale
    _current_locale = normalized
    return normalized


def locale_name(locale: str) -> str:
    """Название языка для списка выбора; неизвестный код возвращается как есть."""
    message = _lookup(f"locale.name.{locale}")
    return message if message is not None else locale


def tr(key: str, /, **params: object) -> str:
    """Возвращает сообщение по ключу и подставляет именованные параметры."""
    message = _lookup(key)
    if message is None:
        logger.error("Нет перевода для ключа %s (язык %s)", key, get_locale())
        return key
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


def _lookup(key: str) -> str | None:
    for locale in _fallback_chain():
        message = _load_catalog(locale).get(key)
        if message is not None:
            return message
    return None


def _fallback_chain() -> tuple[str, ...]:
    current = get_locale()
    if current == FALLBACK_LOCALE:
        return (current,)
    return (current, FALLBACK_LOCALE)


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
    declared = data.get("locale")
    if declared is not None and declared != locale:
        raise LocalizationError(f"Файл {path} объявляет язык {declared!r} вместо {locale!r}.")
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
