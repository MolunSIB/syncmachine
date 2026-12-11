"""Тесты локализации и каталогов переводов."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from core import i18n
from core.errors import LocalizationError
from core.i18n import tr

CALL_PATTERN = re.compile(r'tr\(\s*f?"([^"]+)"')
PLACEHOLDER_PATTERN = re.compile(r"\{(\w+)\}")


def write_catalog(
    path: Path,
    locale: str,
    name: str,
    messages: dict[str, str],
) -> None:
    """Записывает каталог перевода с именем языка и сообщениями."""
    path.write_text(
        json.dumps(
            {"locale": locale, "name": name, "messages": messages},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _catalog(locale: str) -> dict[str, str]:
    data = json.loads((i18n.BUNDLED_LOCALES_DIR / f"{locale}.json").read_text(encoding="utf-8"))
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


@pytest.fixture
def locales_layout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[Path, Path]]:
    """Изолирует встроенный и пользовательский каталоги переводов."""
    bundled = tmp_path / "bundled"
    user = tmp_path / "user"
    bundled.mkdir()
    user.mkdir()
    monkeypatch.setattr(i18n, "BUNDLED_LOCALES_DIR", bundled)
    monkeypatch.setattr(i18n, "LOCALES_DIR", bundled)
    i18n.set_user_locales_dir(user)
    i18n.reset()
    yield bundled, user
    i18n.set_user_locales_dir(None)
    i18n.reset()


def test_default_locale_is_russian() -> None:
    """Встроенный язык по умолчанию — русский."""
    assert i18n.get_locale() == "ru"
    assert tr("error.config.label_empty") == "Имя папки не может быть пустым."


def test_english_locale() -> None:
    """Английский каталог подхватывается как обычный язык."""
    assert i18n.set_locale("en") == "en"
    assert tr("error.config.label_empty") == "The folder name cannot be empty."
    assert i18n.get_locale() == "en"


def test_locale_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Переменная окружения задаёт язык при первом обращении."""
    monkeypatch.setenv(i18n.LOCALE_ENV_VAR, "en")
    assert i18n.get_locale() == "en"


def test_unknown_environment_locale_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """Неизвестный язык из окружения заменяется языком по умолчанию."""
    monkeypatch.setenv(i18n.LOCALE_ENV_VAR, "de")
    assert i18n.get_locale() == i18n.DEFAULT_LOCALE


def test_unknown_locale_rejected() -> None:
    """Выбор несуществующего языка отклоняется."""
    with pytest.raises(LocalizationError):
        i18n.set_locale("de")


def test_missing_key_returns_key_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Отсутствующий ключ возвращается как есть и попадает в лог."""
    assert tr("missing.key") == "missing.key"
    assert any("missing.key" in record.message for record in caplog.records)


def test_parameters_are_substituted() -> None:
    """Параметры шаблона подставляются в сообщение."""
    message = tr("error.config.folder_id_invalid", folder_id="abc")
    assert "abc" in message


def test_broken_template_raises() -> None:
    """Неизвестный параметр в шаблоне считается ошибкой перевода."""
    with pytest.raises(LocalizationError):
        tr("error.config.folder_id_invalid")


def test_catalogs_have_same_keys() -> None:
    """Встроенные русский и английский каталоги содержат одинаковые ключи."""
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
    """Встроенные переводы автоматически попадают в список языков."""
    assert i18n.available_locales() == ("en", "ru")


def test_locale_files_are_auto_detected(locales_layout: tuple[Path, Path]) -> None:
    """Новый файл в пользовательском каталоге сразу виден в списке."""
    _, user = locales_layout
    write_catalog(user / "en.json", "en", "English", {"test.greeting": "Hello"})
    write_catalog(user / "de.json", "de", "Deutsch", {"test.greeting": "Hallo"})
    (user / "notes.txt").write_text("не перевод", encoding="utf-8")
    (user / "bad-name!.json").write_text("{}", encoding="utf-8")

    assert i18n.available_locales() == ("de", "en")
    assert i18n.set_locale("de") == "de"
    assert tr("test.greeting") == "Hallo"


def test_missing_key_falls_back_to_english(
    locales_layout: tuple[Path, Path],
) -> None:
    """Недостающий ключ берётся из английского каталога."""
    _, user = locales_layout
    write_catalog(user / "en.json", "en", "English", {"test.greeting": "Hello"})
    write_catalog(user / "de.json", "de", "Deutsch", {})

    i18n.set_locale("de")

    assert tr("test.greeting") == "Hello"


def test_missing_key_in_both_catalogs(
    locales_layout: tuple[Path, Path],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Если ключа нет нигде, возвращается ключ и пишется ошибка."""
    _, user = locales_layout
    write_catalog(user / "en.json", "en", "English", {})
    write_catalog(user / "de.json", "de", "Deutsch", {})

    i18n.set_locale("de")

    assert tr("test.missing") == "test.missing"
    assert any("test.missing" in record.message for record in caplog.records)


def test_locale_name() -> None:
    """Названия встроенных языков читаются из их собственных файлов."""
    assert i18n.locale_name("ru") == "Русский"
    assert i18n.locale_name("en") == "English"
    assert i18n.locale_name("de") == "de"


def test_locale_name_comes_from_custom_file(
    locales_layout: tuple[Path, Path],
) -> None:
    """Пользовательский язык сам сообщает своё название."""
    _, user = locales_layout
    write_catalog(user / "de.json", "de", "Deutsch", {"test.greeting": "Hallo"})

    assert i18n.locale_name("de") == "Deutsch"
    assert i18n.set_locale("de") == "de"
    assert tr("test.greeting") == "Hallo"


def test_user_catalog_overrides_bundled_messages(
    locales_layout: tuple[Path, Path],
) -> None:
    """Правки пользователя дополняют встроенный каталог, а не заменяют его."""
    bundled, user = locales_layout
    write_catalog(
        bundled / "en.json",
        "en",
        "English",
        {"test.greeting": "Hello", "test.kept": "Built-in"},
    )
    write_catalog(
        user / "en.json",
        "en",
        "English (local)",
        {"test.greeting": "Hi"},
    )

    i18n.set_locale("en")

    assert tr("test.greeting") == "Hi"
    assert tr("test.kept") == "Built-in"
    assert i18n.locale_name("en") == "English (local)"


def test_install_default_catalogs_copies_without_overwrite(
    locales_layout: tuple[Path, Path],
) -> None:
    """Встроенные файлы копируются один раз и не затирают правки."""
    bundled, user = locales_layout
    write_catalog(bundled / "ru.json", "ru", "Русский", {"test.greeting": "Привет"})

    target = i18n.install_default_catalogs()

    assert target == user
    copied = user / "ru.json"
    assert copied.is_file()
    edited = json.loads(copied.read_text(encoding="utf-8"))
    edited["name"] = "Мой русский"
    copied.write_text(json.dumps(edited, ensure_ascii=False), encoding="utf-8")

    i18n.install_default_catalogs()

    assert json.loads(copied.read_text(encoding="utf-8"))["name"] == "Мой русский"


def test_missing_name_is_rejected(locales_layout: tuple[Path, Path]) -> None:
    """Язык без поля name не загружается."""
    _, user = locales_layout
    (user / "de.json").write_text(
        json.dumps({"locale": "de", "messages": {}}),
        encoding="utf-8",
    )

    with pytest.raises(LocalizationError):
        i18n.set_locale("de")


def test_declared_locale_must_match_file_name(
    locales_layout: tuple[Path, Path],
) -> None:
    """Объявленный язык должен совпадать с именем файла."""
    _, user = locales_layout
    write_catalog(user / "en.json", "en", "English", {})
    write_catalog(user / "de.json", "ru", "Deutsch", {})

    with pytest.raises(LocalizationError):
        i18n.set_locale("de")


def test_used_keys_exist(project_root: Path) -> None:
    """Все используемые ключи есть во встроенных переводах."""
    russian = _catalog("ru")
    missing = sorted(_used_keys(project_root) - set(russian))
    assert missing == []
