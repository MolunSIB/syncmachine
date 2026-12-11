"""Тесты точки входа и согласования при старте (шаг 14)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

import main as main_module
from core.bootstrap import BootstrapConfig
from core.config import AppConfig, SyncthingConfig, load_config, save_config
from core.errors import ConfigError
from core.i18n import get_locale, locale_name, tr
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


def test_build_app_copies_locales_to_data_dir(
    qapp: object,
    app_home: Path,
    tmp_path: Path,
) -> None:
    """При старте встроенные переводы появляются рядом с данными."""
    context = build_app(qapp, plugins_dir=make_plugins_dir(tmp_path))  # type: ignore[arg-type]
    try:
        catalog = app_home / "locales" / "ru.json"
        assert catalog.is_file()
        data = json.loads(catalog.read_text(encoding="utf-8"))
        assert data["name"] == "Русский"
        assert "messages" in data
    finally:
        context.window.close()


def test_build_app_discovers_custom_locale(
    qapp: object,
    app_home: Path,
    tmp_path: Path,
) -> None:
    """Пользовательский язык из каталога данных доступен без правок кода."""
    locales = app_home / "locales"
    locales.mkdir()
    (locales / "de.json").write_text(
        json.dumps(
            {
                "locale": "de",
                "name": "Deutsch",
                "messages": {"ui.main.folders": "Ordner"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    save_config(AppConfig(locale="de"), app_home / "config.json")

    context = build_app(qapp, plugins_dir=make_plugins_dir(tmp_path))  # type: ignore[arg-type]
    try:
        assert get_locale() == "de"
        assert tr("ui.main.folders") == "Ordner"
        assert locale_name("de") == "Deutsch"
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
        self.managed_started = False

    def show(self) -> None:
        self.shown = True

    def reconcile_startup(self) -> None:
        self.reconciled = True

    def begin_managed_startup(self) -> None:
        self.managed_started = True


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


class FakeApplication:
    """Приложение, запоминающее аргументы командной строки."""

    def __init__(self, argv: list[str]) -> None:
        self.argv = argv


def make_bootstrap(tmp_path: Path) -> BootstrapConfig:
    """Конфигурация указателя внутри временного каталога."""
    return BootstrapConfig(
        data_dir=str(tmp_path / "data"),
        plugins_dir=str(tmp_path / "plugins"),
        syncthing_dir=str(tmp_path / "syncthing"),
    )


def test_main_creates_application(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """main() создаёт QApplication, готовит каталоги и возвращает код run()."""
    created: list[list[str]] = []
    manager = SimpleNamespace()
    calls: list[tuple[object, object]] = []

    class RecordingApplication(FakeApplication):
        def __init__(self, argv: list[str]) -> None:
            super().__init__(argv)
            created.append(argv)

    monkeypatch.setattr(main_module, "QApplication", RecordingApplication)
    monkeypatch.setattr(
        main_module,
        "_prepare_bootstrap",
        lambda app: (make_bootstrap(tmp_path), manager),
    )
    monkeypatch.setattr(
        main_module,
        "run",
        lambda app, syncthing_manager=None, bootstrap_config=None: (
            calls.append((app, syncthing_manager)) or 7
        ),
    )

    assert main_module.main(["--demo"]) == 7
    assert created == [["--demo"]]
    assert calls[0][1] is manager


def test_main_stops_when_setup_is_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отмена мастера завершает запуск без окна."""
    monkeypatch.delenv(main_module.paths.HOME_ENV_VAR, raising=False)
    monkeypatch.setattr(main_module, "QApplication", FakeApplication)
    monkeypatch.setattr(main_module, "_prepare_bootstrap", lambda app: (None, None))
    monkeypatch.setattr(
        main_module,
        "run",
        lambda *args, **kwargs: pytest.fail("run не должен вызываться"),
    )

    assert main_module.main([]) == 1


def test_main_allows_portable_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SYNCMACHINE_HOME запускает приложение без мастера."""
    monkeypatch.setenv(main_module.paths.HOME_ENV_VAR, "portable")
    monkeypatch.setattr(main_module, "QApplication", FakeApplication)
    monkeypatch.setattr(main_module, "_prepare_bootstrap", lambda app: (None, None))
    monkeypatch.setattr(
        main_module,
        "run",
        lambda app, syncthing_manager=None, bootstrap_config=None: 5,
    )

    assert main_module.main([]) == 5


def test_prepare_bootstrap_skips_wizard_in_portable_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """При заданном каталоге данных мастер не показывается."""
    monkeypatch.setenv(main_module.paths.HOME_ENV_VAR, str(tmp_path))
    monkeypatch.setattr(
        main_module,
        "run_setup_wizard",
        lambda: pytest.fail("мастер не должен открываться"),
    )

    assert main_module._prepare_bootstrap(FakeApplication([])) == (None, None)  # type: ignore[arg-type]


def test_prepare_bootstrap_loads_existing_pointer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Сохранённый указатель применяется и создаёт менеджер Syncthing."""
    monkeypatch.delenv(main_module.paths.HOME_ENV_VAR, raising=False)
    config = make_bootstrap(tmp_path)
    applied: list[BootstrapConfig] = []
    monkeypatch.setattr(main_module, "load_bootstrap", lambda: config)
    monkeypatch.setattr(main_module, "apply_bootstrap", applied.append)

    result, manager = main_module._prepare_bootstrap(FakeApplication([]))  # type: ignore[arg-type]

    assert result == config
    assert applied == [config]
    assert manager is not None
    assert manager.home == config.syncthing_path
    assert manager.executable == config.syncthing_executable


def test_prepare_bootstrap_saves_wizard_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Выбор мастера сохраняется перед применением."""
    monkeypatch.delenv(main_module.paths.HOME_ENV_VAR, raising=False)
    config = make_bootstrap(tmp_path)
    saved: list[BootstrapConfig] = []
    applied: list[BootstrapConfig] = []
    monkeypatch.setattr(main_module, "load_bootstrap", lambda: None)
    monkeypatch.setattr(main_module, "recover_existing_config", lambda: None)
    monkeypatch.setattr(main_module, "run_setup_wizard", lambda: config)
    monkeypatch.setattr(main_module, "save_bootstrap", saved.append)
    monkeypatch.setattr(main_module, "apply_bootstrap", applied.append)

    result, manager = main_module._prepare_bootstrap(FakeApplication([]))  # type: ignore[arg-type]

    assert result == config
    assert saved == [config]
    assert applied == [config]
    assert manager is not None


def test_prepare_bootstrap_returns_none_when_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отмена мастера не создаёт менеджер и не пишет указатель."""
    monkeypatch.delenv(main_module.paths.HOME_ENV_VAR, raising=False)
    monkeypatch.setattr(main_module, "load_bootstrap", lambda: None)
    monkeypatch.setattr(main_module, "recover_existing_config", lambda: None)
    monkeypatch.setattr(main_module, "run_setup_wizard", lambda: None)
    monkeypatch.setattr(
        main_module,
        "save_bootstrap",
        lambda config: pytest.fail("указатель не должен сохраняться"),
    )

    assert main_module._prepare_bootstrap(FakeApplication([])) == (None, None)  # type: ignore[arg-type]


def test_build_app_applies_managed_syncthing(
    qapp: object,
    app_home: Path,
    tmp_path: Path,
) -> None:
    """Параметры управляемого Syncthing попадают в конфигурацию."""
    manager = SimpleNamespace(
        app_config=lambda: SyncthingConfig(
            url="http://127.0.0.1:9000",
            api_key="managed-key",
            timeout=12.0,
        ),
        start=lambda **kwargs: True,
    )

    context = build_app(
        qapp,  # type: ignore[arg-type]
        plugins_dir=make_plugins_dir(tmp_path),
        syncthing_manager=manager,  # type: ignore[arg-type]
    )
    try:
        assert context.config.syncthing.url == "http://127.0.0.1:9000"
        assert context.config.syncthing.api_key == "managed-key"
        saved = load_config(app_home / "config.json")
        assert saved.syncthing.api_key == "managed-key"
    finally:
        context.window.close()


def test_run_stops_managed_syncthing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Менеджер останавливается при выходе из цикла событий."""
    window = FakeWindow()
    context = SimpleNamespace(window=window)
    stopped: list[bool] = []
    manager = SimpleNamespace(stop=lambda: stopped.append(True))
    monkeypatch.setattr(main_module, "build_app", lambda app, **kwargs: context)

    code = run(FakeApp(3), syncthing_manager=manager)  # type: ignore[arg-type]

    assert code == 3
    assert stopped == [True]


def test_run_waits_for_managed_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    """При управляемом Syncthing окно ждёт готовности, а не сверяется сразу."""
    window = FakeWindow()
    context = SimpleNamespace(window=window)
    manager = SimpleNamespace(stop=lambda: None)
    monkeypatch.setattr(main_module, "build_app", lambda app, **kwargs: context)

    code = run(FakeApp(), syncthing_manager=manager)  # type: ignore[arg-type]

    assert code == 0
    assert window.shown
    assert window.managed_started
    assert not window.reconciled
