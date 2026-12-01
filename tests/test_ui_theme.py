"""Тесты тем оформления и генерации QSS."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from core.i18n import tr
from ui import theme


def test_theme_order_contains_all_palettes() -> None:
    """В списке выбора есть системная тема и все палитры."""
    assert theme.theme_keys() == theme.THEME_ORDER
    assert theme.SYSTEM_THEME in theme.theme_keys()
    for key in theme.theme_keys():
        if key != theme.SYSTEM_THEME:
            assert key in theme.THEMES


def test_theme_labels_are_localized() -> None:
    """У каждой темы есть название в каталоге локализации."""
    for key in theme.theme_keys():
        label = tr(theme.theme_label_key(key))
        assert label
        assert label != theme.theme_label_key(key)


def test_known_theme_resolves_to_palette() -> None:
    """Известная тема возвращает свою палитру."""
    assert theme.resolve_theme("oled").key == "oled"
    assert theme.resolve_theme("light").dark is False


def test_unknown_theme_falls_back_and_logs(caplog: pytest.LogCaptureFixture) -> None:
    """Неизвестная тема не ломает интерфейс."""
    palette = theme.resolve_theme("missing")
    assert palette.key == theme.DEFAULT_THEME
    assert any("missing" in record.message for record in caplog.records)


def test_system_theme_resolves_without_application() -> None:
    """Системная тема разрешается даже до создания QApplication."""
    app = QApplication.instance()
    if app is not None:
        app.setStyleSheet("")
    palette = theme.resolve_theme(theme.SYSTEM_THEME)
    assert palette.key in {"light", "dark"}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("#AABBCC", "#aabbcc"),
        ("  #123456 ", "#123456"),
        (None, None),
        ("red", None),
        ("#12345", None),
        ("123456", None),
    ],
)
def test_normalize_accent(value: str | None, expected: str | None) -> None:
    """Акцент нормализуется к нижнему регистру или отбрасывается."""
    assert theme.normalize_accent(value) == expected


def test_accent_text_contrast() -> None:
    """На светлом акценте текст тёмный, на тёмном — светлый."""
    assert theme.accent_text_color("#ffffff") == "#111111"
    assert theme.accent_text_color("#000000") == "#ffffff"


def test_stylesheet_contains_palette_and_accent() -> None:
    """QSS собирается для выбранной палитры и акцента."""
    palette = theme.THEMES["dark"]
    stylesheet = theme.build_stylesheet(palette, "#12ab34", colorblind=False)

    assert palette.background in stylesheet
    assert "#12ab34" in stylesheet
    assert "QPushButton#primary" in stylesheet


def test_stylesheet_colorblind_palette() -> None:
    """Режим для дальтоников заменяет цвета успеха и ошибки."""
    palette = theme.THEMES["dark"]
    normal = theme.build_stylesheet(palette)
    colorblind = theme.build_stylesheet(palette, colorblind=True)

    assert palette.success in normal
    assert palette.danger in normal
    assert "#3b82f6" in colorblind
    assert "#f59e0b" in colorblind


def test_stylesheet_built_for_every_palette() -> None:
    """Все палитры дают валидный QSS без пропущенных подстановок."""
    for palette in theme.THEMES.values():
        stylesheet = theme.build_stylesheet(palette)
        assert "$" not in stylesheet
        assert palette.text in stylesheet


def test_status_colors() -> None:
    """Статусы получают разные цвета, включая режим дальтоников."""
    palette = theme.THEMES["dark"]
    assert theme.status_color("error", palette) == palette.danger
    assert theme.status_color("up_to_date", palette) == palette.success
    assert theme.status_color("syncing", palette) == palette.warning
    assert theme.status_color("unknown", palette) == palette.muted
    assert theme.status_color("error", palette, colorblind=True) == "#f59e0b"
    assert theme.status_color("up_to_date", palette, colorblind=True) == "#3b82f6"
