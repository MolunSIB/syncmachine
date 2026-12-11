"""Локализация интерфейса: каталоги переводов и подстановка параметров.

Встроенные переводы лежат в ``locales/`` рядом с пакетом и попадают в сборку.
При запуске приложение копирует их в пользовательский каталог ``locales``
внутри каталога данных. Файлы оттуда можно свободно править, а новый язык
добавляется отдельным файлом. Пользовательский каталог имеет приоритет:
его сообщения накладываются поверх встроенных, поэтому новые ключи из
обновлений приложения не теряются.

Имя языка хранится в его собственном файле в поле ``name``. Благодаря этому
список доступных языков собирается автоматически и не требует правок в
переводах других языков.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from core.errors import LocalizationError

DEFAULT_LOCALE = "ru"
FALLBACK_LOCALE = "en"
LOCALE_ENV_VAR = "SYNCMACHINE_LANG"
LOCALES_SUBDIR = "locales"

BUNDLED_LOCALES_DIR = Path(__file__).resolve().parent.parent / "locales"
# Историческое имя: встроенный каталог переводов.
LOCALES_DIR = BUNDLED_LOCALES_DIR

_LOCALE_CODE_PATTERN = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8})?$")
_MESSAGE_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")

logger = logging.getLogger(__name__)
_current_locale: str | None = None
_catalogs: dict[str, _Catalog] = {}
_user_locales_dir: Path | None = None


@dataclass(frozen=True)
class _Catalog:
    """Один каталог перевода: имя языка и сообщения."""

    name: str
    messages: dict[str, str]


def set_user_locales_dir(directory: Path | None) -> None:
    """Задаёт каталог пользовательских переводов.

    ``None`` оставляет только встроенные каталоги. Смена каталога сбрасывает
    кэш, чтобы следующие обращения читали файлы заново.
    """
    global _user_locales_dir
    _user_locales_dir = Path(directory).expanduser() if directory is not None else None
    _catalogs.clear()


def user_locales_dir() -> Path | None:
    """Возвращает настроенный каталог пользовательских переводов."""
    return _user_locales_dir


def active_locales_dir() -> Path:
    """Каталог, который видит пользователь: его переводы или встроенные."""
    return _user_locales_dir if _user_locales_dir is not None else BUNDLED_LOCALES_DIR


def locale_dirs() -> tuple[Path, ...]:
    """Каталоги поиска переводов: пользовательский, затем встроенный."""
    directories: list[Path] = []
    if _user_locales_dir is not None:
        directories.append(_user_locales_dir)
    directories.append(BUNDLED_LOCALES_DIR)
    unique: list[Path] = []
    for directory in directories:
        if directory not in unique:
            unique.append(directory)
    return tuple(unique)


def install_default_catalogs(destination: Path | None = None) -> Path | None:
    """Копирует встроенные переводы в пользовательский каталог.

    Существующие файлы не перезаписываются: правки пользователя важнее.
    Возвращает каталог назначения или ``None``, если он не настроен.
    """
    target = Path(destination).expanduser() if destination is not None else _user_locales_dir
    if target is None:
        return None
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("Cannot create locales directory %s: %s", target, exc)
        return target
    if not BUNDLED_LOCALES_DIR.is_dir():
        return target
    for source in sorted(BUNDLED_LOCALES_DIR.glob("*.json")):
        if not _LOCALE_CODE_PATTERN.fullmatch(source.stem):
            continue
        path = target / source.name
        if path.exists():
            continue
        try:
            shutil.copy2(source, path)
        except OSError as exc:
            logger.warning("Cannot copy locale %s to %s: %s", source, path, exc)
    return target


def available_locales() -> tuple[str, ...]:
    """Возвращает коды всех найденных языков.

    Сканируются пользовательский и встроенный каталоги, поэтому достаточно
    положить новый файл, чтобы язык появился в списке.
    """
    codes: set[str] = set()
    for directory in locale_dirs():
        if not directory.is_dir():
            continue
        for path in directory.glob("*.json"):
            if _LOCALE_CODE_PATTERN.fullmatch(path.stem):
                codes.add(path.stem)
    return tuple(sorted(codes))


def get_locale() -> str:
    """Возвращает текущий язык; при первом обращении выбирает его из окружения."""
    global _current_locale
    if _current_locale is None:
        requested = os.environ.get(LOCALE_ENV_VAR, DEFAULT_LOCALE).strip().lower()
        locales = available_locales()
        if requested in locales:
            _current_locale = requested
        else:
            if requested != DEFAULT_LOCALE:
                logger.warning("Unknown locale %r, falling back to %s", requested, DEFAULT_LOCALE)
            if DEFAULT_LOCALE in locales:
                _current_locale = DEFAULT_LOCALE
            elif locales:
                _current_locale = locales[0]
            else:
                raise LocalizationError(f"Не найдены файлы локализации: {active_locales_dir()}")
    return _current_locale


def set_locale(locale: str) -> str:
    """Переключает язык и загружает его каталог."""
    normalized = locale.strip().lower()
    locales = available_locales()
    if normalized not in locales:
        available = ", ".join(locales) or "нет"
        raise LocalizationError(f"Неизвестный язык: {locale!r}. Доступны: {available}.")
    _load_catalog(normalized)
    global _current_locale
    _current_locale = normalized
    return normalized


def locale_name(locale: str) -> str:
    """Возвращает название языка из поля ``name`` его собственного файла.

    Если файл отсутствует или повреждён, возвращается код языка: список
    доступных языков должен оставаться работоспособным.
    """
    normalized = locale.strip().lower()
    if not _LOCALE_CODE_PATTERN.fullmatch(normalized):
        return locale
    try:
        return _load_catalog(normalized).name
    except LocalizationError:
        return normalized


def tr(key: str, /, **params: object) -> str:
    """Подставляет параметры в сообщение и возвращает строку текущего языка."""
    message = _lookup(key)
    if message is None:
        logger.error("No translation for key %s (locale %s)", key, get_locale())
        return key
    if not params:
        if "{" in message:
            raise LocalizationError(f"В строке <{key}> есть неизвестные параметры.")
        return message
    try:
        return message.format(**params)
    except (KeyError, IndexError, ValueError) as exc:
        raise LocalizationError(f"Ошибка в шаблоне строки <{key}>: {exc}") from exc


def reset() -> None:
    """Сбрасывает выбранный язык и кэш каталогов (используется тестами)."""
    global _current_locale
    _current_locale = None
    _catalogs.clear()


def _lookup(key: str) -> str | None:
    for locale in _fallback_chain():
        message = _load_catalog(locale).messages.get(key)
        if message is not None:
            return message
    return None


def _fallback_chain() -> tuple[str, ...]:
    current = get_locale()
    if current == FALLBACK_LOCALE:
        return (current,)
    return (current, FALLBACK_LOCALE)


def _load_catalog(locale: str) -> _Catalog:
    cached = _catalogs.get(locale)
    if cached is not None:
        return cached

    if not _LOCALE_CODE_PATTERN.fullmatch(locale):
        raise LocalizationError(f"Недопустимый код языка: {locale!r}")

    messages: dict[str, str] = {}
    name: str | None = None
    found = False
    # Сначала встроенный файл, затем пользовательский: он важнее.
    for directory in reversed(locale_dirs()):
        path = directory / f"{locale}.json"
        catalog = _read_catalog(path, locale)
        if catalog is None:
            continue
        found = True
        messages.update(catalog.messages)
        name = catalog.name
    if not found:
        raise LocalizationError(f"Каталог локализации не найден: {locale}")

    result = _Catalog(name=name or locale, messages=messages)
    _catalogs[locale] = result
    return result


def _read_catalog(path: Path, locale: str) -> _Catalog | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise LocalizationError(f"Не удалось прочитать файл локализации {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise LocalizationError(
            f"Файл локализации {path} повреждён: это не корректный JSON."
        ) from exc

    if not isinstance(data, dict):
        raise LocalizationError(f"Файл локализации {path} должен быть JSON-объектом.")
    declared = data.get("locale")
    if declared is not None and declared != locale:
        raise LocalizationError(f"Файл {path} объявляет язык {declared!r} вместо {locale!r}.")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise LocalizationError(f"В файле локализации {path} не задано имя языка в поле name.")
    messages = data.get("messages")
    if not isinstance(messages, dict):
        raise LocalizationError(f"В файле локализации {path} нет объекта messages.")

    catalog: dict[str, str] = {}
    for key, value in messages.items():
        if not isinstance(key, str) or not _MESSAGE_KEY_PATTERN.fullmatch(key):
            raise LocalizationError(f"Недопустимый ключ сообщения в {path}: {key!r}.")
        if not isinstance(value, str) or not value.strip():
            raise LocalizationError(f"Пустое сообщение для ключа <{key}> в {path}.")
        catalog[key] = value

    return _Catalog(name=name.strip(), messages=catalog)
