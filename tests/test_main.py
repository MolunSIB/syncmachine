"""Тесты точки входа и согласования при старте (шаг 14)."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

import main as main_module
from core.config import AppConfig, save_config
from core.errors import ConfigError
from core.i18n import get_locale, tr
from main import AppContext, build_app, run
from ui.main_window import MainWindow

PLUGIN_SOURCE = """
def broken():
    raise RuntimeError("boom")

broken()
"""


def make_plugins_dir(tmp_path: Path) -> Path:
    """Пустой существующий каталог плагинов без ошибки обнаружения."""
    directory = tmp_path / "plugins"
    directory.mkdir()
    return directory


def test_build_app_creates_identity_and_config(
    qapp: object,
    app_home: Path,
    tmp_path: Path,
) -> None:
    """Первый запуск создаёт identity.json и config.json."""
    context = build_app(qapp, plugins_dir=make_plugins_dir(tmp_path))  # type: ignore[arg-type]
    try:
        assert (app_home / "identity.json").is_file()
        assert (app_home / "config.json").is_file()
        assert isinstance(context.window, MainWindow)
        assert context.plugins == ()
        assert context.plugin_failures == ()
    finally:
        context.window.close()


def test_build_app_uses_configured_locale(
    qapp: object,
    app_home: Path,
    tmp_path: Path,
) -> None:
    """Язык из конфигурации применяется при сборке."""
    save_config(AppConfig(locale="en"), app_home / "config.json")

    context = build_app(qapp, plugins_dir=make_plugins_dir(tmp_path))  # type: ignore[arg-type]
    try:
        assert get_locale() == "en"
        assert tr("ui.main.folders") == "Folders"
    finally:
        context.window.close()


def test_environment_locale_wins(
    qapp: object,
    app_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SYNCMACHINE_LANG переопределяет язык из конфигурации."""
    save_config(AppConfig(locale="en"), app_home / "config.json")
    monkeypatch.setenv("SYNCMACHINE_LANG", "ru")

    context = build_app(qapp, plugins_dir=make_plugins_dir(tmp_path))  # type: ignore[arg-type]
    try:
        assert get_locale() == "ru"
    finally:
        context.window.close()


def test_unknown_locale_falls_back(
    qapp: object,
    app_home: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Неизвестный язык заменяется языком по умолчанию с предупреждением."""
    save_config(AppConfig(locale="zz"), app_home / "config.json")
    caplog.set_level(logging.WARNING)

    context = build_app(qapp, plugins_dir=make_plugins_dir(tmp_path))  # type: ignore[arg-type]
    try:
        assert get_locale() == "ru"
        assert "zz" in caplog.text
    finally:
        context.window.close()


def test_broken_config_stops_build(
    qapp: object,
    app_home: Path,
    tmp_path: Path,
) -> None:
    """Повреждённый конфиг не маскируется и поднимается наверх."""
    (app_home / "config.json").write_text("{ broken", encoding="utf-8")

    with pytest.raises(ConfigError):
        build_app(qapp, plugins_dir=make_plugins_dir(tmp_path))  # type: ignore[arg-type]


def test_build_app_honors_syncmeta_dir(
    qapp: object,
    app_home: Path,
    tmp_path: Path,
) -> None:
    """Каталог _syncmeta из конфигурации доходит до сервиса папок."""
    meta = tmp_path / "custom_meta"
    save_config(AppConfig(syncmeta_dir=str(meta)), app_home / "config.json")

    context = build_app(qapp, plugins_dir=make_plugins_dir(tmp_path))  # type: ignore[arg-type]
    try:
        assert context.window._service.syncmeta_root == meta  # type: ignore[attr-defined]
        assert context.window._config_path == app_home / "config.json"  # type: ignore[attr-defined]
    finally:
        context.window.close()


def test_plugin_failure_is_reported(
    qapp: object,
    app_home: Path,
    tmp_path: Path,
) -> None:
    """Плагин, упавший при импорте, показывается уведомлением."""
    plugins = make_plugins_dir(tmp_path)
    broken = plugins / "broken"
    broken.mkdir()
    (broken / "plugin.py").write_text(PLUGIN_SOURCE, encoding="utf-8")

    context = build_app(qapp, plugins_dir=plugins)  # type: ignore[arg-type]
    try:
        assert len(context.plugin_failures) == 1
        assert context.plugin_failures[0].source == "broken"
        assert context.window.notifications.count() == 1
        banner = context.window.notifications._banners[0]
        assert "broken" in banner.title_label.text()
    finally:
        context.window.close()


class FakeWindow:
    """Окно, запоминающее вызовы запуска."""

    def __init__(self) -> None:
        self.shown = False
        self.reconciled = False

    def show(self) -> None:
        self.shown = True

    def reconcile_startup(self) -> None:
        self.reconciled = True


class FakeApp:
    """Приложение с заранее заданным кодом выхода."""

    def __init__(self, exit_code: int = 0) -> None:
        self.exit_code = exit_code

    def exec(self) -> int:
        return self.exit_code


def test_run_shows_window_and_reconciles(monkeypatch: pytest.MonkeyPatch) -> None:
    """Успешный запуск показывает окно и запускает согласование."""
    window = FakeWindow()
    context = SimpleNamespace(window=window)
    monkeypatch.setattr(main_module, "build_app", lambda app: context)

    code = run(FakeApp())

    assert code == 0
    assert window.shown
    assert window.reconciled


def test_run_reports_domain_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Доменная ошибка сборки показывается пользователю без трейсбека."""
    messages: list[str] = []

    def fail(app: object) -> AppContext:
        raise ConfigError("битый конфиг")

    monkeypatch.setattr(main_module, "build_app", fail)
    monkeypatch.setattr(
        main_module,
        "show_error",
        lambda parent, message, **kwargs: messages.append(message),
    )

    code = run(FakeApp())

    assert code == 1
    assert messages == ["битый конфиг"]


def test_run_wraps_unexpected_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Неожиданное исключение превращается в локализованное сообщение."""
    messages: list[str] = []

    def fail(app: object) -> AppContext:
        raise RuntimeError("boom")

    monkeypatch.setattr(main_module, "build_app", fail)
    monkeypatch.setattr(
        main_module,
        "show_error",
        lambda parent, message, **kwargs: messages.append(message),
    )

    code = run(FakeApp())

    assert code == 1
    assert "Неожиданная ошибка" in messages[0]
    assert "boom" in messages[0]


def test_main_creates_application(monkeypatch: pytest.MonkeyPatch) -> None:
    """main() создаёт QApplication и возвращает код run()."""
    created: list[list[str]] = []

    class FakeApplication:
        def __init__(self, argv: list[str]) -> None:
            created.append(argv)

    monkeypatch.setattr(main_module, "QApplication", FakeApplication)
    monkeypatch.setattr(main_module, "run", lambda app: 7)

    assert main_module.main(["--demo"]) == 7
    assert created == [["--demo"]]
