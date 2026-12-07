"""Главное окно: боковая навигация, папки, пиры, плагины и журнал.

Долгие операции — обновление статусов Syncthing, сохранение и удаление папки,
проверки и действия плагинов — идут через ``TaskRunner``. Журнал подписан на
стандартный ``logging`` и получает записи сигналом из рабочих потоков.
Настройки открываются справа выдвижной панелью; это единственный путь к ним.
Пиры управляются прямо на левой вкладке «Пиры».
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QByteArray, QObject, QPoint, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core import paths
from core.checks import CheckError, CheckOutcome, CheckRegistry
from core.config import (
    AppConfig,
    FolderConfig,
    FolderMode,
    SyncthingConfig,
    save_config,
)
from core.conflicts import ConflictFile, ConflictScanReport, scan_conflicts
from core.errors import SyncEngineError, SyncMachineError
from core.folder_service import FolderService, SyncthingApi
from core.i18n import get_locale, tr
from core.identity import Identity
from core.logging_setup import LOG_DATE_FORMAT, LOG_FORMAT
from core.peer_store import Peer, PeerStatus, PeerStore
from core.plugin_base import Action, FolderPlugin, PluginContext
from core.plugin_package import (
    PackageInspection,
    QuarantinedPackage,
    activate_package,
    discard_package,
    inspect_plugin_zip,
    install_plugin_zip,
    list_quarantined,
)
from core.plugin_registry import (
    DisabledPlugin,
    PluginFailure,
    PluginRegistry,
    default_plugins_dir,
)
from core.plugin_trust import PublisherTrustStore
from core.sync_engine import FolderStatus, SyncState, SyncthingClient
from core.versions import FileVersion, VersionScanReport, scan_versions
from ui.async_task import TaskRunner
from ui.conflicts_dialog import ConflictDialog
from ui.folder_dialog import FolderDialog, folder_mode_label, versioning_summary
from ui.formatting import format_bytes
from ui.notifications import NotificationStack, confirm
from ui.peers_dialog import PeersPanel
from ui.settings_drawer import SettingsDrawer
from ui.sync_overview import SyncOverview
from ui.theme import build_stylesheet, resolve_theme, status_color
from ui.versions_dialog import VersionsDialog

logger = logging.getLogger(__name__)

ClientFactory = Callable[[SyncthingConfig], SyncthingApi]

_STATUS_KEYS = {
    SyncState.UP_TO_DATE: "ui.status.up_to_date",
    SyncState.SYNCING: "ui.status.syncing",
    SyncState.OUT_OF_SYNC: "ui.status.out_of_sync",
    SyncState.ERROR: "ui.status.error",
}

_STATUS_ORDER = {
    "error": 0,
    "out_of_sync": 1,
    "syncing": 2,
    "up_to_date": 3,
    "unknown": 4,
}

_SECTIONS = ("folders", "peers", "plugins", "log")
_SECTION_INDEX = {"folders": 0, "peers": 1, "plugins": 2, "log": 3}


def _device_key(device_id: str) -> str:
    """Приводит device ID к виду без разделителей для сравнения."""
    return device_id.strip().replace("-", "").replace(" ", "").upper()


@dataclass(frozen=True)
class _StatusSnapshot:
    """Снимок состояния папок и сети, собранный в рабочем потоке."""

    statuses: dict[str, tuple[str, str, str]]
    details: dict[str, FolderStatus]
    connections: dict[str, bool] | None
    error: str | None


_LOG_TAIL_LINES = 200
_LOG_MAX_LINES = 2000


class _LogEmitter(QObject):
    """Сигнал с готовой строкой журнала."""

    message = Signal(str)


class QtLogHandler(logging.Handler):
    """Передаёт записи ``logging`` в окно через сигнал."""

    def __init__(self, emitter: _LogEmitter, level: int = logging.INFO) -> None:
        super().__init__(level)
        self._emitter = emitter
        self.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT))

    def emit(self, record: logging.LogRecord) -> None:
        """Форматирует запись и отправляет её в главный поток."""
        try:
            text = self.format(record)
        except Exception:
            return
        try:
            self._emitter.message.emit(text)
        except RuntimeError:
            # Окно уже уничтожено: обработчик будет снят при закрытии.
            return


class _PluginDropPage(QWidget):
    """Страница плагинов, принимающая zip-архивы перетаскиванием."""

    files_dropped = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        """Принимает только локальные zip-файлы."""
        if _zip_paths(event):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        """Передаёт архивы главному окну."""
        paths = _zip_paths(event)
        if not paths:
            return
        event.acceptProposedAction()
        self.files_dropped.emit(paths)


def _zip_paths(event: QDragEnterEvent | QDropEvent) -> list[str]:
    mime = event.mimeData()
    if mime is None or not mime.hasUrls():
        return []
    result: list[str] = []
    for url in mime.urls():
        if not url.isLocalFile():
            continue
        path = url.toLocalFile()
        if path.lower().endswith(".zip"):
            result.append(path)
    return result


class MainWindow(QMainWindow):
    """Список папок, их состояние, проверки, действия и журнал."""

    def __init__(
        self,
        config: AppConfig,
        peer_store: PeerStore,
        plugins: Sequence[FolderPlugin],
        identity: Identity,
        parent: QWidget | None = None,
        *,
        client_factory: ClientFactory = SyncthingClient,
        plugin_registry: PluginRegistry | None = None,
        plugin_trust_store: PublisherTrustStore | None = None,
        config_path: Path | None = None,
        syncmeta_root: Path | None = None,
        refresh_interval_ms: int = 15_000,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._peer_store = peer_store
        self._registry = plugin_registry
        self._trust_store = plugin_trust_store or PublisherTrustStore()
        self._plugin_list = (
            list(plugin_registry.plugins) if plugin_registry is not None else list(plugins)
        )
        self._plugins = {plugin.plugin_id: plugin for plugin in self._plugin_list}
        self._plugin_failures = (
            list(plugin_registry.failures) if plugin_registry is not None else []
        )
        self._disabled_plugins: list[DisabledPlugin] = []
        self._quarantine_packages: list[QuarantinedPackage] = []
        self._identity = identity
        self._config_path = config_path
        self._syncmeta_root = syncmeta_root
        self._client_factory = client_factory
        self._client = client_factory(config.syncthing)
        self._service = self._make_service()
        self._runner = TaskRunner(self)
        self._busy = False
        self._status_task = False
        self._conflict_task = False
        self._version_task = False
        self._last_status_error: str | None = None
        self._checks_available = False
        self._actions_available = False
        self._status_cache: dict[str, tuple[str, str, str]] = {}
        self._status_details: dict[str, FolderStatus] = {}
        self._peer_connections: dict[str, bool] | None = None
        self._last_status_at: str | None = None
        self._sync_active = False
        self._raw_log_lines: list[str] = []
        self._log_paused = False
        self._palette = resolve_theme(config.theme)
        self._section = config.last_section if config.last_section in _SECTIONS else "folders"
        self._locale = get_locale()
        self._connection_state = "unknown"
        self._status_generation = 0

        self.setWindowTitle(tr("ui.main.title"))
        self.resize(1120, 760)
        self._build_ui()
        self._restore_geometry()
        self._apply_theme()
        self._install_shortcuts()

        self._log_emitter = _LogEmitter(self)
        self._log_handler: QtLogHandler | None = QtLogHandler(self._log_emitter)
        logging.getLogger().addHandler(self._log_handler)
        self._log_emitter.message.connect(self._append_log)
        self._load_log_tail()

        self.refresh_folders()
        self.refresh_statuses()
        self.show_section(self._section)
        if config.last_section == "settings":
            QTimer.singleShot(0, self.open_settings_drawer)

        self._timer = QTimer(self)
        if refresh_interval_ms > 0:
            self._timer.timeout.connect(self.refresh_statuses)
            self._timer.start(refresh_interval_ms)

    # --- построение интерфейса -------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.sidebar = self._build_sidebar(central)
        outer.addWidget(self.sidebar)

        content = QWidget(central)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(16, 12, 16, 8)
        self.notifications = NotificationStack(content)
        content_layout.addWidget(self.notifications)

        self.stack = QStackedWidget(content)
        self.folders_page = self._build_folders_page()
        self.peers_page = self._build_peers_page()
        self.plugins_page = self._build_plugins_page()
        self.log_page = self._build_log_page()
        for page in (self.folders_page, self.peers_page, self.plugins_page, self.log_page):
            self.stack.addWidget(page)
        content_layout.addWidget(self.stack, 1)
        outer.addWidget(content, 1)

        self.drawer = SettingsDrawer(
            self._config,
            self._plugin_list,
            self._identity,
            central,
            client_factory=self._client_factory,
            config_path=self._config_path,
        )
        self.drawer.saved.connect(self._settings_saved)
        outer.addWidget(self.drawer)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        self.statusBar().addWidget(self.status_label, 1)

        self._update_buttons()

    def _build_sidebar(self, parent: QWidget) -> QFrame:
        sidebar = QFrame(parent)
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(208)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(12, 18, 12, 12)
        layout.setSpacing(6)

        brand = QLabel("SyncMachine", sidebar)
        brand.setObjectName("brand")
        tagline = QLabel(tr("ui.main.tagline"), sidebar)
        tagline.setObjectName("hint")
        tagline.setWordWrap(True)
        layout.addWidget(brand)
        layout.addWidget(tagline)
        layout.addSpacing(14)

        self.nav_folders = self._nav_button(sidebar, tr("ui.main.nav_folders"), "folders")
        self.nav_peers = self._nav_button(sidebar, tr("ui.main.nav_peers"), "peers")
        self.nav_plugins = self._nav_button(sidebar, tr("ui.main.nav_plugins"), "plugins")
        self.nav_log = self._nav_button(sidebar, tr("ui.main.nav_log"), "log")
        for button in (self.nav_folders, self.nav_peers, self.nav_plugins, self.nav_log):
            layout.addWidget(button)

        self.nav_settings = QPushButton(tr("ui.main.nav_settings"), sidebar)
        self.nav_settings.setObjectName("navButton")
        self.nav_settings.clicked.connect(self.open_settings_drawer)
        layout.addWidget(self.nav_settings)
        layout.addStretch(1)

        self.connection_label = QLabel(tr("ui.main.connection_unknown"), sidebar)
        self.connection_label.setObjectName("syncUnknown")
        self.connection_label.setWordWrap(True)
        layout.addWidget(self.connection_label)
        return sidebar

    def _nav_button(self, parent: QWidget, text: str, section: str) -> QPushButton:
        button = QPushButton(text, parent)
        button.setObjectName("navButton")
        button.setCheckable(True)
        button.setAutoExclusive(True)
        button.clicked.connect(lambda _checked=False, key=section: self.show_section(key))
        return button

    def _build_folders_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)

        header = QHBoxLayout()
        title = QLabel(tr("ui.main.folders"), page)
        title.setObjectName("pageTitle")
        self.folders_chip = QLabel("", page)
        self.folders_chip.setObjectName("chip")
        self.peers_chip = QLabel("", page)
        self.peers_chip.setObjectName("chip")
        self.plugins_chip = QLabel("", page)
        self.plugins_chip.setObjectName("chip")
        header.addWidget(title)
        header.addSpacing(12)
        header.addWidget(self.folders_chip)
        header.addWidget(self.peers_chip)
        header.addWidget(self.plugins_chip)
        header.addStretch(1)
        layout.addLayout(header)

        buttons = QHBoxLayout()
        self.add_button = QPushButton(tr("ui.main.add_folder"), page)
        self.add_button.setObjectName("primary")
        self.edit_button = QPushButton(tr("ui.common.edit"), page)
        self.remove_button = QPushButton(tr("ui.main.remove_folder"), page)
        self.scan_button = QPushButton(tr("ui.main.scan"), page)
        self.refresh_button = QPushButton(tr("ui.main.refresh"), page)
        self.conflicts_button = QPushButton(tr("ui.main.conflicts"), page)
        self.conflicts_button.setToolTip(tr("ui.main.conflicts_tooltip"))
        self.versions_button = QPushButton(tr("ui.main.versions"), page)
        self.versions_button.setToolTip(tr("ui.main.versions_tooltip"))
        self.add_button.clicked.connect(self.add_folder)
        self.edit_button.clicked.connect(self.edit_folder)
        self.remove_button.clicked.connect(self.remove_folder)
        self.scan_button.clicked.connect(self.scan_folder)
        self.refresh_button.clicked.connect(self.refresh_statuses)
        self.conflicts_button.clicked.connect(lambda: self.open_conflicts())
        self.versions_button.clicked.connect(lambda: self.open_versions())
        for button in (
            self.add_button,
            self.edit_button,
            self.remove_button,
            self.scan_button,
            self.refresh_button,
            self.conflicts_button,
            self.versions_button,
        ):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.sync_overview = SyncOverview(page)
        self.sync_overview.action_requested.connect(self._overview_action)
        layout.addWidget(self.sync_overview)

        filters = QHBoxLayout()
        self.search_edit = QLineEdit(page)
        self.search_edit.setPlaceholderText(tr("ui.main.search_placeholder"))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(lambda _text: self.refresh_folders())
        self.status_filter_combo = QComboBox(page)
        self.status_filter_combo.addItem(tr("ui.main.filter_all"), "all")
        for state in (
            SyncState.UP_TO_DATE,
            SyncState.SYNCING,
            SyncState.OUT_OF_SYNC,
            SyncState.ERROR,
        ):
            self.status_filter_combo.addItem(tr(_STATUS_KEYS[state]), str(state))
        self.status_filter_combo.currentIndexChanged.connect(lambda _index: self.refresh_folders())
        self.sort_combo = QComboBox(page)
        self.sort_combo.addItem(tr("ui.main.sort_label_asc"), "label_asc")
        self.sort_combo.addItem(tr("ui.main.sort_label_desc"), "label_desc")
        self.sort_combo.addItem(tr("ui.main.sort_path"), "path")
        self.sort_combo.addItem(tr("ui.main.sort_status"), "status")
        self.sort_combo.currentIndexChanged.connect(lambda _index: self.refresh_folders())
        filters.addWidget(self.search_edit, 1)
        filters.addWidget(self.status_filter_combo)
        filters.addWidget(self.sort_combo)
        layout.addLayout(filters)

        self.empty_label = QLabel(tr("ui.main.empty_hint"), page)
        self.empty_label.setObjectName("hint")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.hide()
        layout.addWidget(self.empty_label)

        self.table = QTableWidget(0, 7, page)
        self.table.setHorizontalHeaderLabels(
            [
                tr("ui.folder.label"),
                tr("ui.folder.path"),
                tr("ui.folder.peers"),
                tr("ui.folder.plugins"),
                tr("ui.main.status"),
                tr("ui.folder.mode"),
                tr("ui.folder.versioning"),
            ]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.itemDoubleClicked.connect(lambda _item: self.edit_folder())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_menu)
        layout.addWidget(self.table, 4)

        middle = QHBoxLayout()
        checks_group = QGroupBox(tr("ui.checks.title"), page)
        checks_layout = QVBoxLayout(checks_group)
        self.checks_list = QListWidget(checks_group)
        self.run_checks_button = QPushButton(tr("ui.checks.run"), checks_group)
        self.run_checks_button.clicked.connect(self.run_checks)
        checks_layout.addWidget(self.checks_list, 1)
        checks_layout.addWidget(self.run_checks_button)

        actions_group = QGroupBox(tr("ui.actions.title"), page)
        actions_layout = QVBoxLayout(actions_group)
        self.actions_list = QListWidget(actions_group)
        self.actions_list.itemSelectionChanged.connect(self._update_buttons)
        self.run_action_button = QPushButton(tr("ui.actions.run"), actions_group)
        self.run_action_button.clicked.connect(self.run_action)
        actions_layout.addWidget(self.actions_list, 1)
        actions_layout.addWidget(self.run_action_button)

        middle.addWidget(checks_group, 1)
        middle.addWidget(actions_group, 1)
        layout.addLayout(middle, 3)

        results_group = QGroupBox(tr("ui.main.results"), page)
        results_layout = QVBoxLayout(results_group)
        self.results_list = QListWidget(results_group)
        results_layout.addWidget(self.results_list)
        layout.addWidget(results_group, 2)
        return page

    def _build_peers_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)

        header = QHBoxLayout()
        title = QLabel(tr("ui.main.peers"), page)
        title.setObjectName("pageTitle")
        self.peers_summary_label = QLabel("", page)
        self.peers_summary_label.setObjectName("chip")
        self.peers_refresh_button = QPushButton(tr("ui.main.peers_refresh"), page)
        self.peers_refresh_button.clicked.connect(self.refresh_statuses)
        header.addWidget(title)
        header.addSpacing(12)
        header.addWidget(self.peers_summary_label)
        header.addStretch(1)
        header.addWidget(self.peers_refresh_button)
        layout.addLayout(header)

        hint = QLabel(tr("ui.main.peers_hint"), page)
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.peers_panel = PeersPanel(
            self._peer_store,
            self._identity,
            self._config.syncthing,
            page,
            client_factory=self._client_factory,
        )
        self.peers_panel.changed.connect(self._peers_changed)
        layout.addWidget(self.peers_panel, 1)
        return page

    def _build_plugins_page(self) -> QWidget:
        page = _PluginDropPage(self)
        page.files_dropped.connect(self.install_plugin_files)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)

        header = QHBoxLayout()
        title = QLabel(tr("ui.main.plugins"), page)
        title.setObjectName("pageTitle")
        self.plugins_installed_chip = QLabel("", page)
        self.plugins_installed_chip.setObjectName("chip")
        self.plugins_disabled_chip = QLabel("", page)
        self.plugins_disabled_chip.setObjectName("chip")
        self.plugins_quarantine_chip = QLabel("", page)
        self.plugins_quarantine_chip.setObjectName("chip")
        self.plugins_failed_chip = QLabel("", page)
        self.plugins_failed_chip.setObjectName("chip")
        self.plugins_count_label = self.plugins_installed_chip
        header.addWidget(title)
        header.addSpacing(12)
        header.addWidget(self.plugins_installed_chip)
        header.addWidget(self.plugins_disabled_chip)
        header.addWidget(self.plugins_quarantine_chip)
        header.addWidget(self.plugins_failed_chip)
        header.addStretch(1)
        layout.addLayout(header)

        hint = QLabel(tr("ui.main.plugins_hint"), page)
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        toolbar = QHBoxLayout()
        self.install_plugin_button = QPushButton(tr("ui.main.plugins_install"), page)
        self.install_plugin_button.setObjectName("primary")
        self.install_plugin_button.clicked.connect(self.choose_plugin_zip)
        self.reload_plugins_button = QPushButton(tr("ui.main.plugins_reload"), page)
        self.reload_plugins_button.clicked.connect(self.reload_plugins)
        self.open_plugins_folder_button = QPushButton(tr("ui.main.plugins_open_dir"), page)
        self.open_plugins_folder_button.clicked.connect(self.open_plugins_folder)
        toolbar.addWidget(self.install_plugin_button)
        toolbar.addWidget(self.reload_plugins_button)
        toolbar.addWidget(self.open_plugins_folder_button)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)

        self.plugins_tabs = QTabWidget(page)
        self.installed_plugins_tab = self._build_installed_plugins_tab()
        self.disabled_plugins_tab = self._build_disabled_plugins_tab()
        self.quarantine_plugins_tab = self._build_quarantine_plugins_tab()
        self.error_plugins_tab = self._build_error_plugins_tab()
        self.plugins_tabs.addTab(self.installed_plugins_tab, tr("ui.main.plugins_installed_tab"))
        self.plugins_tabs.addTab(self.disabled_plugins_tab, tr("ui.main.plugins_disabled_tab"))
        self.plugins_tabs.addTab(self.quarantine_plugins_tab, tr("ui.main.plugins_quarantine_tab"))
        self.plugins_tabs.addTab(self.error_plugins_tab, tr("ui.main.plugins_errors_tab"))
        layout.addWidget(self.plugins_tabs, 1)
        return page

    def _build_installed_plugins_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 8, 0, 0)
        self.plugin_view = QListWidget(tab)
        self.plugin_view.currentItemChanged.connect(lambda *_: self._update_plugin_buttons())
        layout.addWidget(self.plugin_view, 1)

        buttons = QHBoxLayout()
        self.plugin_toggle_button = QPushButton(tr("ui.main.plugins_disable"), tab)
        self.plugin_toggle_button.clicked.connect(self.disable_selected_plugin)
        self.remove_plugin_button = QPushButton(tr("ui.common.remove"), tab)
        self.remove_plugin_button.clicked.connect(self.remove_selected_plugin)
        self.open_plugin_folder_button = QPushButton(tr("ui.main.plugins_open_plugin_folder"), tab)
        self.open_plugin_folder_button.clicked.connect(self.open_selected_plugin_folder)
        buttons.addWidget(self.plugin_toggle_button)
        buttons.addWidget(self.remove_plugin_button)
        buttons.addWidget(self.open_plugin_folder_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        return tab

    def _build_disabled_plugins_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 8, 0, 0)
        self.disabled_plugin_view = QListWidget(tab)
        self.disabled_plugin_view.currentItemChanged.connect(
            lambda *_: self._update_plugin_buttons()
        )
        layout.addWidget(self.disabled_plugin_view, 1)

        buttons = QHBoxLayout()
        self.enable_disabled_button = QPushButton(tr("ui.main.plugins_enable"), tab)
        self.enable_disabled_button.clicked.connect(self.enable_selected_plugin)
        self.remove_disabled_button = QPushButton(tr("ui.common.remove"), tab)
        self.remove_disabled_button.clicked.connect(self.remove_disabled_plugin)
        buttons.addWidget(self.enable_disabled_button)
        buttons.addWidget(self.remove_disabled_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        return tab

    def _build_quarantine_plugins_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 8, 0, 0)
        hint = QLabel(tr("ui.main.plugins_quarantine_hint"), tab)
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.quarantine_view = QListWidget(tab)
        self.quarantine_view.currentItemChanged.connect(lambda *_: self._update_plugin_buttons())
        layout.addWidget(self.quarantine_view, 1)

        buttons = QHBoxLayout()
        self.activate_plugin_button = QPushButton(tr("ui.main.plugins_activate"), tab)
        self.activate_plugin_button.setObjectName("primary")
        self.activate_plugin_button.clicked.connect(self.activate_selected_plugin)
        self.discard_plugin_button = QPushButton(tr("ui.main.plugins_discard"), tab)
        self.discard_plugin_button.clicked.connect(self.discard_selected_package)
        buttons.addWidget(self.activate_plugin_button)
        buttons.addWidget(self.discard_plugin_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        return tab

    def _build_error_plugins_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 8, 0, 0)
        self.plugin_errors_view = QListWidget(tab)
        layout.addWidget(self.plugin_errors_view, 1)
        return tab

    def _build_log_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        title = QLabel(tr("ui.main.log"), page)
        title.setObjectName("pageTitle")
        layout.addWidget(title)

        filters = QHBoxLayout()
        self.log_level_combo = QComboBox(page)
        for key, label in (
            ("all", "ui.main.log_all"),
            ("debug", "ui.main.log_debug"),
            ("info", "ui.main.log_info"),
            ("warning", "ui.main.log_warning"),
            ("error", "ui.main.log_error"),
        ):
            self.log_level_combo.addItem(tr(label), key)
        self.log_level_combo.currentIndexChanged.connect(lambda _index: self._refresh_log_view())
        self.log_search_edit = QLineEdit(page)
        self.log_search_edit.setPlaceholderText(tr("ui.main.log_search_placeholder"))
        self.log_search_edit.setClearButtonEnabled(True)
        self.log_search_edit.textChanged.connect(lambda _text: self._refresh_log_view())
        self.log_pause_button = QPushButton(tr("ui.main.log_pause"), page)
        self.log_pause_button.clicked.connect(self._toggle_log_pause)
        self.log_clear_button = QPushButton(tr("ui.main.log_clear"), page)
        self.log_clear_button.clicked.connect(self._clear_log)
        self.open_log_button = QPushButton(tr("ui.main.open_log"), page)
        self.open_log_button.clicked.connect(self.open_log)
        filters.addWidget(self.log_level_combo)
        filters.addWidget(self.log_search_edit, 1)
        filters.addWidget(self.log_pause_button)
        filters.addWidget(self.log_clear_button)
        filters.addWidget(self.open_log_button)
        layout.addLayout(filters)

        self.log_view = QPlainTextEdit(page)
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(500)
        layout.addWidget(self.log_view, 1)
        return page

    def _install_shortcuts(self) -> None:
        self._shortcuts = [
            self._shortcut("Ctrl+N", self.add_folder),
            self._shortcut("F2", self.edit_folder),
            self._shortcut("Delete", self.remove_folder),
            self._shortcut("F5", self.refresh_statuses),
            self._shortcut("Ctrl+F", self._focus_search),
            self._shortcut("Ctrl+,", self.open_settings_drawer),
            self._shortcut("Ctrl+L", lambda: self.show_section("log")),
        ]

    def _shortcut(self, key: str, callback: Callable[[], None]) -> QShortcut:
        shortcut = QShortcut(QKeySequence(key), self)
        shortcut.activated.connect(callback)
        return shortcut

    # --- навигация -------------------------------------------------------------

    def show_section(self, section: str) -> None:
        """Переключает страницу и запоминает выбранный раздел."""
        if section not in _SECTIONS:
            section = "folders"
        self._section = section
        self._config.last_section = section
        self.stack.setCurrentIndex(_SECTION_INDEX[section])
        button = {
            "folders": self.nav_folders,
            "peers": self.nav_peers,
            "plugins": self.nav_plugins,
            "log": self.nav_log,
        }[section]
        button.setChecked(True)
        if section == "log":
            self._refresh_log_view()

    def _focus_search(self) -> None:
        self.show_section("folders")
        self.search_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_edit.selectAll()

    def _text_input_focused(self) -> bool:
        widget = QApplication.focusWidget()
        return isinstance(widget, (QLineEdit, QPlainTextEdit))

    def open_settings_drawer(self) -> None:
        """Показывает правую панель настроек."""
        self.drawer.set_config(self._config)
        self.drawer.open_drawer()

    # --- таблица папок ---------------------------------------------------------

    def refresh_folders(self, *, preserve_details: bool = False) -> None:
        """Перечитывает список папок из конфигурации и заполняет таблицу.

        ``preserve_details`` используется фоновым обновлением статусов: если
        выбранная папка не изменилась, результаты проверок не сбрасываются.
        """
        selected = self.selected_folder_id()
        folders = self._visible_folders()
        self.table.blockSignals(True)
        self.table.setRowCount(len(folders))
        for row, folder in enumerate(folders):
            label_item = QTableWidgetItem(folder.label)
            label_item.setData(Qt.ItemDataRole.UserRole, folder.folder_id)
            self.table.setItem(row, 0, label_item)
            self.table.setItem(row, 1, QTableWidgetItem(folder.path))
            self.table.setItem(row, 2, QTableWidgetItem(self._peer_names(folder)))
            self.table.setItem(row, 3, QTableWidgetItem(self._plugin_titles(folder)))
            status_text, tooltip, state = self._status_cache.get(
                folder.folder_id,
                (tr("ui.status.unknown"), "", "unknown"),
            )
            state_item = QTableWidgetItem(status_text)
            state_item.setToolTip(tooltip)
            state_item.setForeground(
                QColor(status_color(state, self._palette, self._config.colorblind))
            )
            self.table.setItem(row, 4, state_item)
            mode_item = QTableWidgetItem(self._mode_label(folder.mode))
            mode_item.setToolTip(tr("ui.folder.mode_hint"))
            self.table.setItem(row, 5, mode_item)
            versioning_item = QTableWidgetItem(versioning_summary(folder.versioning))
            versioning_item.setToolTip(tr("ui.folder.versioning_hint"))
            self.table.setItem(row, 6, versioning_item)
        self.table.blockSignals(False)
        self.table.resizeColumnsToContents()

        if selected is not None:
            row = self._row_for(selected)
            if row >= 0:
                self.table.selectRow(row)
        self._update_stats()
        self._refresh_peers_page()
        self._update_sync_overview()
        self._refresh_plugins_page()
        self._update_empty_state(
            bool(self._config.folders),
            bool(folders),
            update_status=not preserve_details,
        )
        if not preserve_details or selected != self.selected_folder_id():
            self._on_selection_changed()
        else:
            self._update_buttons()

    def _visible_folders(self) -> list[FolderConfig]:
        folders = list(self._config.folders)
        query = self.search_edit.text().strip().casefold()
        if query:
            folders = [
                folder
                for folder in folders
                if query in folder.label.casefold() or query in folder.path.casefold()
            ]

        status_filter = self.status_filter_combo.currentData()
        if isinstance(status_filter, str) and status_filter != "all":
            folders = [
                folder for folder in folders if self._state_for(folder.folder_id) == status_filter
            ]

        sort_key = self.sort_combo.currentData()
        if sort_key == "label_desc":
            folders.sort(
                key=lambda folder: (folder.label.casefold(), folder.path.casefold()),
                reverse=True,
            )
        elif sort_key == "path":
            folders.sort(key=lambda folder: folder.path.casefold())
        elif sort_key == "status":
            folders.sort(
                key=lambda folder: (
                    _STATUS_ORDER.get(self._state_for(folder.folder_id), 99),
                    folder.label.casefold(),
                )
            )
        else:
            folders.sort(key=lambda folder: (folder.label.casefold(), folder.path.casefold()))
        return folders

    def _state_for(self, folder_id: str) -> str:
        entry = self._status_cache.get(folder_id)
        return entry[2] if entry is not None else "unknown"

    def selected_folder_id(self) -> str | None:
        """Идентификатор выбранной папки или ``None``."""
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return value if isinstance(value, str) else None

    def selected_folder(self) -> FolderConfig | None:
        """Выбранная папка из конфигурации или ``None``."""
        folder_id = self.selected_folder_id()
        return self._config.get_folder(folder_id) if folder_id is not None else None

    def _row_for(self, folder_id: str) -> int:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == folder_id:
                return row
        return -1

    def _peer_names(self, folder: FolderConfig) -> str:
        names: list[str] = []
        for login in folder.peers:
            peer = self._peer_store.get(login)
            names.append(peer.hostname if peer is not None else login)
        return ", ".join(names) or "—"

    def _plugin_titles(self, folder: FolderConfig) -> str:
        titles: list[str] = []
        for plugin_id in folder.plugins:
            plugin = self._plugins.get(plugin_id)
            titles.append(plugin.title if plugin is not None else plugin_id)
        return ", ".join(titles) or "—"

    @staticmethod
    def _mode_label(mode: FolderMode | str) -> str:
        return folder_mode_label(mode)

    def _update_stats(self) -> None:
        self.folders_chip.setText(tr("ui.main.stats_folders", count=len(self._config.folders)))
        self.peers_chip.setText(tr("ui.main.stats_peers", count=len(self._peer_store.peers())))
        self.plugins_chip.setText(tr("ui.main.stats_plugins", count=len(self._plugin_list)))

    def _update_empty_state(
        self,
        has_folders: bool,
        has_visible: bool,
        *,
        update_status: bool = True,
    ) -> None:
        if not has_folders:
            self.empty_label.setText(tr("ui.main.empty_hint"))
            self.empty_label.show()
            if update_status:
                self._show_status(tr("ui.main.no_folders"))
        elif not has_visible:
            self.empty_label.setText(tr("ui.main.no_matches"))
            self.empty_label.show()
            if update_status:
                self._show_status(tr("ui.main.no_matches"))
        else:
            self.empty_label.hide()

    def _refresh_peers_page(self) -> None:
        self.peers_panel.set_connections(self._peer_connections)
        trusted = self._trusted_peers()
        if not trusted:
            text = tr("ui.main.peers_summary_empty")
        else:
            online = self._online_peers(trusted)
            if online is None:
                text = tr("ui.main.peers_summary_unknown", total=len(trusted))
            else:
                text = tr("ui.main.peers_summary", online=online, total=len(trusted))
        self.peers_summary_label.setText(text)

    def _peers_changed(self) -> None:
        """Обновляет таблицу папок и служебные метаданные после правки пиров."""
        self.refresh_folders()
        self._ensure_syncmeta()

    def _trusted_peers(self) -> list[Peer]:
        return [peer for peer in self._peer_store.peers() if peer.status is PeerStatus.TRUSTED]

    def _online_peers(self, trusted: Sequence[Peer]) -> int | None:
        if self._peer_connections is None:
            return None
        compact = {_device_key(key): value for key, value in self._peer_connections.items()}
        return sum(
            1
            for peer in trusted
            if peer.syncthing_device_id
            and compact.get(_device_key(peer.syncthing_device_id), False)
        )

    def _update_sync_overview(self) -> None:
        """Показывает простыми словами, что происходит и что делать дальше."""
        folders = self._config.folders
        peers = self._peer_store.peers()
        trusted = self._trusted_peers()

        if not folders:
            self.sync_overview.set_summary(
                tone="warning",
                title=tr("ui.main.overview_no_folders_title"),
                detail=tr("ui.main.overview_no_folders_detail"),
                action="add_folder",
                action_label=tr("ui.main.overview_action_add_folder"),
            )
            return
        if not peers:
            self.sync_overview.set_summary(
                tone="warning",
                title=tr("ui.main.overview_no_peers_title"),
                detail=tr("ui.main.overview_no_peers_detail"),
                action="peers",
                action_label=tr("ui.main.overview_action_peers"),
            )
            return
        if not trusted:
            self.sync_overview.set_summary(
                tone="warning",
                title=tr("ui.main.overview_pending_peers_title"),
                detail=tr("ui.main.overview_pending_peers_detail"),
                action="peers",
                action_label=tr("ui.main.overview_action_peers"),
            )
            return
        if self._connection_state == "offline":
            self.sync_overview.set_summary(
                tone="error",
                title=tr("ui.main.overview_offline_title"),
                detail=tr("ui.main.overview_offline_detail"),
                action="refresh",
                action_label=tr("ui.main.overview_action_refresh"),
            )
            return

        errors = 0
        active = 0
        need_bytes = 0
        for folder in folders:
            status = self._status_details.get(folder.folder_id)
            if status is None:
                continue
            state = status.app_state()
            if state is SyncState.ERROR:
                errors += 1
            if state in (SyncState.SYNCING, SyncState.OUT_OF_SYNC):
                active += 1
            need_bytes += max(0, status.need_bytes)

        if errors:
            self.sync_overview.set_summary(
                tone="error",
                title=tr("ui.main.overview_error_title"),
                detail=tr("ui.main.overview_error_detail", count=errors),
                action="log",
                action_label=tr("ui.main.overview_action_log"),
            )
            return

        online = self._online_peers(trusted)
        if online == 0:
            self.sync_overview.set_summary(
                tone="warning",
                title=tr("ui.main.overview_waiting_peers_title"),
                detail=tr("ui.main.overview_waiting_peers_detail"),
                action="peers",
                action_label=tr("ui.main.overview_action_peers"),
            )
            return

        if active or need_bytes > 0:
            size = format_bytes(need_bytes)
            if online is None:
                detail = tr(
                    "ui.main.overview_syncing_detail_no_net",
                    folders=active,
                    size=size,
                )
            else:
                detail = tr(
                    "ui.main.overview_syncing_detail",
                    folders=active,
                    size=size,
                    online=online,
                    total=len(trusted),
                )
            self.sync_overview.set_summary(
                tone="busy",
                title=tr("ui.main.overview_syncing_title"),
                detail=detail,
                action="refresh",
                action_label=tr("ui.main.overview_action_refresh"),
            )
            return

        if self._connection_state == "unknown" or not self._status_details:
            self.sync_overview.set_summary(
                tone="neutral",
                title=tr("ui.main.overview_checking_title"),
                detail=tr("ui.main.overview_checking_detail"),
                action="refresh",
                action_label=tr("ui.main.overview_action_refresh"),
            )
            return

        checked = self._last_status_at or "—"
        if online is None:
            detail = tr(
                "ui.main.overview_synced_detail_no_net",
                folders=len(folders),
                time=checked,
            )
        else:
            detail = tr(
                "ui.main.overview_synced_detail",
                folders=len(folders),
                online=online,
                total=len(trusted),
                time=checked,
            )
        self.sync_overview.set_summary(
            tone="ok",
            title=tr("ui.main.overview_synced_title"),
            detail=detail,
            action="refresh",
            action_label=tr("ui.main.overview_action_refresh"),
        )

    def _overview_action(self, action: str) -> None:
        """Выполняет действие, предложенное карточкой синхронизации."""
        if action == "add_folder":
            self.add_folder()
        elif action == "peers":
            self.show_section("peers")
        elif action == "log":
            self.show_section("log")
        elif action == "refresh":
            self.refresh_statuses()

    def _refresh_plugins_page(self) -> None:
        self.plugin_view.clear()
        for plugin in self._plugin_list:
            item = QListWidgetItem(
                tr("ui.settings.plugin_line", title=plugin.title, plugin_id=plugin.plugin_id)
            )
            item.setData(Qt.ItemDataRole.UserRole, plugin.plugin_id)
            source = self._registry.source_dir(plugin.plugin_id) if self._registry else None
            if source is not None:
                item.setToolTip(str(source))
            self.plugin_view.addItem(item)
        if not self._plugin_list:
            item = QListWidgetItem(tr("ui.main.plugins_empty"))
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.plugin_view.addItem(item)

        self.disabled_plugin_view.clear()
        self._disabled_plugins = (
            list(self._registry.disabled_plugins()) if self._registry is not None else []
        )
        for disabled in self._disabled_plugins:
            item = QListWidgetItem(
                tr(
                    "ui.main.plugins_disabled_line",
                    title=disabled.title,
                    plugin_id=disabled.plugin_id,
                    version=disabled.version or "—",
                )
            )
            item.setData(Qt.ItemDataRole.UserRole, disabled.plugin_id)
            item.setToolTip(str(disabled.path))
            self.disabled_plugin_view.addItem(item)
        if not self._disabled_plugins:
            item = QListWidgetItem(tr("ui.main.plugins_disabled_empty"))
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.disabled_plugin_view.addItem(item)

        self.quarantine_view.clear()
        self._quarantine_packages = (
            list(list_quarantined(self._registry.plugins_dir)) if self._registry is not None else []
        )
        for package in self._quarantine_packages:
            publisher = package.fingerprint or tr("ui.main.plugins_unsigned")
            item = QListWidgetItem(
                tr(
                    "ui.main.plugins_quarantine_line",
                    title=package.title,
                    plugin_id=package.plugin_id,
                    version=package.version,
                    publisher=publisher,
                )
            )
            item.setData(Qt.ItemDataRole.UserRole, str(package.path))
            item.setToolTip(str(package.path))
            self.quarantine_view.addItem(item)
        if not self._quarantine_packages:
            item = QListWidgetItem(tr("ui.main.plugins_quarantine_empty"))
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.quarantine_view.addItem(item)

        self.plugin_errors_view.clear()
        for failure in self._plugin_failures:
            item = QListWidgetItem(
                tr(
                    "ui.main.plugins_error_line",
                    source=failure.source,
                    message=failure.message,
                )
            )
            item.setToolTip(failure.message)
            self.plugin_errors_view.addItem(item)
        if not self._plugin_failures:
            item = QListWidgetItem(tr("ui.main.plugins_errors_empty"))
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.plugin_errors_view.addItem(item)

        self.plugins_installed_chip.setText(
            tr("ui.main.plugins_chip_installed", count=len(self._plugin_list))
        )
        self.plugins_disabled_chip.setText(
            tr("ui.main.plugins_chip_disabled", count=len(self._disabled_plugins))
        )
        self.plugins_quarantine_chip.setText(
            tr("ui.main.plugins_chip_quarantine", count=len(self._quarantine_packages))
        )
        self.plugins_failed_chip.setText(
            tr("ui.main.plugins_chip_failed", count=len(self._plugin_failures))
        )
        self._update_plugin_buttons()

    # --- менеджер плагинов -----------------------------------------------------

    def choose_plugin_zip(self) -> None:
        """Открывает выбор zip-архива плагина."""
        path, _selected = QFileDialog.getOpenFileName(
            self,
            tr("ui.main.plugins_install"),
            "",
            tr("ui.main.plugins_zip_filter"),
        )
        if path:
            self.install_plugin_from_zip(Path(path))

    def install_plugin_files(self, files: list[str]) -> None:
        """Устанавливает архив, перетащенный на страницу плагинов."""
        if len(files) != 1:
            self._show_status(tr("ui.main.plugins_drop_single"), error=True)
            return
        self.install_plugin_from_zip(Path(files[0]))

    def install_plugin_from_zip(self, path: Path) -> None:
        """Проверяет архив в фоне, затем спрашивает решение о доверии."""
        if self._registry is None:
            self._show_status(tr("ui.main.plugins_registry_unavailable"), error=True)
            return
        self._set_busy(True)
        self._runner.run(
            lambda: inspect_plugin_zip(path),
            on_success=lambda result: self._confirm_plugin_install(path, result),
            on_error=self._task_failed,
        )

    def _confirm_plugin_install(self, path: Path, result: object) -> None:
        self._set_busy(False)
        if not isinstance(result, PackageInspection) or self._registry is None:
            return

        manifest = result.manifest
        allow_unsigned = self._config.allow_unsigned_plugins
        trust_publisher = False
        if result.signed:
            fingerprint = result.fingerprint or ""
            if not fingerprint:
                self._show_status(tr("error.plugin_package.public_key_invalid"), error=True)
                return
            if not self._trust_store.is_trusted(fingerprint):
                if not confirm(
                    self,
                    tr(
                        "ui.main.plugins_publisher_message",
                        title=manifest.title,
                        fingerprint=fingerprint,
                    ),
                    title=tr("ui.main.plugins_publisher_title"),
                ):
                    self._show_status(tr("ui.main.plugins_install_cancelled"))
                    return
                trust_publisher = True
        elif not allow_unsigned:
            if not confirm(
                self,
                tr("ui.main.plugins_unsigned_message", title=manifest.title),
                title=tr("ui.main.plugins_unsigned_title"),
            ):
                self._show_status(tr("ui.main.plugins_install_cancelled"))
                return
            allow_unsigned = True

        registry = self._registry
        trust_store = self._trust_store
        self._set_busy(True)
        self._runner.run(
            lambda: install_plugin_zip(
                path,
                registry.plugins_dir,
                trust_store,
                allow_unsigned=allow_unsigned,
                trust_publisher=trust_publisher,
            ),
            on_success=self._plugin_quarantined,
            on_error=self._task_failed,
        )

    def _plugin_quarantined(self, result: object) -> None:
        self._set_busy(False)
        package = result if isinstance(result, QuarantinedPackage) else None
        self._refresh_plugins_page()
        if package is None:
            return
        self.plugins_tabs.setCurrentWidget(self.quarantine_plugins_tab)
        self._select_item_by_data(self.quarantine_view, str(package.path))
        self._show_status(tr("ui.main.plugins_install_done", title=package.title))

    def activate_selected_plugin(self) -> None:
        """Переносит выбранный пакет из карантина в рабочий каталог."""
        package = self._selected_package()
        if package is None:
            self._show_status(tr("ui.main.plugins_no_selection"))
            return
        if not confirm(
            self,
            tr("ui.main.plugins_confirm_activate", title=package.title),
        ):
            return
        registry = self._registry
        if registry is None:
            self._show_status(tr("ui.main.plugins_registry_unavailable"), error=True)
            return

        def task() -> QuarantinedPackage:
            activate_package(package, registry.plugins_dir)
            registry.reload()
            return package

        self._set_busy(True)
        self._runner.run(task, on_success=self._plugin_activated, on_error=self._task_failed)

    def _plugin_activated(self, result: object) -> None:
        self._set_busy(False)
        self._apply_plugin_state()
        if isinstance(result, QuarantinedPackage):
            self._show_status(tr("ui.main.plugins_activated", title=result.title))

    def disable_selected_plugin(self) -> None:
        """Выключает выбранный установленный плагин."""
        plugin_id = self._selected_installed_id()
        if plugin_id is None:
            self._show_status(tr("ui.main.plugins_no_selection"))
            return
        plugin = self._plugins.get(plugin_id)
        title = plugin.title if plugin is not None else plugin_id
        if not confirm(self, tr("ui.main.plugins_confirm_disable", title=title)):
            return
        registry = self._registry
        if registry is None:
            self._show_status(tr("ui.main.plugins_registry_unavailable"), error=True)
            return
        self._set_busy(True)
        self._runner.run(
            lambda: registry.set_enabled(plugin_id, False),
            on_success=lambda _result: self._plugin_state_changed(
                tr("ui.main.plugins_disabled", title=title)
            ),
            on_error=self._task_failed,
        )

    def enable_selected_plugin(self) -> None:
        """Включает выбранный отключённый плагин."""
        plugin_id = self._selected_disabled_id()
        if plugin_id is None:
            self._show_status(tr("ui.main.plugins_no_selection"))
            return
        plugin = next(
            (item for item in self._disabled_plugins if item.plugin_id == plugin_id),
            None,
        )
        title = plugin.title if plugin is not None else plugin_id
        registry = self._registry
        if registry is None:
            self._show_status(tr("ui.main.plugins_registry_unavailable"), error=True)
            return
        self._set_busy(True)
        self._runner.run(
            lambda: registry.set_enabled(plugin_id, True),
            on_success=lambda _result: self._plugin_state_changed(
                tr("ui.main.plugins_enabled", title=title)
            ),
            on_error=self._task_failed,
        )

    def remove_selected_plugin(self) -> None:
        """Удаляет выбранный установленный плагин после подтверждения."""
        plugin_id = self._selected_installed_id()
        if plugin_id is None:
            self._show_status(tr("ui.main.plugins_no_selection"))
            return
        plugin = self._plugins.get(plugin_id)
        title = plugin.title if plugin is not None else plugin_id
        if not confirm(self, tr("ui.main.plugins_confirm_remove", title=title)):
            return
        registry = self._registry
        if registry is None:
            self._show_status(tr("ui.main.plugins_registry_unavailable"), error=True)
            return
        self._set_busy(True)
        self._runner.run(
            lambda: registry.remove(plugin_id),
            on_success=lambda _result: self._plugin_state_changed(
                tr("ui.main.plugins_removed", title=title)
            ),
            on_error=self._task_failed,
        )

    def remove_disabled_plugin(self) -> None:
        """Удаляет выбранный отключённый плагин."""
        plugin_id = self._selected_disabled_id()
        if plugin_id is None:
            self._show_status(tr("ui.main.plugins_no_selection"))
            return
        plugin = next(
            (item for item in self._disabled_plugins if item.plugin_id == plugin_id),
            None,
        )
        title = plugin.title if plugin is not None else plugin_id
        if not confirm(self, tr("ui.main.plugins_confirm_remove", title=title)):
            return
        registry = self._registry
        if registry is None:
            self._show_status(tr("ui.main.plugins_registry_unavailable"), error=True)
            return
        self._set_busy(True)
        self._runner.run(
            lambda: registry.remove_disabled(plugin_id),
            on_success=lambda _result: self._plugin_state_changed(
                tr("ui.main.plugins_removed", title=title)
            ),
            on_error=self._task_failed,
        )

    def discard_selected_package(self) -> None:
        """Удаляет выбранный пакет из карантина."""
        package = self._selected_package()
        if package is None:
            self._show_status(tr("ui.main.plugins_no_selection"))
            return
        if not confirm(self, tr("ui.main.plugins_confirm_discard", title=package.title)):
            return
        self._set_busy(True)
        self._runner.run(
            lambda: discard_package(package),
            on_success=lambda _result: self._discard_done(package),
            on_error=self._task_failed,
        )

    def _discard_done(self, package: QuarantinedPackage) -> None:
        self._set_busy(False)
        self._refresh_plugins_page()
        self._show_status(tr("ui.main.plugins_discarded", title=package.title))

    def reload_plugins(self) -> None:
        """Перечитывает каталог плагинов в фоне."""
        registry = self._registry
        if registry is None:
            self._show_status(tr("ui.main.plugins_registry_unavailable"), error=True)
            return
        self._set_busy(True)
        self._runner.run(
            registry.reload,
            on_success=lambda _result: self._plugin_state_changed(tr("ui.main.plugins_reloaded")),
            on_error=self._task_failed,
        )

    def open_plugins_folder(self) -> None:
        """Открывает каталог плагинов системным файловым менеджером."""
        path = self._registry.plugins_dir if self._registry is not None else default_plugins_dir()
        if not path.is_dir():
            self._show_status(tr("ui.main.plugins_open_failed", error=path), error=True)
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self._show_status(tr("ui.main.plugins_open_failed", error=path), error=True)

    def open_selected_plugin_folder(self) -> None:
        """Открывает каталог выбранного установленного плагина."""
        plugin_id = self._selected_installed_id()
        if plugin_id is None:
            self._show_status(tr("ui.main.plugins_no_selection"))
            return
        path = self._registry.source_dir(plugin_id) if self._registry is not None else None
        if path is None or not path.is_dir():
            self._show_status(tr("ui.main.plugins_source_missing", plugin_id=plugin_id), error=True)
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self._show_status(tr("ui.main.plugins_open_failed", error=path), error=True)

    def _plugin_state_changed(self, message: str) -> None:
        self._set_busy(False)
        self._apply_plugin_state()
        self._show_status(message)

    def _apply_plugin_state(self) -> None:
        if self._registry is not None:
            self._plugin_list = list(self._registry.plugins)
            self._plugins = {plugin.plugin_id: plugin for plugin in self._plugin_list}
            self._plugin_failures = list(self._registry.failures)
            self._service = self._make_service()
        self.refresh_folders()

    def _selected_installed_id(self) -> str | None:
        return self._selected_id(self.plugin_view)

    def _selected_disabled_id(self) -> str | None:
        return self._selected_id(self.disabled_plugin_view)

    @staticmethod
    def _selected_id(widget: QListWidget) -> str | None:
        item = widget.currentItem()
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return value if isinstance(value, str) else None

    def _selected_package(self) -> QuarantinedPackage | None:
        value = self._selected_id(self.quarantine_view)
        if value is None:
            return None
        for package in self._quarantine_packages:
            if str(package.path) == value:
                return package
        return None

    @staticmethod
    def _select_item_by_data(widget: QListWidget, value: str) -> None:
        for row in range(widget.count()):
            item = widget.item(row)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == value:
                widget.setCurrentRow(row)
                return

    def _update_plugin_buttons(self) -> None:
        enabled = not self._busy
        has_installed = self._selected_installed_id() is not None
        has_disabled = self._selected_disabled_id() is not None
        has_package = self._selected_package() is not None
        self.install_plugin_button.setEnabled(enabled)
        self.reload_plugins_button.setEnabled(enabled)
        self.open_plugins_folder_button.setEnabled(enabled)
        self.plugin_toggle_button.setEnabled(enabled and has_installed)
        self.remove_plugin_button.setEnabled(enabled and has_installed)
        self.open_plugin_folder_button.setEnabled(enabled and has_installed)
        self.enable_disabled_button.setEnabled(enabled and has_disabled)
        self.remove_disabled_button.setEnabled(enabled and has_disabled)
        self.activate_plugin_button.setEnabled(enabled and has_package)
        self.discard_plugin_button.setEnabled(enabled and has_package)

    def _show_table_menu(self, position: QPoint) -> None:
        row = self.table.rowAt(position.y())
        if row < 0:
            return
        self.table.selectRow(row)
        folder = self.selected_folder()
        menu = QMenu(self)
        edit_action = menu.addAction(tr("ui.common.edit"))
        scan_action = menu.addAction(tr("ui.main.scan"))
        conflicts_action = menu.addAction(tr("ui.main.conflicts_menu_folder"))
        versions_action = menu.addAction(tr("ui.main.versions_menu_folder"))

        mode_actions: dict[QAction, FolderMode] = {}
        mode_menu = menu.addMenu(tr("ui.main.folder_mode"))
        for mode in FolderMode:
            action = mode_menu.addAction(self._mode_label(mode))
            action.setCheckable(True)
            action.setChecked(folder is not None and FolderMode(folder.mode) is mode)
            mode_actions[action] = mode

        override_action: QAction | None = None
        revert_action: QAction | None = None
        if folder is not None and FolderMode(folder.mode) is FolderMode.SEND_ONLY:
            override_action = menu.addAction(tr("ui.main.override_folder"))
        if folder is not None and FolderMode(folder.mode) is FolderMode.RECEIVE_ONLY:
            revert_action = menu.addAction(tr("ui.main.revert_folder"))

        open_action = menu.addAction(tr("ui.main.open_folder"))
        copy_action = menu.addAction(tr("ui.main.copy_path"))
        menu.addSeparator()
        remove_action = menu.addAction(tr("ui.main.remove_folder"))
        chosen = menu.exec(self.table.viewport().mapToGlobal(position))
        if chosen is edit_action:
            self.edit_folder()
        elif chosen is scan_action:
            self.scan_folder()
        elif chosen is conflicts_action:
            self.open_conflicts(folder.folder_id if folder is not None else None)
        elif chosen is versions_action:
            self.open_versions(folder.folder_id if folder is not None else None)
        elif chosen in mode_actions:
            self.set_folder_mode(mode_actions[chosen])
        elif chosen is override_action:
            self.override_folder()
        elif chosen is revert_action:
            self.revert_folder()
        elif chosen is open_action:
            self.open_selected_folder()
        elif chosen is copy_action:
            self.copy_selected_path()
        elif chosen is remove_action:
            self.remove_folder()

    def open_selected_folder(self) -> None:
        """Открывает каталог выбранной папки системным файловым менеджером."""
        folder = self.selected_folder()
        if folder is None:
            self._show_status(tr("ui.main.no_selection"))
            return
        path = Path(folder.path).expanduser()
        if not path.is_dir():
            self._show_status(tr("ui.main.open_folder_failed", error=path), error=True)
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self._show_status(tr("ui.main.open_folder_failed", error=path), error=True)

    def copy_selected_path(self) -> None:
        """Копирует путь выбранной папки в буфер обмена."""
        folder = self.selected_folder()
        if folder is None:
            self._show_status(tr("ui.main.no_selection"))
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(folder.path)
        self._show_status(tr("ui.main.path_copied"))

    # --- проверки и действия ---------------------------------------------------

    def _on_selection_changed(self) -> None:
        self._checks_available = False
        self._actions_available = False
        self.checks_list.clear()
        self.actions_list.clear()
        self.results_list.clear()

        folder = self.selected_folder()
        if folder is None:
            placeholder = QListWidgetItem(tr("ui.main.no_selection"))
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.checks_list.addItem(placeholder)
            self.actions_list.addItem(QListWidgetItem(tr("ui.main.no_selection")))
            self.actions_list.item(0).setFlags(Qt.ItemFlag.NoItemFlags)
            self._update_buttons()
            return

        for plugin_id in folder.plugins:
            plugin = self._plugins.get(plugin_id)
            if plugin is None:
                continue
            try:
                registry = CheckRegistry(plugin)
                for check in registry.checks:
                    item = QListWidgetItem(
                        tr("ui.main.entry_line", plugin=plugin.title, title=check.title)
                    )
                    item.setData(Qt.ItemDataRole.UserRole, ("check", plugin_id, check.check_id))
                    self.checks_list.addItem(item)
                    self._checks_available = True
                for action in plugin.register_actions():
                    item = QListWidgetItem(
                        tr("ui.main.entry_line", plugin=plugin.title, title=action.title)
                    )
                    item.setData(Qt.ItemDataRole.UserRole, ("action", plugin_id, action.action_id))
                    self.actions_list.addItem(item)
                    self._actions_available = True
            except SyncMachineError as exc:
                self._show_status(str(exc), error=True)

        if not self._checks_available:
            placeholder = QListWidgetItem(tr("ui.main.no_checks"))
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.checks_list.addItem(placeholder)
        if not self._actions_available:
            placeholder = QListWidgetItem(tr("ui.main.no_actions"))
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.actions_list.addItem(placeholder)
        self._update_buttons()

    def _context(self, folder: FolderConfig, plugin_id: str) -> PluginContext:
        return PluginContext(
            folder_id=folder.folder_id,
            folder_path=Path(folder.path).expanduser(),
            folder_settings=folder.plugin_settings.get(plugin_id, {}),
            app_settings=self._config.plugin_settings.get(plugin_id, {}),
        )

    def _find_action(self, plugin_id: str, action_id: str) -> Action | None:
        plugin = self._plugins.get(plugin_id)
        if plugin is None:
            return None
        for action in plugin.register_actions():
            if action.action_id == action_id:
                return action
        return None

    def run_checks(self) -> None:
        """Выполняет проверки выбранной папки в фоне."""
        folder = self.selected_folder()
        if folder is None:
            self._show_status(tr("ui.main.no_selection"))
            return
        contexts = {plugin_id: self._context(folder, plugin_id) for plugin_id in folder.plugins}
        self._set_busy(True)
        self._runner.run(
            lambda: self._collect_checks(folder, contexts),
            on_success=self._checks_done,
            on_error=self._task_failed,
        )

    def _collect_checks(
        self,
        folder: FolderConfig,
        contexts: dict[str, PluginContext],
    ) -> tuple[CheckOutcome, ...]:
        outcomes: list[CheckOutcome] = []
        for plugin_id in folder.plugins:
            plugin = self._plugins.get(plugin_id)
            if plugin is None:
                continue
            report = CheckRegistry(plugin).run(contexts[plugin_id])
            outcomes.extend(report.outcomes)
        return tuple(outcomes)

    def _checks_done(self, result: object) -> None:
        self._set_busy(False)
        self.results_list.clear()
        outcomes: tuple[CheckOutcome, ...] = ()
        if isinstance(result, tuple):
            outcomes = tuple(item for item in result if isinstance(item, CheckOutcome))
        if not outcomes:
            self.results_list.addItem(QListWidgetItem(tr("ui.main.no_checks")))
            self._show_status(tr("ui.main.no_checks"))
            return
        for outcome in outcomes:
            mark = "✓" if outcome.ok else "✗"
            text = (
                tr(
                    "ui.main.check_line",
                    mark=mark,
                    title=outcome.title,
                    message=outcome.message,
                )
                if outcome.message
                else tr("ui.main.check_line_short", mark=mark, title=outcome.title)
            )
            self.results_list.addItem(QListWidgetItem(text))
        failures = sum(1 for outcome in outcomes if not outcome.ok)
        if failures:
            self._show_status(tr("ui.checks.failed", count=failures), error=True)
        else:
            self._show_status(tr("ui.checks.all_ok"))

    def run_action(self) -> None:
        """Спрашивает подтверждение и выполняет действие в фоне."""
        folder = self.selected_folder()
        item = self.actions_list.currentItem()
        if folder is None or item is None:
            self._show_status(tr("ui.main.no_selection"))
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple) or len(data) != 3:
            return
        _, plugin_id, action_id = data
        action = self._find_action(str(plugin_id), str(action_id))
        if action is None:
            return
        if not confirm(self, tr("ui.actions.confirm", title=action.title)):
            return
        context = self._context(folder, str(plugin_id))
        self._set_busy(True)
        self._runner.run(
            lambda: self._execute_action(action, context),
            on_success=self._action_done,
            on_error=self._task_failed,
        )

    def _execute_action(self, action: Action, context: PluginContext) -> str | None:
        try:
            return action.run(context)
        except CheckError as exc:
            details = "; ".join(
                tr("ui.main.check_detail", title=outcome.title, message=outcome.message)
                for outcome in exc.report.failures
                if outcome.message
            )
            if details:
                raise SyncMachineError(
                    tr("ui.main.action_blocked_details", error=exc, details=details)
                ) from exc
            raise SyncMachineError(tr("ui.main.action_blocked", error=exc)) from exc

    def _action_done(self, result: object) -> None:
        self._set_busy(False)
        if isinstance(result, str) and result.strip():
            self._show_status(tr("ui.main.action_done", result=result))
        else:
            self._show_status(tr("ui.main.action_done_short"))
        self.refresh_statuses()

    # --- операции с папками ----------------------------------------------------

    def add_folder(self) -> None:
        """Открывает диалог новой папки и применяет результат."""
        dialog = FolderDialog(self._plugin_list, self._peer_store.peers(), None, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.folder is None:
            return
        self._start_apply(dialog.folder)

    def edit_folder(self) -> None:
        """Открывает диалог выбранной папки и применяет изменения."""
        folder = self.selected_folder()
        if folder is None:
            self._show_status(tr("ui.main.no_selection"))
            return
        dialog = FolderDialog(self._plugin_list, self._peer_store.peers(), folder, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.folder is None:
            return
        self._start_apply(dialog.folder)

    def remove_folder(self) -> None:
        """Удаляет выбранную папку после подтверждения."""
        if self._text_input_focused():
            return
        folder = self.selected_folder()
        if folder is None:
            self._show_status(tr("ui.main.no_selection"))
            return
        message = (
            f"{tr('ui.dialogs.confirm_remove', name=folder.label)}\n\n{tr('ui.main.remove_note')}"
        )
        if not confirm(self, message):
            return
        self._set_busy(True)
        self._runner.run(
            lambda: self._delete_folder(folder),
            on_success=self._folder_removed,
            on_error=self._task_failed,
        )

    def _start_apply(self, folder: FolderConfig) -> None:
        self._set_busy(True)
        self._runner.run(
            lambda: self._apply_folder(folder),
            on_success=self._folder_saved,
            on_error=self._task_failed,
        )

    def _apply_folder(self, folder: FolderConfig) -> FolderConfig:
        self._service.apply_folder(folder)
        self._config.upsert_folder(folder)
        self._config.validate()
        save_config(self._config, self._config_path)
        return folder

    def _delete_folder(self, folder: FolderConfig) -> FolderConfig:
        self._service.remove_folder(folder.folder_id)
        self._config.remove_folder(folder.folder_id)
        save_config(self._config, self._config_path)
        return folder

    def _folder_saved(self, result: object) -> None:
        self._set_busy(False)
        folder = result if isinstance(result, FolderConfig) else None
        self.refresh_folders()
        if folder is not None:
            row = self._row_for(folder.folder_id)
            if row >= 0:
                self.table.selectRow(row)
            self._show_status(tr("ui.main.folder_saved", label=folder.label))
        self.refresh_statuses()

    def _folder_removed(self, result: object) -> None:
        self._set_busy(False)
        folder = result if isinstance(result, FolderConfig) else None
        self.refresh_folders()
        if folder is not None:
            self._show_status(tr("ui.main.folder_removed", label=folder.label))
        self.refresh_statuses()

    def set_folder_mode(self, mode: FolderMode) -> None:
        """Меняет локальный режим папки после подтверждения."""
        folder = self.selected_folder()
        if folder is None:
            self._show_status(tr("ui.main.no_selection"))
            return
        if FolderMode(folder.mode) is mode:
            return
        message = tr(
            "ui.main.mode_change_confirm",
            label=folder.label,
            mode=self._mode_label(mode),
        )
        if not confirm(self, message):
            return
        self._start_apply(replace(folder, mode=mode))

    def override_folder(self) -> None:
        """Отправляет локальные изменения папки ``sendonly``."""
        folder = self.selected_folder()
        if folder is None:
            self._show_status(tr("ui.main.no_selection"))
            return
        if FolderMode(folder.mode) is not FolderMode.SEND_ONLY:
            return
        if not confirm(self, tr("ui.main.override_confirm", label=folder.label)):
            return
        self._set_busy(True)
        self._runner.run(
            lambda: self._service.override_folder(folder.folder_id),
            on_success=lambda _result: self._changes_applied(
                tr("ui.main.override_done", label=folder.label)
            ),
            on_error=self._task_failed,
        )

    def revert_folder(self) -> None:
        """Отменяет локальные изменения папки ``receiveonly``."""
        folder = self.selected_folder()
        if folder is None:
            self._show_status(tr("ui.main.no_selection"))
            return
        if FolderMode(folder.mode) is not FolderMode.RECEIVE_ONLY:
            return
        if not confirm(self, tr("ui.main.revert_confirm", label=folder.label)):
            return
        self._set_busy(True)
        self._runner.run(
            lambda: self._service.revert_folder(folder.folder_id),
            on_success=lambda _result: self._changes_applied(
                tr("ui.main.revert_done", label=folder.label)
            ),
            on_error=self._task_failed,
        )

    def _changes_applied(self, message: str) -> None:
        self._set_busy(False)
        self._show_status(message)
        self.refresh_statuses()

    def scan_folder(self) -> None:
        """Просит Syncthing пересканировать выбранную папку."""
        folder = self.selected_folder()
        if folder is None:
            self._show_status(tr("ui.main.no_selection"))
            return
        client = self._client
        self._set_busy(True)
        self._runner.run(
            lambda: client.scan_folder(folder.folder_id),
            on_success=lambda _result: self._scan_done(),
            on_error=lambda message: self._scan_failed(message),
        )

    def _scan_done(self) -> None:
        self._set_busy(False)
        self._show_status(tr("ui.main.scan_started"))
        self.refresh_statuses()

    def _scan_failed(self, message: str) -> None:
        self._set_busy(False)
        self._show_status(tr("ui.main.scan_failed", error=message), error=True)
        self._notify_error(tr("ui.main.scan_failed", error=message))

    # --- конфликтные копии -----------------------------------------------------

    def open_conflicts(self, folder_id: str | None = None) -> None:
        """Ищет конфликтные копии в фоне и открывает диалог.

        Без ``folder_id`` проверяются все папки, с ним — только выбранная.
        """
        if self._conflict_task:
            return
        folders = tuple(self._config.folders)
        if not folders:
            self._show_status(tr("ui.main.no_folders"))
            return
        self._conflict_task = True
        self._set_busy(True)
        self._show_status(tr("ui.main.conflicts_scanning"))
        self._runner.run(
            lambda: scan_conflicts(folders, folder_id=folder_id),
            on_success=lambda report: self._conflicts_ready(report, folders, folder_id),
            on_error=self._conflicts_failed,
        )

    def _conflicts_ready(
        self,
        report: object,
        folders: tuple[FolderConfig, ...],
        folder_id: str | None,
    ) -> None:
        self._conflict_task = False
        self._set_busy(False)
        if not isinstance(report, ConflictScanReport):
            self._task_failed(tr("ui.error.unexpected", error=report))
            return
        if report.conflicts:
            self._show_status(tr("ui.main.conflicts_found", count=len(report.conflicts)))
        elif report.failures:
            self._show_status(
                tr(
                    "ui.main.conflicts_scan_failed",
                    error="; ".join(report.failures),
                ),
                error=True,
            )
        else:
            self._show_status(tr("ui.main.conflicts_none"))
        dialog = ConflictDialog(
            report,
            scanner=lambda: scan_conflicts(folders, folder_id=folder_id),
            parent=self,
        )
        dialog.resolved.connect(self._conflict_resolved)
        dialog.exec()

    def _conflicts_failed(self, message: str) -> None:
        self._conflict_task = False
        self._task_failed(tr("ui.main.conflicts_scan_failed", error=message))

    def _conflict_resolved(self, conflict: ConflictFile) -> None:
        self._show_status(tr("ui.conflicts.resolved", file=conflict.relative_path))

    # --- история версий --------------------------------------------------------

    def open_versions(self, folder_id: str | None = None) -> None:
        """Ищет прежние версии в фоне и открывает историю.

        Без ``folder_id`` проверяются все папки, с ним — только выбранная.
        """
        if self._version_task:
            return
        folders = tuple(self._config.folders)
        if not folders:
            self._show_status(tr("ui.main.no_folders"))
            return
        self._version_task = True
        self._set_busy(True)
        self._show_status(tr("ui.main.versions_scanning"))
        self._runner.run(
            lambda: scan_versions(folders, folder_id=folder_id),
            on_success=lambda report: self._versions_ready(report, folders, folder_id),
            on_error=self._versions_failed,
        )

    def _versions_ready(
        self,
        report: object,
        folders: tuple[FolderConfig, ...],
        folder_id: str | None,
    ) -> None:
        self._version_task = False
        self._set_busy(False)
        if not isinstance(report, VersionScanReport):
            self._task_failed(tr("ui.error.unexpected", error=report))
            return
        if report.versions:
            self._show_status(tr("ui.main.versions_found", count=len(report.versions)))
        elif report.failures:
            self._show_status(
                tr(
                    "ui.main.versions_scan_failed",
                    error="; ".join(report.failures),
                ),
                error=True,
            )
        else:
            self._show_status(tr("ui.main.versions_none"))
        dialog = VersionsDialog(
            report,
            scanner=lambda: scan_versions(folders, folder_id=folder_id),
            parent=self,
        )
        dialog.changed.connect(self._version_changed)
        dialog.exec()

    def _versions_failed(self, message: str) -> None:
        self._version_task = False
        self._task_failed(tr("ui.main.versions_scan_failed", error=message))

    def _version_changed(self, operation: str, version: object) -> None:
        if not isinstance(version, FileVersion):
            return
        key = "ui.versions.restored" if operation == "restore" else "ui.versions.deleted"
        self._show_status(tr(key, file=version.original_relative))

    # --- статусы Syncthing -----------------------------------------------------

    def refresh_statuses(self) -> None:
        """Запрашивает состояние папок у Syncthing в фоне."""
        if self._status_task:
            return
        if not self._config.folders:
            self._set_connection("unknown")
            return
        client = self._client
        folders = tuple(self._config.folders)
        self._status_task = True
        generation = self._status_generation
        self._runner.run(
            lambda: self._collect_statuses(client, folders),
            on_success=lambda result: self._statuses_ready(result, generation),
            on_error=lambda message: self._statuses_failed(message, generation),
        )

    def _collect_statuses(
        self,
        client: SyncthingApi,
        folders: tuple[FolderConfig, ...],
    ) -> _StatusSnapshot:
        statuses: dict[str, tuple[str, str, str]] = {}
        details: dict[str, FolderStatus] = {}
        first_error: str | None = None
        for folder in folders:
            try:
                status = client.folder_status(folder.folder_id)
            except SyncEngineError as exc:
                if first_error is None:
                    first_error = str(exc)
                statuses[folder.folder_id] = (tr("ui.status.unknown"), str(exc), "error")
                continue
            state = status.app_state()
            text = tr(_STATUS_KEYS.get(state, "ui.status.unknown"))
            tooltip = status.error_message or tr(
                "ui.main.status_tooltip",
                need=status.need_bytes,
                total=status.global_bytes,
            )
            mode = FolderMode(folder.mode)
            if mode is FolderMode.RECEIVE_ONLY and status.receive_only_changed_files:
                extra = tr(
                    "ui.main.status_receive_only_changed",
                    count=status.receive_only_changed_files,
                )
                tooltip = f"{tooltip}\n{extra}"
            elif mode is FolderMode.SEND_ONLY and (status.need_files or status.need_deletes):
                extra = tr(
                    "ui.main.status_remote_pending",
                    count=status.need_files + status.need_deletes,
                )
                tooltip = f"{tooltip}\n{extra}"
            statuses[folder.folder_id] = (text, tooltip, str(state))
            details[folder.folder_id] = status

        connections: dict[str, bool] | None = None
        try:
            connections = client.connections()
        except SyncEngineError as exc:
            if first_error is None:
                first_error = str(exc)
        return _StatusSnapshot(statuses, details, connections, first_error)

    def _statuses_ready(self, result: object, generation: int) -> None:
        if generation != self._status_generation:
            return
        self._status_task = False
        if not isinstance(result, _StatusSnapshot):
            return
        was_syncing = self._sync_active
        self._status_cache = dict(result.statuses)
        self._status_details = dict(result.details)
        self._peer_connections = result.connections
        self._last_status_at = datetime.now().strftime("%H:%M:%S")
        self._sync_active = self._any_syncing()
        error = result.error
        if isinstance(error, str) and error:
            self._set_connection("offline")
            if error != self._last_status_error:
                self._last_status_error = error
                self._notify_error(tr("ui.main.syncthing_unavailable", error=error))
            self._show_status(tr("ui.main.syncthing_unavailable", error=error), error=True)
        else:
            self._last_status_error = None
            self._set_connection("online")
        self.refresh_folders(preserve_details=True)
        if not error:
            self._notify_sync_transition(was_syncing)

    def _statuses_failed(self, message: str, generation: int) -> None:
        if generation != self._status_generation:
            return
        self._status_task = False
        self._peer_connections = None
        self._sync_active = False
        self._set_connection("offline")
        if message != self._last_status_error:
            self._last_status_error = message
            self._notify_error(message)
        self._show_status(message, error=True)
        self._update_sync_overview()

    def _any_syncing(self) -> bool:
        """Идёт ли сейчас передача хотя бы в одной папке."""
        return any(entry[2] == str(SyncState.SYNCING) for entry in self._status_cache.values())

    def _notify_sync_transition(self, was_syncing: bool) -> None:
        """Сообщает о старте и завершении обмена, если это включено."""
        if not self._config.sync_notifications or was_syncing == self._sync_active:
            return
        if self._sync_active:
            self.notifications.show_notification(
                tr("ui.notifications.sync_started"),
                tr("ui.notifications.sync_started_detail"),
            )
        else:
            self.notifications.show_notification(
                tr("ui.notifications.sync_done"),
                tr("ui.notifications.sync_done_detail"),
            )

    def _set_connection(self, state: str) -> None:
        self._connection_state = state
        if state == "online":
            text = tr("ui.main.connection_online")
            name = "syncOnline"
        elif state == "offline":
            text = tr("ui.main.connection_offline")
            name = "syncOffline"
        else:
            text = tr("ui.main.connection_unknown")
            name = "syncUnknown"
        self.connection_label.setText(text)
        self.connection_label.setObjectName(name)
        self.connection_label.style().unpolish(self.connection_label)
        self.connection_label.style().polish(self.connection_label)
        self._update_sync_overview()

    # --- прочие окна -----------------------------------------------------------

    def _settings_saved(self, result: object) -> None:
        if isinstance(result, AppConfig):
            self._apply_config(result)

    def _apply_config(self, config: AppConfig) -> None:
        locale_changed = get_locale() != self._locale
        self._config = config
        self._syncmeta_root = (
            Path(config.syncmeta_dir).expanduser() if config.syncmeta_dir is not None else None
        )
        self._client = self._client_factory(config.syncthing)
        self._service = self._make_service()
        self.peers_panel.set_syncthing(config.syncthing)
        self._palette = resolve_theme(config.theme)
        self._apply_theme()
        if locale_changed:
            self._locale = get_locale()
            self._reload_for_locale()
        else:
            self.refresh_folders()
            self.refresh_statuses()
        self._show_status(tr("ui.settings.saved"))

    def _reload_for_locale(self) -> None:
        """Перестраивает интерфейс, чтобы все подписи получили новый язык.

        Qt не переводит уже созданные виджеты автоматически, поэтому окно
        собирается заново из тех же данных. Выбранная папка, фильтры и
        вкладки сохраняются.
        """
        selected = self.selected_folder_id()
        search = self.search_edit.text()
        status_filter = self.status_filter_combo.currentData()
        sort_key = self.sort_combo.currentData()
        log_level = self.log_level_combo.currentData()
        log_search = self.log_search_edit.text()
        plugin_tab = self.plugins_tabs.currentIndex()
        drawer_open = self.drawer.is_open

        self.setUpdatesEnabled(False)
        old_central = self.takeCentralWidget()
        if old_central is not None:
            old_central.deleteLater()
        self.statusBar().removeWidget(self.status_label)
        self.status_label.deleteLater()

        self._status_cache.clear()
        self._status_details.clear()
        self._peer_connections = None
        self._last_status_at = None
        self._sync_active = False
        self._status_generation += 1
        self._status_task = False

        self._build_ui()
        self.setWindowTitle(tr("ui.main.title"))

        self.search_edit.blockSignals(True)
        self.status_filter_combo.blockSignals(True)
        self.sort_combo.blockSignals(True)
        self.search_edit.setText(search)
        self._select_combo_data(self.status_filter_combo, status_filter)
        self._select_combo_data(self.sort_combo, sort_key)
        self.search_edit.blockSignals(False)
        self.status_filter_combo.blockSignals(False)
        self.sort_combo.blockSignals(False)

        self.log_level_combo.blockSignals(True)
        self.log_search_edit.blockSignals(True)
        self._select_combo_data(self.log_level_combo, log_level)
        self.log_search_edit.setText(log_search)
        self.log_level_combo.blockSignals(False)
        self.log_search_edit.blockSignals(False)
        self.plugins_tabs.setCurrentIndex(plugin_tab)
        if self._log_paused:
            self.log_pause_button.setText(tr("ui.main.log_resume"))

        self._set_connection(self._connection_state)
        self.refresh_folders()
        self.refresh_statuses()
        self._refresh_log_view()
        self.show_section(self._section)
        if selected is not None:
            row = self._row_for(selected)
            if row >= 0:
                self.table.selectRow(row)
        if drawer_open:
            self.open_settings_drawer()
        self.setUpdatesEnabled(True)

    @staticmethod
    def _select_combo_data(combo: QComboBox, value: object) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _make_service(self) -> FolderService:
        return FolderService(
            self._peer_store,
            self._plugin_list,
            self._client,
            self._identity,
            syncmeta_root=self._syncmeta_root,
        )

    def _ensure_syncmeta(self) -> None:
        self._runner.run(
            self._service.ensure_syncmeta,
            on_success=lambda _result: self.refresh_statuses(),
            on_error=self._task_failed,
        )

    def reconcile_startup(self) -> None:
        """Приводит Syncthing и ``_syncmeta`` в соответствие с конфигурацией."""
        folders = tuple(self._config.folders)
        self._set_busy(True)
        self._runner.run(
            lambda: self._service.reconcile(folders),
            on_success=self._reconcile_done,
            on_error=self._reconcile_failed,
        )

    def _reconcile_done(self, _result: object) -> None:
        self._set_busy(False)
        self._show_status(tr("ui.main.reconciled"))
        self.refresh_statuses()

    def _reconcile_failed(self, message: str) -> None:
        self._task_failed(message)
        self.refresh_statuses()

    def report_plugin_failures(self, failures: Sequence[PluginFailure]) -> None:
        """Показывает ошибки загрузки плагинов, не останавливая приложение."""
        self._plugin_failures = list(failures)
        for failure in failures:
            self.notifications.show_notification(
                tr("ui.main.plugin_failed", source=failure.source),
                failure.message,
            )
        self._refresh_plugins_page()

    # --- журнал ----------------------------------------------------------------

    def open_log(self) -> None:
        """Открывает файл журнала системным приложением."""
        path = paths.app_log_path()
        if not path.is_file():
            self._show_status(tr("ui.main.log_open_failed", error=path), error=True)
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self._show_status(tr("ui.main.log_open_failed", error=path), error=True)

    def _load_log_tail(self) -> None:
        path = paths.app_log_path()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return
        except OSError as exc:
            logger.warning(tr("ui.main.log_open_failed", error=exc))
            return
        self._raw_log_lines = text.splitlines()[-_LOG_TAIL_LINES:]
        self._refresh_log_view()

    def _append_log(self, text: str) -> None:
        self._raw_log_lines.append(text)
        if len(self._raw_log_lines) > _LOG_MAX_LINES:
            del self._raw_log_lines[: len(self._raw_log_lines) - _LOG_MAX_LINES]
        if not self._log_paused and self._log_line_matches(text):
            self.log_view.appendPlainText(text)

    def _refresh_log_view(self) -> None:
        if self._log_paused:
            return
        lines = [line for line in self._raw_log_lines if self._log_line_matches(line)]
        self.log_view.setPlainText("\n".join(lines))

    def _log_line_matches(self, line: str) -> bool:
        query = self.log_search_edit.text().strip().casefold()
        if query and query not in line.casefold():
            return False
        level = self.log_level_combo.currentData()
        if not isinstance(level, str) or level in {"all", "debug"}:
            return True
        if level == "info":
            return " DEBUG " not in line
        if level == "warning":
            return any(marker in line for marker in (" WARNING ", " ERROR ", " CRITICAL "))
        if level == "error":
            return any(marker in line for marker in (" ERROR ", " CRITICAL "))
        return True

    def _toggle_log_pause(self) -> None:
        self._log_paused = not self._log_paused
        self.log_pause_button.setText(
            tr("ui.main.log_resume") if self._log_paused else tr("ui.main.log_pause")
        )
        if not self._log_paused:
            self._refresh_log_view()

    def _clear_log(self) -> None:
        self._raw_log_lines.clear()
        self.log_view.clear()

    # --- оформление ------------------------------------------------------------

    def _apply_theme(self) -> None:
        palette = resolve_theme(self._config.theme)
        self._palette = palette
        stylesheet = build_stylesheet(
            palette,
            self._config.accent,
            self._config.colorblind,
        )
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setStyleSheet(stylesheet)

    def _restore_geometry(self) -> None:
        value = self._config.window_geometry
        if not value:
            return
        try:
            data = QByteArray.fromBase64(value.encode("ascii"))
            if not self.restoreGeometry(data):
                logger.warning(tr("log.window.geometry_invalid"))
        except (ValueError, UnicodeEncodeError):
            logger.warning(tr("log.window.geometry_invalid"))

    # --- служебное -------------------------------------------------------------

    def _update_buttons(self) -> None:
        enabled = not self._busy
        has_selection = self.selected_folder_id() is not None
        self.add_button.setEnabled(enabled)
        self.refresh_button.setEnabled(enabled)
        self.edit_button.setEnabled(enabled and has_selection)
        self.remove_button.setEnabled(enabled and has_selection)
        self.scan_button.setEnabled(enabled and has_selection)
        self.conflicts_button.setEnabled(enabled)
        self.versions_button.setEnabled(enabled)
        self.run_checks_button.setEnabled(enabled and has_selection and self._checks_available)
        self.run_action_button.setEnabled(
            enabled
            and has_selection
            and self._actions_available
            and self.actions_list.currentItem() is not None
        )
        self._update_plugin_buttons()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_buttons()

    def _show_status(self, message: str, *, error: bool = False) -> None:
        self.status_label.setText(message)
        color = status_color("error", self._palette, self._config.colorblind) if error else ""
        self.status_label.setStyleSheet(f"color: {color};" if color else "")

    def _notify_error(self, message: str) -> None:
        self.notifications.show_notification(tr("ui.common.error"), message)

    def _task_failed(self, message: str) -> None:
        self._set_busy(False)
        self._show_status(message, error=True)
        self._notify_error(message)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Сохраняет геометрию и снимает обработчик журнала."""
        self._timer.stop()
        self._detach_log_handler()
        self._save_window_state()
        super().closeEvent(event)

    def _save_window_state(self) -> None:
        if self._config_path is None:
            return
        try:
            self._config.window_geometry = self.saveGeometry().toBase64().toStdString()
            self._config.last_section = self._section
            save_config(self._config, self._config_path)
        except SyncMachineError as exc:
            logger.warning(tr("log.window.save_failed", error=exc))

    def _detach_log_handler(self) -> None:
        if self._log_handler is None:
            return
        logging.getLogger().removeHandler(self._log_handler)
        self._log_handler.close()
        self._log_handler = None


__all__ = ["MainWindow", "QtLogHandler"]
