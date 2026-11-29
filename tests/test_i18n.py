"""Тесты локализации сообщений."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from core import i18n
from core.errors import LocalizationError
from core.i18n import tr

CALL_PATTERN = re.compile(r'tr\(\s*f?"([^"]+)"')
PLACEHOLDER_PATTERN = re.compile(r"\{(\w+)\}")


def write_catalog(path: Path, locale: str, messages: dict[str, str]) -> None:
    """Создаёт файл каталога для теста автопоиска."""
    path.write_text(
        json.dumps({"locale": locale, "messages": messages}, ensure_ascii=False),
        encoding="utf-8",
    )


def _catalog(locale: str) -> dict[str, str]:
    data = json.loads((i18n.LOCALES_DIR / f"{locale}.json").read_text(encoding="utf-8"))
    return data["messages"]


def _used_keys(root: Path) -> set[str]:
    keys: set[str] = set()
    sources = [root / "main.py", *sorted((root / "core").rglob("*.py"))]
    sources.extend(sorted((root / "plugins").rglob("*.py")))
    sources.extend(sorted((root / "ui").rglob("*.py")))
    for path in sources:
        for match in CALL_PATTERN.finditer(path.read_text(encoding="utf-8")):
            pattern = match.group(1)
            if "{" not in pattern:
                keys.add(pattern)
                continue
            for kind in ("check", "action"):
                for context in ("folder", "device"):
                    keys.add(pattern.format(kind=kind, context=context))
    return keys


def test_default_locale_is_russian() -> None:
    """Без выбора языка сообщения берутся из русского каталога."""
    assert i18n.get_locale() == "ru"
    assert tr("error.config.label_empty") == "Имя папки не может быть пустым."


def test_english_locale() -> None:
    """После выбора английского языка сообщения переводятся."""
    assert i18n.set_locale("en") == "en"
    assert tr("error.config.label_empty") == "The folder name cannot be empty."
    assert i18n.get_locale() == "en"


def test_locale_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Переменная окружения задаёт язык до первого обращения."""
    monkeypatch.setenv(i18n.LOCALE_ENV_VAR, "en")
    assert i18n.get_locale() == "en"


def test_unknown_environment_locale_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """Неизвестный язык в окружении не ломает приложение."""
    monkeypatch.setenv(i18n.LOCALE_ENV_VAR, "de")
    assert i18n.get_locale() == i18n.DEFAULT_LOCALE


def test_unknown_locale_rejected() -> None:
    """Явный выбор отсутствующего языка — ошибка."""
    with pytest.raises(LocalizationError):
        i18n.set_locale("de")


def test_missing_key_returns_key_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Отсутствующий везде ключ виден в интерфейсе и попадает в лог."""
    assert tr("missing.key") == "missing.key"
    assert any("missing.key" in record.message for record in caplog.records)


def test_parameters_are_substituted() -> None:
    """Именованные параметры подставляются в шаблон."""
    message = tr("error.config.folder_id_invalid", folder_id="abc")
    assert "abc" in message


def test_broken_template_raises() -> None:
    """Пропущенный параметр не должен молча давать пустую строку."""
    with pytest.raises(LocalizationError):
        tr("error.config.folder_id_invalid")


def test_catalogs_have_same_keys() -> None:
    """Русский и английский каталоги описывают один и тот же набор ключей."""
    russian = _catalog("ru")
    english = _catalog("en")
    assert set(russian) == set(english)


def test_catalogs_have_same_placeholders() -> None:
    """Наборы параметров в переводах совпадают."""
    russian = _catalog("ru")
    english = _catalog("en")
    for key in russian:
        assert set(PLACEHOLDER_PATTERN.findall(russian[key])) == set(
            PLACEHOLDER_PATTERN.findall(english[key])
        ), key


def test_all_locales_detected() -> None:
    """Оба поставляемых каталога находятся автоматически."""
    assert i18n.available_locales() == ("en", "ru")


def test_locale_files_are_auto_detected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Новый файл в locales/ становится доступным без правки кода."""
    write_catalog(
        tmp_path / "en.json",
        "en",
        {"locale.name.en": "English", "test.greeting": "Hello"},
    )
    write_catalog(
        tmp_path / "de.json",
        "de",
        {"locale.name.de": "Deutsch", "test.greeting": "Hallo"},
    )
    (tmp_path / "notes.txt").write_text("не каталог", encoding="utf-8")
    (tmp_path / "bad-name!.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(i18n, "LOCALES_DIR", tmp_path)
    i18n.reset()

    assert i18n.available_locales() == ("de", "en")
    assert i18n.set_locale("de") == "de"
    assert tr("test.greeting") == "Hallo"


def test_missing_key_falls_back_to_english(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Недостающий в выбранном языке ключ берётся из английского каталога."""
    write_catalog(
        tmp_path / "en.json",
        "en",
        {"locale.name.en": "English", "test.greeting": "Hello"},
    )
    write_catalog(tmp_path / "de.json", "de", {"locale.name.de": "Deutsch"})

    monkeypatch.setattr(i18n, "LOCALES_DIR", tmp_path)
    i18n.reset()
    i18n.set_locale("de")

    assert tr("test.greeting") == "Hello"


def test_missing_key_in_both_catalogs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Если ключа нет и в английском каталоге, возвращается сам ключ."""
    write_catalog(tmp_path / "en.json", "en", {"locale.name.en": "English"})
    write_catalog(tmp_path / "de.json", "de", {"locale.name.de": "Deutsch"})

    monkeypatch.setattr(i18n, "LOCALES_DIR", tmp_path)
    i18n.reset()
    i18n.set_locale("de")

    assert tr("test.missing") == "test.missing"
    assert any("test.missing" in record.message for record in caplog.records)


def test_locale_name() -> None:
    """Названия языков берутся из каталога."""
    assert i18n.locale_name("ru") == "Русский"
    assert i18n.locale_name("en") == "English"
    assert i18n.locale_name("de") == "de"


def test_declared_locale_must_match_file_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Каталог не должен выдавать себя за другой язык."""
    write_catalog(tmp_path / "en.json", "en", {"locale.name.en": "English"})
    write_catalog(tmp_path / "de.json", "ru", {"locale.name.de": "Deutsch"})

    monkeypatch.setattr(i18n, "LOCALES_DIR", tmp_path)
    i18n.reset()

    with pytest.raises(LocalizationError):
        i18n.set_locale("de")


def test_used_keys_exist(project_root: Path) -> None:
    """Все ключи, на которые ссылается код, есть в русском каталоге."""
    russian = _catalog("ru")
    missing = sorted(_used_keys(project_root) - set(russian))
    assert missing == []
