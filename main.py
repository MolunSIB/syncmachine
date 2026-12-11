"""Точка входа SyncMachine.

Модуль собирает слои приложения — логирование, конфигурацию, идентичность,
хранилище пиров, плагины и главное окно — и запускает цикл событий Qt.
Согласование конфигурации с Syncthing выполняется после показа окна, чтобы
интерфейс не ждал недоступный Syncthing.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtWidgets import QApplication

from core import paths
from core.bootstrap import (
    BootstrapConfig,
    apply_bootstrap,
    ensure_directories,
    ensure_managed_syncthing,
    load_bootstrap,
    recover_existing_config,
    save_bootstrap,
)
from core.config import AppConfig, SyncthingConfig, load_or_create_config, save_config
from core.errors import SyncMachineError
from core.folder_service import SyncthingApi
from core.i18n import (
    DEFAULT_LOCALE,
    LOCALE_ENV_VAR,
    LOCALES_SUBDIR,
    available_locales,
    get_locale,
    install_default_catalogs,
    set_locale,
    set_user_locales_dir,
    tr,
)
from core.identity import Identity, load_or_create
from core.logging_setup import setup_logging
from core.peer_store import PeerStore
from core.plugin_base import FolderPlugin
from core.plugin_registry import PluginFailure, PluginRegistry
from core.sync_engine import SyncthingClient
from core.syncthing_manager import SyncthingManager
from core.version import APP_VERSION
from ui.main_window import MainWindow
from ui.notifications import show_error
from ui.setup_wizard import run_setup_wizard

logger = logging.getLogger(__name__)

ClientFactory = Callable[[SyncthingConfig], SyncthingApi]


@dataclass(frozen=True)
class AppContext:
    """Собранные слои приложения."""

    config: AppConfig
    identity: Identity
    peer_store: PeerStore
    plugins: tuple[FolderPlugin, ...]
    plugin_failures: tuple[PluginFailure, ...]
    window: MainWindow


def _apply_locale(config: AppConfig) -> str:
    """Выбирает язык: переменная окружения важнее конфигурации."""
    locales = available_locales()
    if not locales:
        # get_locale() сформирует понятную ошибку об отсутствии каталогов.
        return get_locale()

    fallback = DEFAULT_LOCALE if DEFAULT_LOCALE in locales else locales[0]
    requested = os.environ.get(LOCALE_ENV_VAR, "").strip().lower()
    if not requested and config.locale:
        requested = config.locale.strip().lower()
    if not requested:
        return set_locale(fallback)
    if requested not in locales:
        logger.warning(tr("log.locale.unknown", locale=requested, fallback=fallback))
        return set_locale(fallback)
    return set_locale(requested)


def build_app(
    app: QApplication,
    *,
    plugins_dir: Path | None = None,
    client_factory: ClientFactory = SyncthingClient,
    syncthing_manager: SyncthingManager | None = None,
    bootstrap_config: BootstrapConfig | None = None,
) -> AppContext:
    """Собирает слои приложения и возвращает готовый контекст."""
    paths.ensure_app_home()
    set_user_locales_dir(paths.app_home() / LOCALES_SUBDIR)
    install_default_catalogs()
    setup_logging()
    app.setApplicationName(paths.APP_NAME)
    app.setApplicationDisplayName(paths.APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setStyle("Fusion")

    config = load_or_create_config()
    if syncthing_manager is not None:
        managed = syncthing_manager.app_config()
        if config.syncthing != managed:
            config.syncthing = managed
            save_config(config)
        syncthing_manager.start(wait=False)
    _apply_locale(config)
    identity = load_or_create()

    peer_store = PeerStore()
    peer_store.load()

    registry = PluginRegistry(plugins_dir)
    registry.discover()

    window = MainWindow(
        config,
        peer_store,
        registry.plugins,
        identity,
        client_factory=client_factory,
        plugin_registry=registry,
        config_path=paths.config_path(),
        syncmeta_root=Path(config.syncmeta_dir).expanduser() if config.syncmeta_dir else None,
        bootstrap_config=bootstrap_config,
        syncthing_manager=syncthing_manager,
    )
    window.report_plugin_failures(registry.failures)
    return AppContext(
        config=config,
        identity=identity,
        peer_store=peer_store,
        plugins=registry.plugins,
        plugin_failures=registry.failures,
        window=window,
    )


def _prepare_bootstrap(app: QApplication) -> tuple[BootstrapConfig | None, SyncthingManager | None]:
    """Находит или создаёт указатель каталогов и менеджер Syncthing.

    Переменная ``SYNCMACHINE_HOME`` означает переносимый режим или тесты:
    мастер первого запуска в этом случае не показывается.
    """
    if os.environ.get(paths.HOME_ENV_VAR):
        return None, None

    config = load_bootstrap()
    if config is None:
        config = recover_existing_config()
    if config is None:
        config = run_setup_wizard()
        if config is None:
            return None, None
        save_bootstrap(config)

    apply_bootstrap(config)
    ensure_directories(config)
    ensure_managed_syncthing(config)
    manager = SyncthingManager(config.syncthing_path, config.syncthing_executable)
    return config, manager


def run(
    app: QApplication,
    syncthing_manager: SyncthingManager | None = None,
    bootstrap_config: BootstrapConfig | None = None,
) -> int:
    """Показывает главное окно, согласует конфигурацию и запускает цикл событий."""
    try:
        if syncthing_manager is None and bootstrap_config is None:
            context = build_app(app)
        elif bootstrap_config is None:
            context = build_app(app, syncthing_manager=syncthing_manager)
        elif syncthing_manager is None:
            context = build_app(app, bootstrap_config=bootstrap_config)
        else:
            context = build_app(
                app,
                syncthing_manager=syncthing_manager,
                bootstrap_config=bootstrap_config,
            )
    except SyncMachineError as exc:
        show_error(None, str(exc))
        return 1
    except Exception as exc:
        logger.exception("Приложение не запустилось")
        show_error(None, tr("ui.error.unexpected", error=exc))
        return 1

    context.window.show()
    begin_startup = getattr(context.window, "begin_managed_startup", None)
    if syncthing_manager is not None and callable(begin_startup):
        begin_startup()
    else:
        context.window.reconcile_startup()
    try:
        return app.exec()
    finally:
        if syncthing_manager is not None:
            syncthing_manager.stop()


def main(argv: Sequence[str] | None = None) -> int:
    """Создаёт ``QApplication``, готовит каталоги и запускает приложение."""
    app = QApplication(list(argv) if argv is not None else sys.argv)
    try:
        config, manager = _prepare_bootstrap(app)
    except SyncMachineError as exc:
        show_error(None, str(exc))
        return 1
    if config is None and not os.environ.get(paths.HOME_ENV_VAR):
        return 1
    return run(app, syncthing_manager=manager, bootstrap_config=config)


if __name__ == "__main__":
    sys.exit(main())
