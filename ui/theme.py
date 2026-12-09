"""Темы оформления и генерация таблицы стилей Qt.

Палитры хранятся отдельно от виджетов: главное окно только выбирает тему,
акцент и режим для дальтоников, а QSS собирается здесь. Системная тема
разрешается в светлую или тёмную по настройке платформы.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from string import Template

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication

from core.i18n import tr

logger = logging.getLogger(__name__)

DEFAULT_THEME = "dark"
SYSTEM_THEME = "system"
_ACCENT_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class ThemePalette:
    """Набор цветов одной темы."""

    key: str
    background: str
    surface: str
    surface_alt: str
    border: str
    text: str
    muted: str
    accent: str
    accent_text: str
    danger: str
    success: str
    warning: str
    selection: str
    dark: bool


THEMES: dict[str, ThemePalette] = {
    "light": ThemePalette(
        key="light",
        background="#f4f5f7",
        surface="#ffffff",
        surface_alt="#eceef2",
        border="#d8dce3",
        text="#1c2026",
        muted="#667085",
        accent="#d97706",
        accent_text="#ffffff",
        danger="#c0392b",
        success="#2e7d32",
        warning="#b7791f",
        selection="#e3e8ef",
        dark=False,
    ),
    "dark": ThemePalette(
        key="dark",
        background="#14161a",
        surface="#1c1f24",
        surface_alt="#22262c",
        border="#2e333b",
        text="#e6e8eb",
        muted="#8b929c",
        accent="#f0a03c",
        accent_text="#1a1205",
        danger="#e05c5c",
        success="#67b36b",
        warning="#d9a441",
        selection="#2b313a",
        dark=True,
    ),
    "oled": ThemePalette(
        key="oled",
        background="#000000",
        surface="#0a0a0a",
        surface_alt="#121212",
        border="#242424",
        text="#f2f2f2",
        muted="#9a9a9a",
        accent="#f0a03c",
        accent_text="#000000",
        danger="#ff5c5c",
        success="#67d17a",
        warning="#e0b050",
        selection="#1c1c1c",
        dark=True,
    ),
    "sand": ThemePalette(
        key="sand",
        background="#f3ead9",
        surface="#fffaf0",
        surface_alt="#e9dfc9",
        border="#d4c5a8",
        text="#3a3226",
        muted="#7a6d5a",
        accent="#b5651d",
        accent_text="#fffaf0",
        danger="#b23b3b",
        success="#4f7a3a",
        warning="#a86b1f",
        selection="#e6d7bc",
        dark=False,
    ),
    "olive": ThemePalette(
        key="olive",
        background="#1e211a",
        surface="#272b22",
        surface_alt="#30362a",
        border="#414a37",
        text="#e7eadf",
        muted="#a1a894",
        accent="#b7c46a",
        accent_text="#1e211a",
        danger="#d46a6a",
        success="#8fbf6a",
        warning="#d6b45c",
        selection="#38402f",
        dark=True,
    ),
    "high_contrast": ThemePalette(
        key="high_contrast",
        background="#000000",
        surface="#000000",
        surface_alt="#1a1a1a",
        border="#ffffff",
        text="#ffffff",
        muted="#d0d0d0",
        accent="#ffff00",
        accent_text="#000000",
        danger="#ff4040",
        success="#00ff7f",
        warning="#ffbf00",
        selection="#333333",
        dark=True,
    ),
}

THEME_ORDER: tuple[str, ...] = (
    SYSTEM_THEME,
    "light",
    "dark",
    "oled",
    "sand",
    "olive",
    "high_contrast",
)

_STYLESHEET = Template(
    """
QWidget {
    background: $background;
    color: $text;
    font-family: "Segoe UI", "Noto Sans", sans-serif;
    font-size: 13px;
}
QMainWindow, QDialog { background: $background; }
QFrame#sidebar {
    background: $surface;
    border-right: 1px solid $border;
}
QLabel#brand { font-size: 20px; font-weight: 700; color: $text; }
QLabel#muted { color: $muted; }
QLabel#hint { color: $muted; font-size: 12px; }
QLabel#pageTitle { font-size: 22px; font-weight: 700; }
QLabel#sectionTitle { font-size: 15px; font-weight: 600; }
QLabel#chip {
    background: $surface_alt;
    border: 1px solid $border;
    border-radius: 10px;
    padding: 3px 10px;
    color: $muted;
}
QLabel#chipAccent {
    background: $selection;
    border: 1px solid $accent;
    border-radius: 10px;
    padding: 3px 10px;
    color: $accent;
}
QLabel#syncOnline { color: $success; font-weight: 600; }
QLabel#syncOffline { color: $danger; font-weight: 600; }
QLabel#syncUnknown { color: $muted; }
QFrame#syncOverview {
    background: $surface_alt;
    border: 1px solid $border;
    border-left: 4px solid $border;
    border-radius: 10px;
}
QFrame#syncOverview[tone="ok"] { border-left-color: $success; }
QFrame#syncOverview[tone="busy"] { border-left-color: $accent; }
QFrame#syncOverview[tone="warning"] { border-left-color: $warning; }
QFrame#syncOverview[tone="error"] { border-left-color: $danger; }
QLabel#syncOverviewTitle { font-size: 14px; font-weight: 700; }
QLabel#syncOverviewDetail { color: $muted; }
QPushButton {
    background: $surface_alt;
    border: 1px solid $border;
    border-radius: 8px;
    padding: 7px 12px;
    color: $text;
}
QPushButton:hover { border-color: $accent; }
QPushButton:pressed { background: $selection; }
QPushButton:disabled { color: $muted; background: $surface; border-color: $border; }
QPushButton#primary {
    background: $accent;
    border: none;
    color: $accent_text;
    font-weight: 600;
}
QPushButton#primary:hover { background: $accent_hover; }
QPushButton#primary:pressed { background: $accent_pressed; }
QPushButton#danger { color: $danger; }
QPushButton#danger:hover { border-color: $danger; }
QPushButton#navButton {
    background: transparent;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 8px;
    padding: 10px 12px;
    text-align: left;
    color: $muted;
}
QPushButton#navButton:hover { background: $surface_alt; color: $text; }
QPushButton#navButton:checked {
    background: $selection;
    border-left: 3px solid $accent;
    color: $accent;
    font-weight: 600;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: $surface;
    border: 1px solid $border;
    border-radius: 8px;
    padding: 6px 9px;
    selection-background-color: $accent;
    selection-color: $accent_text;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border-color: $accent;
}
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background: $surface;
    border: 1px solid $border;
    selection-background-color: $selection;
}
QTableWidget {
    background: $surface;
    alternate-background-color: $surface_alt;
    border: 1px solid $border;
    border-radius: 10px;
    gridline-color: $border;
}
QTableWidget::item { padding: 8px; }
QTableWidget::item:selected { background: $selection; color: $text; }
QHeaderView::section {
    background: $surface_alt;
    color: $muted;
    border: none;
    border-bottom: 1px solid $border;
    padding: 8px;
    font-weight: 600;
}
QListWidget {
    background: $surface;
    border: 1px solid $border;
    border-radius: 8px;
}
QListWidget::item { padding: 6px; }
QListWidget::item:selected { background: $selection; color: $text; }
QGroupBox {
    border: 1px solid $border;
    border-radius: 10px;
    margin-top: 10px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: $muted;
}
QPlainTextEdit {
    background: $surface;
    border: 1px solid $border;
    border-radius: 10px;
    padding: 8px;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
}
QScrollArea { border: none; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical {
    background: $border;
    border-radius: 5px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover { background: $muted; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QFrame#settingsDrawer {
    background: $surface;
    border-left: 1px solid $border;
}
QFrame#notificationBanner {
    background: $surface_alt;
    border: 1px solid $border;
    border-left: 4px solid $accent;
    border-radius: 8px;
}
QFrame#notificationBanner[severity="error"] { border-left: 4px solid $danger; }
QFrame#notificationBanner[severity="warning"] { border-left: 4px solid $warning; }
QFrame#notificationBanner[severity="success"] { border-left: 4px solid $success; }
QLabel#notificationTitle { font-weight: 700; }
QLabel#notificationMessage { color: $muted; }
QPushButton#toastIcon {
    background: transparent;
    border: none;
    color: $muted;
    padding: 0 4px;
    min-width: 18px;
}
QPushButton#toastIcon:hover { color: $text; }
QPushButton#toastAction { padding: 4px 10px; }
QStatusBar {
    background: $surface;
    border-top: 1px solid $border;
    color: $muted;
}
QTabWidget::pane {
    border: 1px solid $border;
    border-radius: 10px;
    background: $surface;
}
QTabBar::tab {
    background: transparent;
    color: $muted;
    padding: 7px 8px;
    border-bottom: 2px solid transparent;
}
QTabBar::tab:selected {
    color: $accent;
    border-bottom: 2px solid $accent;
}
QTabBar::tab:hover { color: $text; }
QToolTip {
    background: $surface_alt;
    color: $text;
    border: 1px solid $border;
    padding: 4px;
}
QMenu { background: $surface; border: 1px solid $border; padding: 4px; }
QMenu::item { padding: 6px 20px; border-radius: 4px; }
QMenu::item:selected { background: $selection; }
QSplitter::handle { background: $border; width: 1px; }
QCheckBox { spacing: 8px; }
"""
)


def theme_keys() -> tuple[str, ...]:
    """Порядок тем в списке выбора."""
    return THEME_ORDER


def theme_label_key(theme: str) -> str:
    """Ключ локализации названия темы."""
    return f"ui.settings.theme.{theme}"


def normalize_accent(value: str | None) -> str | None:
    """Приводит акцент к ``#rrggbb`` или отбрасывает некорректное значение."""
    if value is None:
        return None
    candidate = value.strip()
    if not _ACCENT_PATTERN.fullmatch(candidate):
        return None
    return candidate.lower()


def resolve_theme(name: str) -> ThemePalette:
    """Возвращает палитру; ``system`` выбирает светлую или тёмную."""
    if name == SYSTEM_THEME:
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            hints = app.styleHints()
            if hints is not None and hints.colorScheme() == Qt.ColorScheme.Light:
                return THEMES["light"]
        return THEMES["dark"]
    palette = THEMES.get(name)
    if palette is None:
        logger.warning(tr("log.theme.unknown", theme=name))
        return THEMES[DEFAULT_THEME]
    return palette


def accent_text_color(accent: str) -> str:
    """Контрастный цвет текста для акцентной кнопки."""
    color = QColor(accent)
    return "#111111" if color.lightnessF() > 0.6 else "#ffffff"


def build_stylesheet(
    palette: ThemePalette,
    accent: str | None = None,
    colorblind: bool = False,
) -> str:
    """Собирает QSS для выбранной палитры, акцента и режима дальтоников."""
    accent_color = normalize_accent(accent) or palette.accent
    base = QColor(accent_color)
    success = "#3b82f6" if colorblind else palette.success
    danger = "#f59e0b" if colorblind else palette.danger
    return _STYLESHEET.substitute(
        background=palette.background,
        surface=palette.surface,
        surface_alt=palette.surface_alt,
        border=palette.border,
        text=palette.text,
        muted=palette.muted,
        accent=accent_color,
        accent_hover=base.lighter(115).name(),
        accent_pressed=base.darker(115).name(),
        accent_text=accent_text_color(accent_color),
        danger=danger,
        success=success,
        warning=palette.warning,
        selection=palette.selection,
    )


def status_color(state: str, palette: ThemePalette, colorblind: bool = False) -> str:
    """Цвет текста статуса папки."""
    if state == "error":
        return "#f59e0b" if colorblind else palette.danger
    if state == "up_to_date":
        return "#3b82f6" if colorblind else palette.success
    if state in {"syncing", "out_of_sync"}:
        return palette.warning
    return palette.muted


__all__ = [
    "DEFAULT_THEME",
    "SYSTEM_THEME",
    "THEMES",
    "ThemePalette",
    "accent_text_color",
    "build_stylesheet",
    "normalize_accent",
    "resolve_theme",
    "status_color",
    "theme_keys",
    "theme_label_key",
]
