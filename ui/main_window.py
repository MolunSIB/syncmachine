"""Главное окно: папки, статусы, проверки, действия и журнал.

Долгие операции — обновление статусов Syncthing, сохранение и удаление папки,
проверки и действия плагинов — идут через ``TaskRunner``. Журнал подписан на
стандартный ``logging`` и получает записи сигналом из рабочих потоков.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import paths
from core.checks import CheckError, CheckOutcome, CheckRegistry
from core.config import AppConfig, FolderConfig, SyncthingConfig, load_config, save_config
from core.errors import SyncEngineError, SyncMachineError
from core.folder_service import FolderService, SyncthingApi
from core.i18n import tr
from core.identity import Identity
from core.logging_setup import LOG_DATE_FORMAT, LOG_FORMAT
from core.peer_store import PeerStore
from core.plugin_base import Action, FolderPlugin, PluginContext
from core.plugin_registry import PluginFailure
from core.sync_engine import SyncState, SyncthingClient
from ui.async_task import TaskRunner
from ui.folder_dialog import FolderDialog
from ui.notifications import NotificationStack, confirm
from ui.peers_dialog import PeersDialog
from ui.settings_dialog import SettingsDialog

logger = logging.getLogger(__name__)

ClientFactory = Callable[[SyncthingConfig], SyncthingApi]

_STATUS_KEYS = {
    SyncState.UP_TO_DATE: "ui.status.up_to_date",
    SyncState.SYNCING: "ui.status.syncing",
    SyncState.OUT_OF_SYNC: "ui.status.out_of_sync",
    SyncState.ERROR: "ui.status.error",
}

_LOG_TAIL_LINES = 200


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
        config_path: Path | None = None,
        syncmeta_root: Path | None = None,
        refresh_interval_ms: int = 15_000,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._peer_store = peer_store
        self._plugin_list = list(plugins)
        self._plugins = {plugin.plugin_id: plugin for plugin in self._plugin_list}
        self._identity = identity
        self._config_path = config_path
        self._syncmeta_root = syncmeta_root
        self._client_factory = client_factory
        self._client = client_factory(config.syncthing)
        self._service = self._make_service()
        self._runner = TaskRunner(self)
        self._busy = False
        self._status_task = False
        self._last_status_error: str | None = None
        self._checks_available = False
        self._actions_available = False

        self.setWindowTitle(tr("ui.main.title"))
        self.resize(980, 720)
        self._build_ui()

        self._log_emitter = _LogEmitter(self)
        self._log_handler: QtLogHandler | None = QtLogHandler(self._log_emitter)
        logging.getLogger().addHandler(self._log_handler)
        self._log_emitter.message.connect(self._append_log)
        self._load_log_tail()

        self.refresh_folders()
        self.refresh_statuses()

        self._timer = QTimer(self)
        if refresh_interval_ms > 0:
            self._timer.timeout.connect(self.refresh_statuses)
            self._timer.start(refresh_interval_ms)

    # --- построение интерфейса -------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        self.notifications = NotificationStack(central)
        layout.addWidget(self.notifications)

        buttons = QHBoxLayout()
        self.add_button = QPushButton(tr("ui.main.add_folder"), central)
        self.edit_button = QPushButton(tr("ui.common.edit"), central)
        self.remove_button = QPushButton(tr("ui.main.remove_folder"), central)
        self.scan_button = QPushButton(tr("ui.main.scan"), central)
        self.refresh_button = QPushButton(tr("ui.main.refresh"), central)
        self.peers_button = QPushButton(tr("ui.main.peers"), central)
        self.settings_button = QPushButton(tr("ui.main.settings"), central)
        self.add_button.clicked.connect(self.add_folder)
        self.edit_button.clicked.connect(self.edit_folder)
        self.remove_button.clicked.connect(self.remove_folder)
        self.scan_button.clicked.connect(self.scan_folder)
        self.refresh_button.clicked.connect(self.refresh_statuses)
        self.peers_button.clicked.connect(self.open_peers)
        self.settings_button.clicked.connect(self.open_settings)
        for button in (
            self.add_button,
            self.edit_button,
            self.remove_button,
            self.scan_button,
            self.refresh_button,
        ):
            buttons.addWidget(button)
        buttons.addStretch(1)
        buttons.addWidget(self.peers_button)
        buttons.addWidget(self.settings_button)
        layout.addLayout(buttons)

        self.table = QTableWidget(0, 5, central)
        self.table.setHorizontalHeaderLabels(
            [
                tr("ui.folder.label"),
                tr("ui.folder.path"),
                tr("ui.folder.peers"),
                tr("ui.folder.plugins"),
                tr("ui.main.status"),
            ]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self.table, 3)

        middle = QHBoxLayout()
        checks_group = QGroupBox(tr("ui.checks.title"), central)
        checks_layout = QVBoxLayout(checks_group)
        self.checks_list = QListWidget(checks_group)
        self.run_checks_button = QPushButton(tr("ui.checks.run"), checks_group)
        self.run_checks_button.clicked.connect(self.run_checks)
        checks_layout.addWidget(self.checks_list, 1)
        checks_layout.addWidget(self.run_checks_button)

        actions_group = QGroupBox(tr("ui.actions.title"), central)
        actions_layout = QVBoxLayout(actions_group)
        self.actions_list = QListWidget(actions_group)
        self.actions_list.itemSelectionChanged.connect(self._update_buttons)
        self.run_action_button = QPushButton(tr("ui.actions.run"), actions_group)
        self.run_action_button.clicked.connect(self.run_action)
        actions_layout.addWidget(self.actions_list, 1)
        actions_layout.addWidget(self.run_action_button)

        middle.addWidget(checks_group, 1)
        middle.addWidget(actions_group, 1)
        layout.addLayout(middle, 2)

        results_group = QGroupBox(tr("ui.main.results"), central)
        results_layout = QVBoxLayout(results_group)
        self.results_list = QListWidget(results_group)
        results_layout.addWidget(self.results_list)
        layout.addWidget(results_group, 2)

        log_group = QGroupBox(tr("ui.main.log"), central)
        log_layout = QVBoxLayout(log_group)
        self.log_view = QPlainTextEdit(log_group)
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(500)
        self.open_log_button = QPushButton(tr("ui.main.open_log"), log_group)
        self.open_log_button.clicked.connect(self.open_log)
        log_layout.addWidget(self.log_view, 1)
        log_layout.addWidget(self.open_log_button)
        layout.addWidget(log_group, 3)

        self.status_label = QLabel("", central)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self._update_buttons()

    # --- таблица папок ---------------------------------------------------------

    def refresh_folders(self) -> None:
        """Перечитывает список папок из конфигурации и заполняет таблицу."""
        selected = self.selected_folder_id()
        folders = list(self._config.folders)
        self.table.blockSignals(True)
        self.table.setRowCount(len(folders))
        for row, folder in enumerate(folders):
            label_item = QTableWidgetItem(folder.label)
            label_item.setData(Qt.ItemDataRole.UserRole, folder.folder_id)
            self.table.setItem(row, 0, label_item)
            self.table.setItem(row, 1, QTableWidgetItem(folder.path))
            self.table.setItem(row, 2, QTableWidgetItem(self._peer_names(folder)))
            self.table.setItem(row, 3, QTableWidgetItem(self._plugin_titles(folder)))
            self.table.setItem(row, 4, QTableWidgetItem(tr("ui.status.unknown")))
        self.table.blockSignals(False)
        self.table.resizeColumnsToContents()

        if selected is not None:
            row = self._row_for(selected)
            if row >= 0:
                self.table.selectRow(row)
        if not folders:
            self._show_status(tr("ui.main.no_folders"))
        self._on_selection_changed()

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

    # --- статусы Syncthing -----------------------------------------------------

    def refresh_statuses(self) -> None:
        """Запрашивает состояние папок у Syncthing в фоне."""
        if self._status_task or not self._config.folders:
            return
        client = self._client
        folders = tuple(self._config.folders)
        self._status_task = True
        self._runner.run(
            lambda: self._collect_statuses(client, folders),
            on_success=self._statuses_ready,
            on_error=self._statuses_failed,
        )

    def _collect_statuses(
        self,
        client: SyncthingApi,
        folders: tuple[FolderConfig, ...],
    ) -> tuple[dict[str, tuple[str, str]], str | None]:
        statuses: dict[str, tuple[str, str]] = {}
        first_error: str | None = None
        for folder in folders:
            try:
                status = client.folder_status(folder.folder_id)
            except SyncEngineError as exc:
                if first_error is None:
                    first_error = str(exc)
                statuses[folder.folder_id] = (tr("ui.status.unknown"), str(exc))
                continue
            text = tr(_STATUS_KEYS.get(status.app_state(), "ui.status.unknown"))
            tooltip = status.error_message or tr(
                "ui.main.status_tooltip",
                need=status.need_bytes,
                total=status.global_bytes,
            )
            statuses[folder.folder_id] = (text, tooltip)
        return statuses, first_error

    def _statuses_ready(self, result: object) -> None:
        self._status_task = False
        if not isinstance(result, tuple) or len(result) != 2:
            return
        statuses, error = result
        if isinstance(statuses, dict):
            for row in range(self.table.rowCount()):
                label_item = self.table.item(row, 0)
                state_item = self.table.item(row, 4)
                if label_item is None or state_item is None:
                    continue
                folder_id = label_item.data(Qt.ItemDataRole.UserRole)
                if not isinstance(folder_id, str) or folder_id not in statuses:
                    continue
                text, tooltip = statuses[folder_id]
                state_item.setText(text)
                state_item.setToolTip(tooltip)
        if isinstance(error, str) and error:
            if error != self._last_status_error:
                self._last_status_error = error
                self._notify_error(tr("ui.main.syncthing_unavailable", error=error))
            self._show_status(tr("ui.main.syncthing_unavailable", error=error), error=True)
        else:
            self._last_status_error = None

    def _statuses_failed(self, message: str) -> None:
        self._status_task = False
        if message != self._last_status_error:
            self._last_status_error = message
            self._notify_error(message)
        self._show_status(message, error=True)

    # --- прочие окна -----------------------------------------------------------

    def open_peers(self) -> None:
        """Открывает диалог пиров и обновляет список после закрытия."""
        dialog = PeersDialog(self._peer_store, self._identity, self._config.syncthing, self)
        dialog.exec()
        self.refresh_folders()
        self._ensure_syncmeta()

    def open_settings(self) -> None:
        """Открывает настройки и перечитывает конфигурацию после сохранения."""
        dialog = SettingsDialog(self._config, self._plugin_list, self._identity, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self._config = load_config(self._config_path)
        except SyncMachineError as exc:
            self._task_failed(str(exc))
            return
        self._syncmeta_root = (
            Path(self._config.syncmeta_dir).expanduser()
            if self._config.syncmeta_dir is not None
            else None
        )
        self._client = self._client_factory(self._config.syncthing)
        self._service = self._make_service()
        self.refresh_folders()
        self.refresh_statuses()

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
        for failure in failures:
            self.notifications.show_notification(
                tr("ui.main.plugin_failed", source=failure.source),
                failure.message,
            )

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
        lines = text.splitlines()[-_LOG_TAIL_LINES:]
        if lines:
            self.log_view.setPlainText("\n".join(lines))

    def _append_log(self, text: str) -> None:
        self.log_view.appendPlainText(text)

    # --- служебное -------------------------------------------------------------

    def _update_buttons(self) -> None:
        enabled = not self._busy
        has_selection = self.selected_folder_id() is not None
        self.add_button.setEnabled(enabled)
        self.refresh_button.setEnabled(enabled)
        self.peers_button.setEnabled(enabled)
        self.settings_button.setEnabled(enabled)
        self.edit_button.setEnabled(enabled and has_selection)
        self.remove_button.setEnabled(enabled and has_selection)
        self.scan_button.setEnabled(enabled and has_selection)
        self.run_checks_button.setEnabled(enabled and has_selection and self._checks_available)
        self.run_action_button.setEnabled(
            enabled
            and has_selection
            and self._actions_available
            and self.actions_list.currentItem() is not None
        )

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_buttons()

    def _show_status(self, message: str, *, error: bool = False) -> None:
        self.status_label.setText(message)
        self.status_label.setStyleSheet("color: #b00020;" if error else "")

    def _notify_error(self, message: str) -> None:
        self.notifications.show_notification(tr("ui.common.error"), message)

    def _task_failed(self, message: str) -> None:
        self._set_busy(False)
        self._show_status(message, error=True)
        self._notify_error(message)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Снимает обработчик журнала и останавливает таймер."""
        self._timer.stop()
        self._detach_log_handler()
        super().closeEvent(event)

    def _detach_log_handler(self) -> None:
        if self._log_handler is None:
            return
        logging.getLogger().removeHandler(self._log_handler)
        self._log_handler.close()
        self._log_handler = None


__all__ = ["MainWindow", "QtLogHandler"]
