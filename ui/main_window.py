"""Главное окно: боковая навигация, папки, пиры, плагины и журнал.

Долгие операции — обновление статусов Syncthing, сохранение и удаление папки,
проверки и действия плагинов — идут через ``TaskRunner``. Журнал подписан на
стандартный ``logging`` и получает записи сигналом из рабочих потоков.
Настройки открываются справа выдвижной панелью; это единственный путь к ним.
Пиры управляются прямо на левой вкладке «Пиры».
"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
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
    QIcon,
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
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core import paths
from core.bootstrap import BootstrapConfig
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
from core.sync_engine import (
    ConnectionStats,
    DeviceConnection,
    FolderNeed,
    FolderStatus,
    PendingDevice,
    PendingFolder,
    SyncState,
    SyncthingClient,
)
from core.syncthing_manager import SyncthingManager
from core.versions import FileVersion, VersionScanReport, scan_versions
from ui.async_task import TaskRunner
from ui.conflicts_dialog import ConflictDialog
from ui.folder_dialog import FolderDialog, folder_mode_label, versioning_summary
from ui.folder_panels import FolderPeersPanel, FolderPluginsPanel
from ui.formatting import format_bytes
from ui.notifications import NotificationStack, confirm
from ui.peers_dialog import PeersPanel
from ui.settings_drawer import SettingsDrawer
from ui.sync_activity import SyncActivityPanel
from ui.sync_overview import SyncOverview
from ui.table_sizing import configure_table_sizing, fit_table_columns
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

_SECTIONS = ("folders", "peers", "plugins", "log", "activity", "notifications")
_SECTION_INDEX = {
    "folders": 0,
    "peers": 1,
    "plugins": 2,
    "log": 3,
    "activity": 4,
    "notifications": 5,
}


def _device_key(device_id: str) -> str:
    """Приводит device ID к виду без разделителей для сравнения."""
    return device_id.strip().replace("-", "").replace(" ", "").upper()


def _asset_path(name: str) -> Path | None:
    """Находит файл ресурса и в исходниках, и в собранном приложении."""
    frozen = getattr(sys, "_MEIPASS", None)
    roots = [Path(frozen)] if frozen else []
    roots.append(Path(__file__).resolve().parents[1])
    for root in roots:
        candidate = root / "assets" / name
        if candidate.is_file():
            return candidate
    return None


@dataclass(frozen=True)
class _StatusSnapshot:
    """Снимок состояния папок и сети, собранный в рабочем потоке."""

    statuses: dict[str, tuple[str, str, str]]
    details: dict[str, FolderStatus]
    connections: dict[str, bool] | None
    error: str | None
    device_stats: ConnectionStats | None = None
    needs: dict[str, FolderNeed] = field(default_factory=dict)
    pending_devices: tuple[PendingDevice, ...] = ()
    pending_folders: tuple[PendingFolder, ...] = ()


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
        bootstrap_config: BootstrapConfig | None = None,
        syncthing_manager: SyncthingManager | None = None,
        refresh_interval_ms: int = 15_000,
        activity_refresh_interval_ms: int = 2_000,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._bootstrap = bootstrap_config
        self._syncthing = syncthing_manager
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
        self._status_refresh_pending = False
        self._conflict_task = False
        self._version_task = False
        self._folder_versions_task = False
        self._folder_versions_folder: str | None = None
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
        self._device_stats: ConnectionStats | None = None
        self._folder_needs: dict[str, FolderNeed] = {}
        self._pending_devices: tuple[PendingDevice, ...] = ()
        self._pending_folders: tuple[PendingFolder, ...] = ()
        self._paused = False
        self._traffic: tuple[int, int, float] | None = None
        self._speed_in: float | None = None
        self._speed_out: float | None = None
        self._pending_share: tuple[str, tuple[str, ...]] | None = None
        self._activity_refresh_interval_ms = max(0, activity_refresh_interval_ms)
        self._service_busy = False
        self._startup_deadline = 0.0
        self._startup_check_pending = False
        self._shutting_down = False
        self._force_quit = False
        self._tray: QSystemTrayIcon | None = None
        self._tray_menu: QMenu | None = None
        self._tray_open_action: QAction | None = None
        self._tray_quit_action: QAction | None = None
        self._tray_hint_shown = False
        self._folder_columns_user_sized = False
        self._fitting_columns = False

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

        self._timer = QTimer(self)
        if refresh_interval_ms > 0:
            self._timer.timeout.connect(self.refresh_statuses)
            self._timer.start(refresh_interval_ms)

        self._activity_timer = QTimer(self)
        if self._activity_refresh_interval_ms > 0:
            self._activity_timer.setInterval(self._activity_refresh_interval_ms)
            self._activity_timer.timeout.connect(self._auto_refresh_activity)

        self._startup_timer = QTimer(self)
        self._startup_timer.setInterval(500)
        self._startup_timer.timeout.connect(self._poll_startup)

        self._setup_tray()

        self.refresh_folders()
        if self._syncthing is None:
            self.refresh_statuses()
        else:
            self._set_connection("starting")
        self.show_section(self._section)
        if config.last_section == "settings":
            QTimer.singleShot(0, self.open_settings_drawer)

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

        self.stack = QStackedWidget(content)
        self.folders_page = self._build_folders_page()
        self.peers_page = self._build_peers_page()
        self.plugins_page = self._build_plugins_page()
        self.log_page = self._build_log_page()
        self.activity_page = self._build_activity_page()
        self.notifications_page = self._build_notifications_page()
        for page in (
            self.folders_page,
            self.peers_page,
            self.plugins_page,
            self.log_page,
            self.activity_page,
            self.notifications_page,
        ):
            self.stack.addWidget(page)
        content_layout.addWidget(self.stack, 1)
        outer.addWidget(content, 1)

        self.notifications.layout_changed.connect(self._update_notification_badge)

        self.drawer = SettingsDrawer(
            self._config,
            self._plugin_list,
            self._identity,
            central,
            client_factory=self._client_factory,
            config_path=self._config_path,
            bootstrap_config=self._bootstrap,
        )
        self.drawer.saved.connect(self._settings_saved)
        self.drawer.relocated.connect(self._data_relocated)
        outer.addWidget(self.drawer)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        self.statusBar().addWidget(self.status_label, 1)

        self._update_notification_badge()
        self._update_buttons()

    def _build_notifications_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)

        header = QHBoxLayout()
        title = QLabel(tr("ui.main.notifications"), page)
        title.setObjectName("pageTitle")
        self.notifications_count_label = QLabel("", page)
        self.notifications_count_label.setObjectName("chip")
        self.notifications_clear_button = QPushButton(tr("ui.notifications.clear"), page)
        self.notifications_clear_button.clicked.connect(self._clear_notifications)
        header.addWidget(title)
        header.addSpacing(12)
        header.addWidget(self.notifications_count_label)
        header.addStretch(1)
        header.addWidget(self.notifications_clear_button)
        layout.addLayout(header)

        hint = QLabel(tr("ui.notifications.hint"), page)
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.notifications_scroll = QScrollArea(page)
        self.notifications_scroll.setWidgetResizable(True)
        self.notifications_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.notifications = NotificationStack(
            self.notifications_scroll,
            max_visible=200,
            auto_dismiss=False,
            max_width=None,
        )
        self.notifications_scroll.setWidget(self.notifications)
        layout.addWidget(self.notifications_scroll, 1)
        return page

    def _update_notification_badge(self) -> None:
        """Обновляет число уведомлений рядом с пунктом бокового меню."""
        if not hasattr(self, "notifications"):
            return
        count = self.notifications.count()
        base = tr("ui.main.nav_notifications")
        if hasattr(self, "nav_notifications"):
            self.nav_notifications.setText(f"{base} ({count})" if count else base)
        if hasattr(self, "notifications_count_label"):
            self.notifications_count_label.setText(
                tr("ui.notifications.count", count=count) if count else tr("ui.notifications.empty")
            )
        if hasattr(self, "notifications_clear_button"):
            self.notifications_clear_button.setEnabled(count > 0)

    def _clear_notifications(self) -> None:
        """Убирает все уведомления из списка."""
        self.notifications.clear()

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
        self.nav_activity = self._nav_button(sidebar, tr("ui.main.nav_activity"), "activity")
        self.nav_notifications = self._nav_button(
            sidebar,
            tr("ui.main.nav_notifications"),
            "notifications",
        )
        self.nav_peers = self._nav_button(sidebar, tr("ui.main.nav_peers"), "peers")
        self.nav_plugins = self._nav_button(sidebar, tr("ui.main.nav_plugins"), "plugins")
        self.nav_log = self._nav_button(sidebar, tr("ui.main.nav_log"), "log")
        for button in (
            self.nav_folders,
            self.nav_activity,
            self.nav_notifications,
            self.nav_peers,
            self.nav_plugins,
            self.nav_log,
        ):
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

        self.service_start_button = QPushButton(tr("ui.main.service_start"), sidebar)
        self.service_start_button.setToolTip(tr("ui.main.service_start_tooltip"))
        self.service_start_button.clicked.connect(self.start_service)
        self.service_stop_button = QPushButton(tr("ui.main.service_stop"), sidebar)
        self.service_stop_button.setToolTip(tr("ui.main.service_stop_tooltip"))
        self.service_stop_button.clicked.connect(self.stop_service)
        service_row = QHBoxLayout()
        service_row.setContentsMargins(0, 0, 0, 0)
        service_row.setSpacing(4)
        service_row.addWidget(self.service_start_button)
        service_row.addWidget(self.service_stop_button)
        layout.addLayout(service_row)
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
        configure_table_sizing(
            self.table,
            widths={0: 160, 1: 220, 2: 130, 3: 110, 4: 130, 5: 100, 6: 140},
            minimum_section=70,
        )
        self.table.horizontalHeader().sectionResized.connect(self._folder_column_resized)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.itemDoubleClicked.connect(lambda _item: self.edit_folder())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_menu)
        layout.addWidget(self.table, 4)

        self.folder_tabs = QTabWidget(page)

        checks_tab = QWidget(self.folder_tabs)
        checks_layout = QVBoxLayout(checks_tab)
        checks_layout.setContentsMargins(0, 6, 0, 0)
        self.checks_list = QListWidget(checks_tab)
        self.run_checks_button = QPushButton(tr("ui.checks.run"), checks_tab)
        self.run_checks_button.clicked.connect(self.run_checks)
        checks_layout.addWidget(self.checks_list, 1)
        checks_layout.addWidget(self.run_checks_button)
        self.folder_tabs.addTab(checks_tab, tr("ui.checks.title"))

        action_tab = QWidget(self.folder_tabs)
        actions_layout = QVBoxLayout(action_tab)
        actions_layout.setContentsMargins(0, 6, 0, 0)
        self.actions_list = QListWidget(action_tab)
        self.actions_list.itemSelectionChanged.connect(self._update_buttons)
        self.run_action_button = QPushButton(tr("ui.actions.run"), action_tab)
        self.run_action_button.clicked.connect(self.run_action)
        actions_layout.addWidget(self.actions_list, 1)
        actions_layout.addWidget(self.run_action_button)
        self.folder_tabs.addTab(action_tab, tr("ui.folder_tabs.action"))

        results_tab = QWidget(self.folder_tabs)
        results_layout = QVBoxLayout(results_tab)
        results_layout.setContentsMargins(0, 6, 0, 0)
        self.results_list = QListWidget(results_tab)
        results_layout.addWidget(self.results_list)
        self.folder_tabs.addTab(results_tab, tr("ui.main.results"))

        self.versions_tab = QWidget(self.folder_tabs)
        versions_layout = QVBoxLayout(self.versions_tab)
        versions_layout.setContentsMargins(0, 6, 0, 0)
        versions_hint = QLabel(tr("ui.folder_versions.hint"), self.versions_tab)
        versions_hint.setObjectName("hint")
        versions_hint.setWordWrap(True)
        self.folder_versions_list = QListWidget(self.versions_tab)
        self.folder_versions_list.itemDoubleClicked.connect(
            lambda _item: self.open_versions(self.selected_folder_id())
        )
        self.folder_versions_status = QLabel("", self.versions_tab)
        self.folder_versions_status.setWordWrap(True)
        self.folder_versions_refresh_button = QPushButton(
            tr("ui.folder_versions.refresh"),
            self.versions_tab,
        )
        self.folder_versions_refresh_button.clicked.connect(
            lambda: self._ensure_folder_versions(force=True)
        )
        self.folder_versions_open_button = QPushButton(
            tr("ui.folder_versions.open"),
            self.versions_tab,
        )
        self.folder_versions_open_button.clicked.connect(
            lambda: self.open_versions(self.selected_folder_id())
        )
        versions_buttons = QHBoxLayout()
        versions_buttons.addWidget(self.folder_versions_refresh_button)
        versions_buttons.addWidget(self.folder_versions_open_button)
        versions_buttons.addStretch(1)
        versions_layout.addWidget(versions_hint)
        versions_layout.addWidget(self.folder_versions_list, 1)
        versions_layout.addWidget(self.folder_versions_status)
        versions_layout.addLayout(versions_buttons)
        self._versions_tab_index = self.folder_tabs.addTab(
            self.versions_tab,
            tr("ui.folder_tabs.versions"),
        )

        self.peers_tab = FolderPeersPanel(self.folder_tabs)
        self._peers_tab_index = self.folder_tabs.addTab(
            self.peers_tab,
            tr("ui.folder_tabs.peers"),
        )

        self.plugins_tab = QWidget(self.folder_tabs)
        plugins_layout = QVBoxLayout(self.plugins_tab)
        plugins_layout.setContentsMargins(0, 6, 0, 0)
        self.folder_plugins_hint = QLabel(tr("ui.folder_plugins.hint"), self.plugins_tab)
        self.folder_plugins_hint.setObjectName("hint")
        self.folder_plugins_hint.setWordWrap(True)
        self.folder_plugins_panel = FolderPluginsPanel(self.plugins_tab)
        plugins_layout.addWidget(self.folder_plugins_hint)
        plugins_layout.addWidget(self.folder_plugins_panel, 1)
        self.folder_tabs.addTab(self.plugins_tab, tr("ui.folder_tabs.plugins"))

        self.folder_tabs.currentChanged.connect(self._folder_tab_changed)
        layout.addWidget(self.folder_tabs, 3)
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

        self.requests_group = QGroupBox(tr("ui.main.requests_title"), page)
        requests_layout = QVBoxLayout(self.requests_group)
        self.requests_hint = QLabel(tr("ui.main.requests_hint"), self.requests_group)
        self.requests_hint.setObjectName("hint")
        self.requests_hint.setWordWrap(True)
        requests_layout.addWidget(self.requests_hint)
        self.requests_list = QListWidget(self.requests_group)
        self.requests_list.setMaximumHeight(112)
        self.requests_list.currentItemChanged.connect(lambda *_: self._update_requests_buttons())
        requests_layout.addWidget(self.requests_list)
        request_buttons = QHBoxLayout()
        self.request_accept_button = QPushButton(tr("ui.main.request_accept"), self.requests_group)
        self.request_accept_button.setObjectName("primary")
        self.request_dismiss_button = QPushButton(
            tr("ui.main.request_dismiss"), self.requests_group
        )
        self.requests_refresh_button = QPushButton(
            tr("ui.main.requests_refresh"), self.requests_group
        )
        self.request_accept_button.clicked.connect(self.accept_request)
        self.request_dismiss_button.clicked.connect(self.dismiss_request)
        self.requests_refresh_button.clicked.connect(self.refresh_statuses)
        request_buttons.addWidget(self.request_accept_button)
        request_buttons.addWidget(self.request_dismiss_button)
        request_buttons.addStretch(1)
        request_buttons.addWidget(self.requests_refresh_button)
        requests_layout.addLayout(request_buttons)
        self.requests_group.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.requests_group.setVisible(False)
        layout.addWidget(self.requests_group)

        self.peers_panel = PeersPanel(
            self._peer_store,
            self._identity,
            self._config.syncthing,
            page,
            client_factory=self._client_factory,
        )
        self.peers_panel.changed.connect(self._peers_changed)
        self.peers_panel.removed.connect(self._peer_device_removed)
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

    def _build_activity_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.activity_panel = SyncActivityPanel(page)
        self.activity_panel.refresh_requested.connect(self.refresh_statuses)
        self.activity_panel.toggle_global_pause.connect(self.toggle_global_pause)
        self.activity_panel.folder_pause_requested.connect(self.set_folder_paused)
        layout.addWidget(self.activity_panel, 1)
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
            "activity": self.nav_activity,
            "notifications": self.nav_notifications,
            "peers": self.nav_peers,
            "plugins": self.nav_plugins,
            "log": self.nav_log,
        }[section]
        button.setChecked(True)
        if section == "log":
            self._refresh_log_view()
        elif section == "activity":
            self._update_activity()
            if self._activity_refresh_interval_ms > 0:
                self._activity_timer.start()
            if self._connection_state == "online" and not self._status_task:
                self.refresh_statuses()
        else:
            self._activity_timer.stop()

    def _focus_search(self) -> None:
        self.show_section("folders")
        self.search_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_edit.selectAll()

    def _text_input_focused(self) -> bool:
        widget = QApplication.focusWidget()
        return isinstance(widget, (QLineEdit, QPlainTextEdit))

    def open_settings_drawer(self) -> None:
        """Открывает или закрывает правую панель настроек."""
        self.drawer.set_config(self._config)
        self.drawer.toggle()

    def _data_relocated(self, target: object) -> None:
        """Сообщает, что новый каталог данных заработает после перезапуска."""
        self.notifications.show_notification(
            tr("ui.main.data_relocated_title"),
            tr("ui.main.data_relocated_message", path=str(target)),
            severity="warning",
        )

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
        self._fit_folder_columns()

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

    def _folder_column_resized(self, *_args: object) -> None:
        """Запоминает, что пользователь сам выставил ширину столбцов."""
        if not self._fitting_columns:
            self._folder_columns_user_sized = True

    def _fit_folder_columns(self) -> None:
        """Подбирает ширину столбцов папок, пока пользователь её не менял."""
        if self._folder_columns_user_sized:
            return
        self._fitting_columns = True
        try:
            fit_table_columns(self.table, minimum=70, maximum=420)
            self.table.setColumnWidth(4, max(self.table.columnWidth(4), 130))
        finally:
            self._fitting_columns = False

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
            names.append(peer.display_name if peer is not None else login)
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
        self._drop_stale_peer_links()
        self.refresh_folders()
        self._ensure_syncmeta()

    def _drop_stale_peer_links(self) -> None:
        """Убирает из папок ссылки на удалённых пиров.

        Иначе сохранение такой папки упадёт на проверке доверия, хотя пир уже
        удалён из хранилища. Устройства, принятые напрямую из Syncthing, не
        трогаем: у них может не быть записи пира.
        """
        logins = {peer.login for peer in self._peer_store.peers()}
        changed = False
        for folder in tuple(self._config.folders):
            peers = tuple(login for login in folder.peers if login in logins)
            if peers == folder.peers:
                continue
            self._config.upsert_folder(replace(folder, peers=peers))
            changed = True
        if changed:
            try:
                save_config(self._config, self._config_path)
            except SyncMachineError as exc:
                logger.warning(tr("ui.settings.save_failed", error=exc))

    def _peer_device_removed(self, peer: object) -> None:
        """Убирает устройство удалённого пира из списков папок приложения."""
        if not isinstance(peer, Peer) or not peer.syncthing_device_id:
            return
        key = _device_key(peer.syncthing_device_id)
        changed = False
        for folder in tuple(self._config.folders):
            remote = tuple(device for device in folder.remote_devices if _device_key(device) != key)
            if remote == folder.remote_devices:
                continue
            self._config.upsert_folder(replace(folder, remote_devices=remote))
            changed = True
        if changed:
            try:
                save_config(self._config, self._config_path)
            except SyncMachineError as exc:
                logger.warning(tr("ui.settings.save_failed", error=exc))

    # --- запросы Syncthing ------------------------------------------------------

    def _refresh_requests(self) -> None:
        """Показывает устройства и папки, которые ждут решения."""
        if not hasattr(self, "requests_list"):
            return
        self.requests_list.blockSignals(True)
        self.requests_list.clear()
        for device in self._pending_devices:
            peer = self._peer_store.get_by_device_id(device.device_id)
            if peer is None:
                text = tr(
                    "ui.main.request_device_unknown",
                    name=device.display_name,
                    address=device.address or "—",
                )
            else:
                text = tr(
                    "ui.main.request_device_known",
                    name=peer.display_name,
                    login=peer.login,
                )
            item = QListWidgetItem(text)
            item.setData(
                Qt.ItemDataRole.UserRole,
                {
                    "kind": "device",
                    "device_id": device.device_id,
                    "name": peer.display_name if peer is not None else device.display_name,
                    "peer_login": peer.login if peer is not None else None,
                },
            )
            item.setToolTip(device.device_id)
            self.requests_list.addItem(item)
        for folder in self._pending_folders:
            devices = ", ".join(
                self._peer_name_for_device(device_id) for device_id in folder.offerer_ids
            )
            item = QListWidgetItem(
                tr("ui.main.request_folder", label=folder.label, devices=devices)
            )
            item.setData(
                Qt.ItemDataRole.UserRole,
                {
                    "kind": "folder",
                    "folder_id": folder.folder_id,
                    "label": folder.label,
                    "devices": list(folder.offerer_ids),
                },
            )
            item.setToolTip(folder.folder_id)
            self.requests_list.addItem(item)
        self.requests_list.blockSignals(False)
        count = self.requests_list.count()
        row_height = self.requests_list.sizeHintForRow(0) if count else 0
        if row_height <= 0:
            row_height = 26
        frame = 2 * self.requests_list.frameWidth()
        self.requests_list.setMaximumHeight(min(112, count * row_height + frame + 2))
        self.requests_list.viewport().update()
        self.requests_group.setVisible(count > 0)
        if count:
            self.requests_hint.setText(tr("ui.main.requests_count", count=count))
        self._update_requests_buttons()

    def _selected_request(self) -> dict[str, object] | None:
        item = self.requests_list.currentItem()
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        return dict(data) if isinstance(data, dict) else None

    def _update_requests_buttons(self) -> None:
        if not hasattr(self, "request_accept_button"):
            return
        data = self._selected_request()
        enabled = not self._busy and data is not None
        self.request_accept_button.setEnabled(enabled)
        self.request_dismiss_button.setEnabled(enabled)
        self.requests_refresh_button.setEnabled(not self._busy)
        kind = data.get("kind") if data is not None else None
        peer_login = data.get("peer_login") if data is not None else None
        if kind == "device":
            if isinstance(peer_login, str) and peer_login:
                self.request_accept_button.setText(tr("ui.main.request_accept_trust"))
                self.request_accept_button.setToolTip(tr("ui.main.request_accept_trust_hint"))
            else:
                self.request_accept_button.setText(tr("ui.main.request_accept_device"))
                self.request_accept_button.setToolTip(tr("ui.main.request_accept_device_hint"))
            self.request_dismiss_button.setText(tr("ui.main.request_skip_device"))
            self.request_dismiss_button.setToolTip(tr("ui.main.request_skip_device_hint"))
        elif kind == "folder":
            self.request_accept_button.setText(tr("ui.main.request_accept_folder"))
            self.request_accept_button.setToolTip(tr("ui.main.request_accept_folder_hint"))
            self.request_dismiss_button.setText(tr("ui.main.request_skip_folder"))
            self.request_dismiss_button.setToolTip(tr("ui.main.request_skip_folder_hint"))
        else:
            self.request_accept_button.setText(tr("ui.main.request_accept"))
            self.request_accept_button.setToolTip("")
            self.request_dismiss_button.setText(tr("ui.main.request_dismiss"))
            self.request_dismiss_button.setToolTip("")

    def accept_request(self) -> None:
        """Принимает выбранное устройство или предложенную папку."""
        data = self._selected_request()
        if data is None:
            return
        if data.get("kind") == "device":
            peer_login = data.get("peer_login")
            self._accept_device(
                str(data["device_id"]),
                str(data["name"]),
                peer_login if isinstance(peer_login, str) else None,
            )
        elif data.get("kind") == "folder":
            self._accept_folder(
                str(data["folder_id"]),
                str(data["label"]),
                self._request_devices(data),
            )

    @staticmethod
    def _request_devices(data: dict[str, object]) -> tuple[str, ...]:
        raw = data.get("devices")
        if not isinstance(raw, list):
            return ()
        return tuple(str(item) for item in raw)

    def _peer_name_for_device(self, device_id: str) -> str:
        """Понятное имя пира по device ID или сам ID, если пир неизвестен."""
        peer = self._peer_store.get_by_device_id(device_id)
        return peer.display_name if peer is not None else device_id

    def _accept_device(
        self,
        device_id: str,
        name: str,
        peer_login: str | None = None,
    ) -> None:
        client = self._client
        self._set_busy(True)
        self._runner.run(
            lambda: self._do_accept_device(client, device_id, name, peer_login),
            on_success=lambda _result: self._request_done(
                tr(
                    "ui.main.request_device_trusted_done"
                    if peer_login
                    else "ui.main.request_device_accepted",
                    name=name,
                )
            ),
            on_error=self._task_failed,
        )

    def _do_accept_device(
        self,
        client: SyncthingApi,
        device_id: str,
        name: str,
        peer_login: str | None,
    ) -> None:
        client.ensure_device(device_id, name)
        dismiss = getattr(client, "dismiss_pending_device", None)
        if callable(dismiss):
            dismiss(device_id)
        if peer_login:
            peer = self._peer_store.get(peer_login)
            if peer is not None and peer.status is not PeerStatus.TRUSTED:
                self._peer_store.trust(peer_login)

    def _accept_folder(
        self,
        folder_id: str,
        label: str,
        devices: tuple[str, ...],
    ) -> None:
        dialog = FolderDialog(
            self._plugin_list,
            self._peer_store.peers(),
            None,
            self,
            remote_devices=devices,
            description=tr(
                "ui.main.share_description",
                devices=", ".join(devices),
            ),
            folder_id=folder_id,
            initial_label=label,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.folder is None:
            return
        self._pending_share = (folder_id, devices)
        self._start_apply(dialog.folder)

    def dismiss_request(self) -> None:
        """Отклоняет выбранное устройство или предложение папки."""
        data = self._selected_request()
        if data is None:
            return
        if data.get("kind") == "device":
            self._dismiss_device(str(data["device_id"]))
        elif data.get("kind") == "folder":
            self._dismiss_folder(
                str(data["folder_id"]),
                self._request_devices(data),
            )

    def _dismiss_device(self, device_id: str) -> None:
        client = self._client
        dismiss = getattr(client, "dismiss_pending_device", None)
        if not callable(dismiss):
            self._show_status(tr("ui.main.requests_unsupported"), error=True)
            return
        self._set_busy(True)
        self._runner.run(
            lambda: dismiss(device_id),
            on_success=lambda _result: self._request_done(tr("ui.main.request_dismissed")),
            on_error=self._task_failed,
        )

    def _dismiss_folder(self, folder_id: str, devices: tuple[str, ...]) -> None:
        client = self._client
        dismiss = getattr(client, "dismiss_pending_folder", None)
        if not callable(dismiss):
            self._show_status(tr("ui.main.requests_unsupported"), error=True)
            return
        self._set_busy(True)

        def run() -> None:
            for device in devices:
                dismiss(folder_id, device)

        self._runner.run(
            run,
            on_success=lambda _result: self._request_done(tr("ui.main.request_dismissed")),
            on_error=self._task_failed,
        )

    def _request_done(self, message: str) -> None:
        self._set_busy(False)
        self._show_status(message)
        self.peers_panel.refresh()
        self._refresh_peers_page()
        self.refresh_statuses()

    def _dismiss_share_offers(self, folder_id: str, devices: tuple[str, ...]) -> None:
        """Убирает предложения папки после успешного принятия."""
        client = self._client

        def run() -> None:
            dismiss = getattr(client, "dismiss_pending_folder", None)
            if not callable(dismiss):
                return
            for device in devices:
                dismiss(folder_id, device)

        self._runner.run(
            run,
            on_success=lambda _result: self.refresh_statuses(),
            on_error=lambda message: logger.warning(
                "Не удалось убрать предложение папки: %s", message
            ),
        )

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
            self._refresh_folder_tabs()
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
        self._refresh_folder_tabs()
        self._update_buttons()

    def _folder_tab_changed(self, index: int) -> None:
        """Догружает данные, которые нужны только на открытой вкладке."""
        if index == self._versions_tab_index:
            self._ensure_folder_versions()
        elif index == self._peers_tab_index:
            self._update_folder_panels()

    def _refresh_folder_tabs(self) -> None:
        """Обновляет вкладки пиров, плагинов и версий для выбранной папки."""
        self._update_folder_panels()
        self._update_folder_plugins()
        self._reset_folder_versions()
        if self.folder_tabs.currentIndex() == self._versions_tab_index:
            self._ensure_folder_versions()

    def _update_folder_plugins(self) -> None:
        folder = self.selected_folder()
        entries: list[tuple[str, str, str]] = []
        if folder is not None:
            for plugin_id in folder.plugins:
                plugin = self._plugins.get(plugin_id)
                if plugin is None:
                    entries.append((plugin_id, tr("ui.folder_plugins.missing"), plugin_id))
                else:
                    entries.append((plugin.title, "", plugin_id))
        self.folder_plugins_panel.set_plugins(entries)

    def _update_folder_panels(self) -> None:
        """Передаёт вкладке пиров состояние подключений и очередь папки."""
        folder = self.selected_folder()
        if folder is None:
            self.peers_tab.set_data(
                peers=(),
                connections=None,
                stats=None,
                need=None,
                status=None,
                speed_in=None,
                speed_out=None,
            )
            return
        peers: list[tuple[str, str]] = []
        for login in folder.peers:
            peer = self._peer_store.get(login)
            if peer is None or not peer.syncthing_device_id:
                continue
            peers.append((peer.display_name, peer.syncthing_device_id))
        for device_id in folder.remote_devices:
            name = self._peer_name_for_device(device_id) or device_id
            peers.append((name, device_id))
        self.peers_tab.set_data(
            peers=peers,
            connections=self._peer_connections,
            stats=self._device_stats,
            need=self._folder_needs.get(folder.folder_id),
            status=self._status_details.get(folder.folder_id),
            speed_in=self._speed_in,
            speed_out=self._speed_out,
        )

    def _reset_folder_versions(self) -> None:
        self._folder_versions_folder = None
        self.folder_versions_list.clear()
        self.folder_versions_status.clear()

    def _ensure_folder_versions(self, *, force: bool = False) -> None:
        """Ищет версии выбранной папки в фоне, если они ещё не загружены."""
        folder = self.selected_folder()
        if folder is None:
            self._reset_folder_versions()
            self.folder_versions_status.setText(tr("ui.main.no_selection"))
            return
        if not force and self._folder_versions_folder == folder.folder_id:
            return
        if self._folder_versions_task:
            return
        self._folder_versions_task = True
        self.folder_versions_status.setText(tr("ui.folder_versions.loading"))
        selected = (folder,)
        self._runner.run(
            lambda: scan_versions(selected),
            on_success=lambda report: self._folder_versions_ready(folder.folder_id, report),
            on_error=self._folder_versions_failed,
        )

    def _folder_versions_ready(self, folder_id: str, result: object) -> None:
        self._folder_versions_task = False
        if not isinstance(result, VersionScanReport):
            self._folder_versions_failed(tr("ui.error.unexpected", error=result))
            return
        current = self.selected_folder()
        if current is None or current.folder_id != folder_id:
            self._folder_versions_folder = None
            if self.folder_tabs.currentIndex() == self._versions_tab_index:
                self._ensure_folder_versions()
            return
        self.folder_versions_list.clear()
        for version in result.versions:
            text = tr(
                "ui.folder_versions.line",
                file=version.original_relative,
                time=datetime.fromtimestamp(version.version_time).strftime("%Y-%m-%d %H:%M"),
                size=format_bytes(version.size),
            )
            item = QListWidgetItem(text)
            item.setToolTip(str(version.original_path))
            self.folder_versions_list.addItem(item)
        self._folder_versions_folder = folder_id
        if result.failures:
            self.folder_versions_status.setText(
                tr("ui.folder_versions.failed", error="; ".join(result.failures))
            )
        elif result.versions:
            self.folder_versions_status.setText(
                tr("ui.folder_versions.found", count=len(result.versions))
            )
        else:
            self.folder_versions_status.setText(tr("ui.folder_versions.empty"))

    def _folder_versions_failed(self, message: str) -> None:
        self._folder_versions_task = False
        self.folder_versions_status.setText(tr("ui.folder_versions.error", error=message))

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
            pending = self._pending_share
            if pending is not None and pending[0] == folder.folder_id:
                self._pending_share = None
                self._dismiss_share_offers(pending[0], pending[1])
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
        self._folder_versions_folder = None
        if self.folder_tabs.currentIndex() == self._versions_tab_index:
            self._ensure_folder_versions(force=True)

    # --- статусы Syncthing -----------------------------------------------------

    def refresh_statuses(self) -> None:
        """Запрашивает состояние папок у Syncthing в фоне."""
        if self._connection_state in ("starting", "stopping"):
            return
        if self._status_task:
            self._status_refresh_pending = True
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
        needs: dict[str, FolderNeed] = {}
        first_error: str | None = None
        fetch_need = getattr(client, "folder_need", None)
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
            if callable(fetch_need):
                try:
                    needs[folder.folder_id] = fetch_need(folder.folder_id)
                except SyncEngineError as exc:
                    logger.debug("Не удалось прочитать очередь файлов: %s", exc)

        connections: dict[str, bool] | None = None
        device_stats: ConnectionStats | None = None
        fetch_stats = getattr(client, "connection_stats", None)
        if callable(fetch_stats):
            try:
                device_stats = fetch_stats()
                connections = {
                    device_id: info.connected for device_id, info in device_stats.devices.items()
                }
            except SyncEngineError as exc:
                if first_error is None:
                    first_error = str(exc)
        if connections is None:
            try:
                connections = client.connections()
            except SyncEngineError as exc:
                if first_error is None:
                    first_error = str(exc)

        pending_devices: tuple[PendingDevice, ...] = ()
        fetch_devices = getattr(client, "pending_devices", None)
        if callable(fetch_devices):
            try:
                pending_devices = tuple(fetch_devices())
            except SyncEngineError as exc:
                logger.debug("Не удалось прочитать ожидающие устройства: %s", exc)

        pending_folders: tuple[PendingFolder, ...] = ()
        fetch_folders = getattr(client, "pending_folders", None)
        if callable(fetch_folders):
            try:
                pending_folders = tuple(fetch_folders())
            except SyncEngineError as exc:
                logger.debug("Не удалось прочитать предложенные папки: %s", exc)

        return _StatusSnapshot(
            statuses,
            details,
            connections,
            first_error,
            device_stats,
            needs,
            pending_devices,
            pending_folders,
        )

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
        self._device_stats = result.device_stats
        self._folder_needs = dict(result.needs)
        self._pending_devices = result.pending_devices
        self._pending_folders = result.pending_folders
        if result.device_stats is not None:
            self._update_speeds(result.device_stats)
            if result.device_stats.devices:
                self._paused = all(info.paused for info in result.device_stats.devices.values())
        else:
            self._speed_in = None
            self._speed_out = None
            self._traffic = None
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
        self._refresh_requests()
        self._update_activity()
        self._update_folder_panels()
        if not error:
            self._notify_sync_transition(was_syncing)
        self._run_pending_status_refresh()

    def _update_speeds(self, stats: ConnectionStats) -> None:
        """Считает скорость по приросту счётчиков между опросами."""
        now = time.monotonic()
        total_in = stats.total_in_bytes
        total_out = stats.total_out_bytes
        previous = self._traffic
        if previous is not None:
            prev_in, prev_out, prev_at = previous
            elapsed = now - prev_at
            if elapsed > 0:
                if total_in >= prev_in:
                    self._speed_in = (total_in - prev_in) / elapsed
                if total_out >= prev_out:
                    self._speed_out = (total_out - prev_out) / elapsed
        self._traffic = (total_in, total_out, now)

    def _statuses_failed(self, message: str, generation: int) -> None:
        if generation != self._status_generation:
            return
        self._status_task = False
        self._peer_connections = None
        self._device_stats = None
        self._folder_needs = {}
        self._pending_devices = ()
        self._pending_folders = ()
        self._speed_in = None
        self._speed_out = None
        self._traffic = None
        self._sync_active = False
        self._set_connection("offline")
        if message != self._last_status_error:
            self._last_status_error = message
            self._notify_error(message)
        self._show_status(message, error=True)
        self._refresh_requests()
        self._update_activity()
        self._update_folder_panels()
        self._update_sync_overview()
        self._run_pending_status_refresh()

    def _run_pending_status_refresh(self) -> None:
        """Повторяет опрос, если он был запрошен во время прошлого опроса."""
        if self._status_refresh_pending:
            self._status_refresh_pending = False
            self.refresh_statuses()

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
        elif state == "starting":
            text = tr("ui.main.connection_starting")
            name = "syncUnknown"
        elif state == "stopping":
            text = tr("ui.main.connection_stopping")
            name = "syncUnknown"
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
        self._update_service_buttons()
        self._update_sync_overview()

    # --- пауза и подробности обмена --------------------------------------------

    def toggle_global_pause(self) -> None:
        """Ставит на паузу или возобновляет весь обмен."""
        paused = not self._paused
        client = self._client
        action = getattr(client, "pause_device" if paused else "resume_device", None)
        if not callable(action):
            self._show_status(tr("ui.main.pause_unsupported"), error=True)
            return
        self._set_busy(True)
        self._runner.run(
            action,
            on_success=lambda _result: self._pause_done(paused),
            on_error=self._task_failed,
        )

    def _pause_done(self, paused: bool) -> None:
        self._set_busy(False)
        self._paused = paused
        self._show_status(tr("ui.main.paused") if paused else tr("ui.main.resumed"))
        self._update_activity()
        self.refresh_statuses()

    def set_folder_paused(self, folder_id: str, paused: bool) -> None:
        """Ставит на паузу одну папку или снова включает её."""
        folder = self._config.get_folder(folder_id)
        if folder is None:
            return
        client = self._client
        if not callable(getattr(client, "set_folder_paused", None)):
            self._show_status(tr("ui.main.pause_unsupported"), error=True)
            return
        self._set_busy(True)
        self._runner.run(
            lambda: self._apply_folder_pause(client, folder, paused),
            on_success=self._folder_pause_done,
            on_error=self._task_failed,
        )

    def _apply_folder_pause(
        self,
        client: SyncthingApi,
        folder: FolderConfig,
        paused: bool,
    ) -> FolderConfig:
        setter = getattr(client, "set_folder_paused", None)
        if not callable(setter):
            raise SyncEngineError(tr("error.sync.folder_pause_unsupported"))
        setter(folder.folder_id, paused)
        updated = replace(folder, paused=paused)
        self._config.upsert_folder(updated)
        save_config(self._config, self._config_path)
        return updated

    def _folder_pause_done(self, result: object) -> None:
        self._set_busy(False)
        if isinstance(result, FolderConfig):
            key = "ui.main.folder_paused" if result.paused else "ui.main.folder_resumed"
            self._show_status(tr(key, label=result.label))
        self.refresh_folders()
        self.refresh_statuses()

    def _update_activity(self) -> None:
        """Передаёт панели синхронизации последний снимок состояния."""
        if not hasattr(self, "activity_panel"):
            return
        connections: dict[str, DeviceConnection] | None = None
        if self._device_stats is not None:
            connections = dict(self._device_stats.devices)
        peer_names: dict[str, str] = {}
        for peer in self._peer_store.peers():
            if peer.syncthing_device_id:
                peer_names[peer.syncthing_device_id] = peer.display_name
                peer_names[_device_key(peer.syncthing_device_id)] = peer.display_name
        self.activity_panel.set_data(
            folders=self._config.folders,
            statuses=self._status_details,
            needs=self._folder_needs,
            connections=connections,
            speed_in=self._speed_in,
            speed_out=self._speed_out,
            paused=self._paused,
            updated_at=self._last_status_at or "—",
            peer_names=peer_names,
        )

    def _auto_refresh_activity(self) -> None:
        """Обновляет открытый раздел синхронизации не чаще заданного интервала."""
        if self._connection_state in ("starting", "stopping"):
            return
        self.refresh_statuses()

    # --- управляемая служба Syncthing ------------------------------------------

    def begin_managed_startup(self) -> None:
        """Начинает ждать готовности Syncthing, не показывая ошибку сразу."""
        if self._syncthing is None:
            self.reconcile_startup()
            return
        self._start_ready_wait()

    def _start_ready_wait(self) -> None:
        manager = self._syncthing
        if manager is None or self._shutting_down:
            return
        timeout = float(getattr(manager, "startup_timeout", 30.0))
        self._startup_deadline = time.monotonic() + timeout
        self._startup_check_pending = False
        self._set_connection("starting")
        self._startup_timer.start()
        self._poll_startup()

    def _poll_startup(self) -> None:
        """Проверяет готовность Syncthing в фоне и обновляет статус."""
        manager = self._syncthing
        if manager is None or self._shutting_down or self._startup_check_pending:
            return
        if not bool(manager.is_running()):
            self._startup_timer.stop()
            self._startup_failed(tr("ui.main.startup_process_exited"))
            return
        if time.monotonic() >= self._startup_deadline:
            self._startup_timer.stop()
            timeout = int(float(getattr(manager, "startup_timeout", 30.0)))
            self._startup_failed(tr("ui.main.startup_failed", seconds=timeout))
            return
        self._startup_check_pending = True
        self._runner.run(
            manager.is_ready,
            on_success=self._startup_checked,
            on_error=lambda _message: self._startup_checked(False),
        )

    def _startup_checked(self, result: object) -> None:
        self._startup_check_pending = False
        manager = self._syncthing
        if manager is None or self._shutting_down:
            return
        if result is True:
            self._startup_timer.stop()
            self._set_connection("online")
            self.refresh_statuses()
            self.reconcile_startup()
            return
        if not bool(manager.is_running()):
            self._startup_timer.stop()
            self._startup_failed(tr("ui.main.startup_process_exited"))

    def _startup_failed(self, message: str) -> None:
        self._reset_status_snapshot()
        self._set_connection("offline")
        self.refresh_folders()
        self._show_status(message, error=True)
        self._notify_error(message)

    def start_service(self) -> None:
        """Запускает управляемый Syncthing из интерфейса."""
        manager = self._syncthing
        if manager is None or self._service_busy:
            return
        if self._connection_state == "online":
            return
        self._service_busy = True
        self._set_connection("starting")
        self._update_buttons()
        self._show_status(tr("ui.main.service_starting"))
        self._runner.run(
            lambda: manager.start(wait=False),
            on_success=self._service_started,
            on_error=self._service_start_failed,
        )

    def _service_started(self, _result: object) -> None:
        self._service_busy = False
        self._update_buttons()
        self._show_status(tr("ui.main.service_started"))
        self._start_ready_wait()

    def _service_start_failed(self, message: str) -> None:
        self._service_busy = False
        self._set_connection("offline")
        self._update_buttons()
        self._show_status(tr("ui.main.service_start_failed", error=message), error=True)
        self._notify_error(tr("ui.main.service_start_failed", error=message))

    def stop_service(self) -> None:
        """Останавливает управляемый Syncthing из интерфейса."""
        manager = self._syncthing
        if manager is None or self._service_busy:
            return
        self._service_busy = True
        self._startup_timer.stop()
        self._set_connection("stopping")
        self._update_buttons()
        self._show_status(tr("ui.main.service_stopping"))
        self._runner.run(
            manager.stop,
            on_success=self._service_stopped,
            on_error=self._service_stop_failed,
        )

    def _service_stopped(self, _result: object) -> None:
        self._service_busy = False
        self._reset_status_snapshot()
        self._set_connection("offline")
        self.refresh_folders()
        self._show_status(tr("ui.main.service_stopped"))

    def _service_stop_failed(self, message: str) -> None:
        manager = self._syncthing
        self._service_busy = False
        running = manager is not None and bool(manager.is_running())
        self._set_connection("online" if running else "offline")
        self._update_buttons()
        self._show_status(tr("ui.main.service_stop_failed", error=message), error=True)
        self._notify_error(tr("ui.main.service_stop_failed", error=message))

    def _reset_status_snapshot(self) -> None:
        """Сбрасывает сведения об обмене после остановки службы."""
        self._status_generation += 1
        self._status_task = False
        self._status_refresh_pending = False
        self._status_cache.clear()
        self._status_details.clear()
        self._peer_connections = None
        self._device_stats = None
        self._folder_needs.clear()
        self._pending_devices = ()
        self._pending_folders = ()
        self._speed_in = None
        self._speed_out = None
        self._traffic = None
        self._last_status_at = None
        self._sync_active = False
        self._refresh_requests()
        self._update_activity()
        self._update_sync_overview()

    # --- значок в области уведомлений -------------------------------------------

    def _setup_tray(self) -> None:
        """Создаёт значок и меню трея, если платформа их поддерживает."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon_file = _asset_path("icon.png")
        icon = QIcon(str(icon_file)) if icon_file is not None else QIcon()
        tray = QSystemTrayIcon(icon, self)
        tray.setToolTip(tr("ui.tray.tooltip"))
        menu = QMenu(self)
        open_action = menu.addAction(tr("ui.tray.open"))
        open_action.triggered.connect(self.show_from_tray)
        quit_action = menu.addAction(tr("ui.tray.quit"))
        quit_action.triggered.connect(self.quit_from_tray)
        tray.setContextMenu(menu)
        tray.activated.connect(self._tray_activated)
        tray.show()
        self._tray = tray
        self._tray_menu = menu
        self._tray_open_action = open_action
        self._tray_quit_action = quit_action
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setQuitOnLastWindowClosed(False)

    def show_from_tray(self) -> None:
        """Показывает окно поверх остальных приложений."""
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_from_tray(self) -> None:
        """Полностью закрывает приложение из меню трея."""
        self._force_quit = True
        self.close()

    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show_from_tray()

    def _hide_to_tray(self) -> None:
        """Скрывает окно, оставляя приложение и синхронизацию работать."""
        self._save_window_state()
        self.hide()
        if self._tray is not None and not self._tray_hint_shown:
            self._tray.showMessage(
                tr("ui.tray.hidden_title"),
                tr("ui.tray.hidden_message"),
                QSystemTrayIcon.MessageIcon.Information,
                4000,
            )
            self._tray_hint_shown = True

    def _ask_close_action(self) -> str:
        """Спрашивает, свернуть приложение в трей или закрыть полностью."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("ui.close.ask_title"))
        box.setText(tr("ui.close.ask_text"))
        tray_button = box.addButton(tr("ui.close.tray"), QMessageBox.ButtonRole.AcceptRole)
        quit_button = box.addButton(tr("ui.close.quit"), QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(tr("ui.close.cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(tray_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is tray_button:
            return "tray"
        if clicked is quit_button:
            return "quit"
        return "cancel"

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
        folder_tab = self.folder_tabs.currentIndex()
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
        self._device_stats = None
        self._folder_needs.clear()
        self._pending_devices = ()
        self._pending_folders = ()
        self._speed_in = None
        self._speed_out = None
        self._traffic = None
        self._pending_share = None
        self._last_status_at = None
        self._sync_active = False
        self._status_generation += 1
        self._status_task = False
        self._status_refresh_pending = False
        self._folder_versions_task = False
        self._folder_versions_folder = None

        self._build_ui()
        self.setWindowTitle(tr("ui.main.title"))
        if self._tray is not None:
            self._tray.setToolTip(tr("ui.tray.tooltip"))
            if self._tray_open_action is not None:
                self._tray_open_action.setText(tr("ui.tray.open"))
            if self._tray_quit_action is not None:
                self._tray_quit_action.setText(tr("ui.tray.quit"))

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
        self.folder_tabs.setCurrentIndex(folder_tab)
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
                severity="error",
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
            self.log_view.appendPlainText(self._decorate_log_line(text))

    def _refresh_log_view(self) -> None:
        if self._log_paused:
            return
        replacements = self._log_replacements()
        lines = [
            self._decorate_log_line(line, replacements)
            for line in self._raw_log_lines
            if self._log_line_matches(line)
        ]
        self.log_view.setPlainText("\n".join(lines))

    def _log_replacements(self) -> list[tuple[str, str]]:
        """Готовит замены ID папок и пиров на понятные названия.

        Длинные токены идут первыми, чтобы короткий идентификатор не испортил
        уже подставленное имя другого объекта.
        """
        replacements: dict[str, str] = {}
        for folder in self._config.folders:
            if folder.folder_id and folder.label.strip() and folder.label != folder.folder_id:
                replacements[folder.folder_id] = f"{folder.label} ({folder.folder_id})"
        for peer in self._peer_store.peers():
            name = peer.display_name.strip()
            if not name:
                continue
            device_id = peer.syncthing_device_id
            if device_id:
                if name != device_id:
                    replacements[device_id] = f"{name} ({device_id})"
                compact = _device_key(device_id)
                if compact != device_id and name != compact:
                    replacements[compact] = f"{name} ({compact})"
            if peer.login and name != peer.login:
                replacements[peer.login] = f"{name} ({peer.login})"
        return sorted(replacements.items(), key=lambda item: len(item[0]), reverse=True)

    def _decorate_log_line(
        self,
        line: str,
        replacements: list[tuple[str, str]] | None = None,
    ) -> str:
        """Дополняет строку журнала именами папок и пиров рядом с их ID."""
        pairs = replacements if replacements is not None else self._log_replacements()
        for token, replacement in pairs:
            if token in line:
                line = line.replace(token, replacement)
        return line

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
        if hasattr(self, "folder_versions_refresh_button"):
            self.folder_versions_refresh_button.setEnabled(enabled and has_selection)
            self.folder_versions_open_button.setEnabled(enabled)
        self._update_plugin_buttons()
        self._update_requests_buttons()
        self._update_service_buttons()

    def _update_service_buttons(self) -> None:
        """Включает кнопки службы по текущему состоянию подключения."""
        if not hasattr(self, "service_start_button"):
            return
        managed = self._syncthing is not None
        self.service_start_button.setVisible(managed)
        self.service_stop_button.setVisible(managed)
        if not managed:
            return
        state = self._connection_state
        busy = self._service_busy
        self.service_start_button.setEnabled(not busy and state in ("offline", "unknown"))
        self.service_stop_button.setEnabled(not busy and state in ("online", "starting"))

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_buttons()

    def _show_status(self, message: str, *, error: bool = False) -> None:
        self.status_label.setText(message)
        color = status_color("error", self._palette, self._config.colorblind) if error else ""
        self.status_label.setStyleSheet(f"color: {color};" if color else "")

    def _notify_error(self, message: str) -> None:
        self.notifications.show_notification(
            tr("ui.common.error"),
            message,
            severity="error",
        )

    def _task_failed(self, message: str) -> None:
        self._set_busy(False)
        self._show_status(message, error=True)
        self._notify_error(message)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Сворачивает окно в трей или полностью закрывает приложение."""
        if not self._force_quit and self._tray is not None:
            mode = self._config.close_mode
            if mode == "tray":
                self._hide_to_tray()
                event.ignore()
                return
            if mode == "ask":
                action = self._ask_close_action()
                if action == "tray":
                    self._hide_to_tray()
                    event.ignore()
                    return
                if action != "quit":
                    event.ignore()
                    return
        self._shutdown()
        super().closeEvent(event)

    def _shutdown(self) -> None:
        """Останавливает управляемый Syncthing и отпускает ресурсы окна."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self._startup_timer.stop()
        self._activity_timer.stop()
        self._timer.stop()
        self._status_generation += 1
        self._detach_log_handler()
        self._save_window_state()
        if self._tray is not None:
            self._tray.hide()
        if self._syncthing is not None:
            try:
                self._syncthing.stop()
            except Exception:  # noqa: BLE001 - закрытие не должно падать из-за службы
                logger.exception(tr("log.syncthing_process.stop_failed"))
        if self._tray is not None:
            app = QApplication.instance()
            if isinstance(app, QApplication):
                app.quit()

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
