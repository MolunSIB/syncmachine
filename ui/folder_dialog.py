"""Диалог папки: путь, пиры, плагины и их динамические поля.

Поля плагинов строятся по ``folder_schema()``: текст, путь, целое число и
флажок. Значения по умолчанию подставляются из схемы, а введённые значения
сохраняются при временном отключении плагина.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core import paths
from core.config import (
    VERSIONING_CLEANUP_HOURS_MAX,
    VERSIONING_CLEANUP_HOURS_MIN,
    VERSIONING_KEEP_MAX,
    VERSIONING_KEEP_MIN,
    VERSIONING_MAX_AGE_DAYS_MAX,
    VERSIONING_MAX_AGE_DAYS_MIN,
    FolderConfig,
    FolderMode,
    VersioningConfig,
    VersioningMode,
    new_folder_id,
)
from core.errors import PluginError, SyncMachineError
from core.i18n import tr
from core.peer_store import Peer, PeerStatus
from core.plugin_base import FieldKind, FieldSpec, FolderPlugin

_PEER_STATUS_KEYS = {
    PeerStatus.PENDING: "ui.peer_status.pending",
    PeerStatus.TRUSTED: "ui.peer_status.trusted",
    PeerStatus.REJECTED: "ui.peer_status.rejected",
}

_FOLDER_MODE_KEYS = {
    FolderMode.SEND_RECEIVE: "ui.folder.mode.sendreceive",
    FolderMode.SEND_ONLY: "ui.folder.mode.sendonly",
    FolderMode.RECEIVE_ONLY: "ui.folder.mode.receiveonly",
}

_VERSIONING_MODE_KEYS = {
    VersioningMode.NONE: "ui.folder.versioning.none",
    VersioningMode.TRASHCAN: "ui.folder.versioning.trashcan",
    VersioningMode.SIMPLE: "ui.folder.versioning.simple",
    VersioningMode.STAGGERED: "ui.folder.versioning.staggered",
}

_VERSIONING_SUMMARY_KEYS = {
    VersioningMode.NONE: "ui.folder.versioning_summary.none",
    VersioningMode.TRASHCAN: "ui.folder.versioning_summary.trashcan",
}


def folder_mode_label(mode: FolderMode | str) -> str:
    """Переводит режим папки в подпись для интерфейса."""
    try:
        return tr(_FOLDER_MODE_KEYS[FolderMode(mode)])
    except (ValueError, KeyError):
        return str(mode)


def versioning_mode_label(mode: VersioningMode | str) -> str:
    """Переводит режим версионирования в подпись для интерфейса."""
    try:
        return tr(_VERSIONING_MODE_KEYS[VersioningMode(mode)])
    except (ValueError, KeyError):
        return str(mode)


def versioning_summary(versioning: VersioningConfig) -> str:
    """Короткое описание политики версионирования для таблицы."""
    mode = VersioningMode(versioning.mode)
    if mode is VersioningMode.SIMPLE:
        return tr("ui.folder.versioning_summary.simple", count=versioning.keep)
    if mode is VersioningMode.STAGGERED:
        return tr("ui.folder.versioning_summary.staggered", days=versioning.max_age_days)
    return tr(_VERSIONING_SUMMARY_KEYS[mode])


class FolderDialog(QDialog):
    """Создание и редактирование синхронизируемой папки."""

    def __init__(
        self,
        plugins: Sequence[FolderPlugin],
        peers: Sequence[Peer] = (),
        folder: FolderConfig | None = None,
        parent: QWidget | None = None,
        *,
        remote_devices: Sequence[str] = (),
        description: str = "",
        folder_id: str | None = None,
        initial_label: str = "",
    ) -> None:
        super().__init__(parent)
        self._plugins = {plugin.plugin_id: plugin for plugin in plugins}
        self._folder = folder
        self._remote_devices = tuple(remote_devices)
        self._folder_id = folder_id
        self.folder: FolderConfig | None = None
        self._settings_cache: dict[str, dict[str, Any]] = {}
        if folder is not None:
            for plugin_id, values in folder.plugin_settings.items():
                self._settings_cache[plugin_id] = dict(values)

        self._field_widgets: dict[tuple[str, str], QWidget] = {}
        self._browse_buttons: dict[tuple[str, str], QPushButton] = {}

        self.setWindowTitle(
            tr("ui.folder.edit_title") if folder is not None else tr("ui.folder.add_title")
        )
        self.setMinimumSize(620, 560)

        self.label_edit = QLineEdit(
            folder.label if folder is not None else initial_label,
            self,
        )
        self.path_edit = QLineEdit(folder.path if folder is not None else "", self)
        self.path_edit.setPlaceholderText(tr("ui.folder.path_placeholder"))
        self.path_browse = QPushButton(tr("ui.common.browse"), self)
        self.path_browse.clicked.connect(self._browse_folder_path)
        path_row = QWidget(self)
        path_layout = QHBoxLayout(path_row)
        path_layout.setContentsMargins(0, 0, 0, 0)
        path_layout.addWidget(self.path_edit)
        path_layout.addWidget(self.path_browse)

        self.mode_combo = QComboBox(self)
        for mode in FolderMode:
            self.mode_combo.addItem(folder_mode_label(mode), mode.value)
        current_mode = folder.mode if folder is not None else FolderMode.SEND_RECEIVE
        mode_index = self.mode_combo.findData(FolderMode(current_mode).value)
        if mode_index >= 0:
            self.mode_combo.setCurrentIndex(mode_index)
        mode_hint = QLabel(tr("ui.folder.mode_hint"), self)
        mode_hint.setWordWrap(True)
        mode_hint.setObjectName("hint")

        current_paused = folder.paused if folder is not None else False
        self.paused_check = QCheckBox(tr("ui.folder.paused"), self)
        self.paused_check.setChecked(current_paused)
        self.paused_check.setToolTip(tr("ui.folder.paused_hint"))

        self.description_label = QLabel(description, self)
        self.description_label.setObjectName("hint")
        self.description_label.setWordWrap(True)
        self.description_label.setVisible(bool(description))

        current_versioning = folder.versioning if folder is not None else VersioningConfig()
        self.versioning_mode_combo = QComboBox(self)
        for versioning_mode in VersioningMode:
            self.versioning_mode_combo.addItem(
                versioning_mode_label(versioning_mode),
                versioning_mode.value,
            )
        versioning_mode_index = self.versioning_mode_combo.findData(
            VersioningMode(current_versioning.mode).value
        )
        if versioning_mode_index >= 0:
            self.versioning_mode_combo.setCurrentIndex(versioning_mode_index)

        self.versioning_keep_spin = QSpinBox(self)
        self.versioning_keep_spin.setRange(VERSIONING_KEEP_MIN, VERSIONING_KEEP_MAX)
        self.versioning_keep_spin.setValue(current_versioning.keep)
        self.versioning_keep_spin.setToolTip(tr("ui.folder.versioning_keep_hint"))

        self.versioning_max_age_spin = QSpinBox(self)
        self.versioning_max_age_spin.setRange(
            VERSIONING_MAX_AGE_DAYS_MIN,
            VERSIONING_MAX_AGE_DAYS_MAX,
        )
        self.versioning_max_age_spin.setValue(current_versioning.max_age_days)
        self.versioning_max_age_spin.setToolTip(tr("ui.folder.versioning_max_age_hint"))

        self.versioning_cleanup_spin = QSpinBox(self)
        self.versioning_cleanup_spin.setRange(
            VERSIONING_CLEANUP_HOURS_MIN,
            VERSIONING_CLEANUP_HOURS_MAX,
        )
        self.versioning_cleanup_spin.setValue(current_versioning.cleanup_interval_hours)
        self.versioning_cleanup_spin.setToolTip(tr("ui.folder.versioning_cleanup_hint"))

        self.versioning_hint = QLabel(tr("ui.folder.versioning_hint"), self)
        self.versioning_hint.setWordWrap(True)
        self.versioning_hint.setObjectName("hint")
        self.versioning_recommend = QLabel("ⓘ", self)
        self.versioning_recommend.setToolTip(tr("ui.folder.versioning_recommend"))
        self.versioning_recommend.setObjectName("hint")

        versioning_mode_row = QWidget(self)
        versioning_mode_layout = QHBoxLayout(versioning_mode_row)
        versioning_mode_layout.setContentsMargins(0, 0, 0, 0)
        versioning_mode_layout.addWidget(self.versioning_mode_combo, 1)
        versioning_mode_layout.addWidget(self.versioning_recommend)

        versioning_group = QGroupBox(tr("ui.folder.versioning"), self)
        versioning_form = QFormLayout(versioning_group)
        versioning_form.addRow(tr("ui.folder.mode"), versioning_mode_row)
        versioning_form.addRow(tr("ui.folder.versioning_keep"), self.versioning_keep_spin)
        versioning_form.addRow(
            tr("ui.folder.versioning_max_age"),
            self.versioning_max_age_spin,
        )
        versioning_form.addRow(
            tr("ui.folder.versioning_cleanup"),
            self.versioning_cleanup_spin,
        )
        versioning_form.addRow(self.versioning_hint)

        form = QFormLayout()
        form.addRow(tr("ui.folder.label"), self.label_edit)
        form.addRow(tr("ui.folder.path"), path_row)
        form.addRow(tr("ui.folder.mode"), self.mode_combo)
        form.addRow(mode_hint)
        form.addRow(self.paused_check)

        self.peers_list = QListWidget(self)
        self.peers_list.setMaximumHeight(120)
        self._fill_peers(peers, folder)
        peers_group = QGroupBox(tr("ui.folder.peers"), self)
        peers_layout = QVBoxLayout(peers_group)
        peers_layout.addWidget(self.peers_list)
        if not peers:
            peers_layout.addWidget(QLabel(tr("ui.folder.peers_empty"), peers_group))

        self.plugins_list = QListWidget(self)
        self.plugins_list.setMaximumHeight(120)
        self._fill_plugins(plugins, folder)
        plugins_group = QGroupBox(tr("ui.folder.plugins"), self)
        plugins_layout = QVBoxLayout(plugins_group)
        plugins_layout.addWidget(self.plugins_list)
        if not plugins:
            plugins_layout.addWidget(QLabel(tr("ui.folder.plugins_empty"), plugins_group))

        self.fields_widget = QWidget(self)
        self.fields_layout = QVBoxLayout(self.fields_widget)
        self.fields_layout.setContentsMargins(0, 0, 0, 0)
        self.fields_area = QScrollArea(self)
        self.fields_area.setWidgetResizable(True)
        self.fields_area.setWidget(self.fields_widget)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)

        self.save_button = QPushButton(tr("ui.common.save"), self)
        self.save_button.setDefault(True)
        self.cancel_button = QPushButton(tr("ui.common.cancel"), self)
        self.save_button.clicked.connect(self.accept)
        self.cancel_button.clicked.connect(self.reject)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.cancel_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.description_label)
        layout.addLayout(form)
        layout.addWidget(versioning_group)
        layout.addWidget(peers_group)
        layout.addWidget(plugins_group)
        layout.addWidget(QLabel(tr("ui.folder.plugin_settings"), self))
        layout.addWidget(self.fields_area, 1)
        layout.addWidget(self.status_label)
        layout.addLayout(buttons)

        self.plugins_list.itemChanged.connect(self._on_plugin_changed)
        self.versioning_mode_combo.currentIndexChanged.connect(self._update_versioning_state)
        self._rebuild_fields()
        self._update_versioning_state()

    def collect_folder(self) -> FolderConfig:
        """Собирает папку из полей и проверяет её вместе с плагинами."""
        self._capture_settings()
        plugin_ids = self._selected_plugin_ids()
        settings: dict[str, dict[str, Any]] = {}
        for plugin_id in plugin_ids:
            plugin = self._plugins[plugin_id]
            cached = self._settings_cache.get(plugin_id, {})
            values: dict[str, Any] = {}
            for spec in plugin.folder_schema():
                raw = cached.get(spec.key, spec.default)
                if spec.kind in (FieldKind.TEXT, FieldKind.PATH):
                    value = raw.strip() if isinstance(raw, str) else ""
                    if spec.required and not value:
                        raise PluginError(tr("ui.folder.required_missing", field=spec.title))
                    if value:
                        values[spec.key] = value
                elif spec.kind is FieldKind.INTEGER:
                    values[spec.key] = (
                        int(raw) if isinstance(raw, int) and not isinstance(raw, bool) else 0
                    )
                else:
                    values[spec.key] = bool(raw)
            plugin.validate_settings(values)
            settings[plugin_id] = values

        folder = FolderConfig(
            folder_id=(
                self._folder.folder_id
                if self._folder is not None
                else (self._folder_id or new_folder_id())
            ),
            label=self.label_edit.text().strip(),
            path=self.path_edit.text().strip(),
            peers=tuple(self._selected_peer_logins()),
            plugins=tuple(plugin_ids),
            plugin_settings=settings,
            mode=FolderMode(self.mode_combo.currentData()),
            versioning=VersioningConfig(
                mode=VersioningMode(self.versioning_mode_combo.currentData()),
                keep=self.versioning_keep_spin.value(),
                max_age_days=self.versioning_max_age_spin.value(),
                cleanup_interval_hours=self.versioning_cleanup_spin.value(),
            ),
            paused=self.paused_check.isChecked(),
            remote_devices=(
                self._remote_devices
                if self._remote_devices
                else (self._folder.remote_devices if self._folder is not None else ())
            ),
        )
        folder.validate()
        return folder

    def accept(self) -> None:
        """Проверяет данные и закрывает диалог только при успехе."""
        try:
            folder = self.collect_folder()
        except SyncMachineError as exc:
            self._show_status(str(exc), error=True)
            return
        self.folder = folder
        super().accept()

    def _fill_peers(self, peers: Sequence[Peer], folder: FolderConfig | None) -> None:
        selected = set(folder.peers) if folder is not None else set()
        for peer in peers:
            status = tr(_PEER_STATUS_KEYS.get(peer.status, "ui.status.unknown"))
            item = QListWidgetItem(
                tr(
                    "ui.folder.peer_line",
                    name=peer.display_name,
                    hostname=peer.hostname,
                    status=status,
                )
            )
            item.setData(Qt.ItemDataRole.UserRole, peer.login)
            item.setToolTip(
                tr(
                    "ui.folder.peer_tooltip",
                    login=peer.login,
                    device_id=peer.syncthing_device_id or "—",
                )
            )
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            if peer.status is PeerStatus.TRUSTED:
                item.setCheckState(
                    Qt.CheckState.Checked if peer.login in selected else Qt.CheckState.Unchecked
                )
            else:
                item.setFlags(
                    item.flags() & ~Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable
                )
                item.setCheckState(Qt.CheckState.Unchecked)
                item.setToolTip(tr("ui.folder.peer_not_trusted"))
            self.peers_list.addItem(item)

    def _fill_plugins(
        self,
        plugins: Sequence[FolderPlugin],
        folder: FolderConfig | None,
    ) -> None:
        selected = set(folder.plugins) if folder is not None else set()
        for plugin in plugins:
            item = QListWidgetItem(
                tr(
                    "ui.settings.plugin_line",
                    title=plugin.title,
                    plugin_id=plugin.plugin_id,
                )
            )
            item.setData(Qt.ItemDataRole.UserRole, plugin.plugin_id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if plugin.plugin_id in selected else Qt.CheckState.Unchecked
            )
            self.plugins_list.addItem(item)

    def _selected_plugin_ids(self) -> list[str]:
        result: list[str] = []
        for row in range(self.plugins_list.count()):
            item = self.plugins_list.item(row)
            if item is None or item.checkState() != Qt.CheckState.Checked:
                continue
            value = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(value, str):
                result.append(value)
        return result

    def _selected_peer_logins(self) -> list[str]:
        result: list[str] = []
        for row in range(self.peers_list.count()):
            item = self.peers_list.item(row)
            if item is None or item.checkState() != Qt.CheckState.Checked:
                continue
            if not item.flags() & Qt.ItemFlag.ItemIsEnabled:
                continue
            value = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(value, str):
                result.append(value)
        return result

    def _on_plugin_changed(self, _item: QListWidgetItem) -> None:
        self._rebuild_fields()

    def _update_versioning_state(self) -> None:
        """Включает только параметры, которые использует выбранный режим."""
        mode = VersioningMode(self.versioning_mode_combo.currentData())
        enabled = mode is not VersioningMode.NONE
        self.versioning_keep_spin.setEnabled(mode is VersioningMode.SIMPLE)
        self.versioning_max_age_spin.setEnabled(mode is VersioningMode.STAGGERED)
        self.versioning_cleanup_spin.setEnabled(enabled)

    def _rebuild_fields(self) -> None:
        self._capture_settings()
        while self.fields_layout.count():
            item = self.fields_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        self._field_widgets.clear()
        self._browse_buttons.clear()

        for plugin_id in self._selected_plugin_ids():
            plugin = self._plugins[plugin_id]
            schema = tuple(plugin.folder_schema())
            if not schema:
                continue
            group = QGroupBox(plugin.title, self.fields_widget)
            form = QFormLayout(group)
            cached = self._settings_cache.get(plugin_id, {})
            for spec in schema:
                widget = self._make_field(plugin_id, spec, cached.get(spec.key, spec.default))
                title = (
                    tr("ui.folder.required_field", title=spec.title)
                    if spec.required
                    else spec.title
                )
                form.addRow(title, widget)
            self.fields_layout.addWidget(group)

        if not self._selected_plugin_ids():
            hint = QLabel(tr("ui.folder.select_plugin"), self.fields_widget)
            hint.setWordWrap(True)
            self.fields_layout.addWidget(hint)
        self.fields_layout.addStretch(1)

    def _make_field(self, plugin_id: str, spec: FieldSpec, value: object) -> QWidget:
        key = (plugin_id, spec.key)
        if spec.kind is FieldKind.TEXT:
            edit = QLineEdit(self.fields_widget)
            edit.setText(value if isinstance(value, str) else "")
            edit.setToolTip(spec.hint)
            edit.setPlaceholderText(spec.hint)
            self._field_widgets[key] = edit
            return edit

        if spec.kind is FieldKind.PATH:
            row = QWidget(self.fields_widget)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            edit = QLineEdit(row)
            edit.setText(value if isinstance(value, str) else "")
            edit.setToolTip(spec.hint)
            edit.setPlaceholderText(spec.hint)
            button = QPushButton(tr("ui.common.browse"), row)
            button.clicked.connect(lambda: self._browse_plugin_path(spec, edit))
            layout.addWidget(edit)
            layout.addWidget(button)
            self._field_widgets[key] = edit
            self._browse_buttons[key] = button
            return row

        if spec.kind is FieldKind.INTEGER:
            spin = QSpinBox(self.fields_widget)
            spin.setRange(0, 1_000_000)
            spin.setValue(
                int(value) if isinstance(value, int) and not isinstance(value, bool) else 0
            )
            spin.setToolTip(spec.hint)
            self._field_widgets[key] = spin
            return spin

        check = QCheckBox(self.fields_widget)
        check.setChecked(bool(value))
        check.setToolTip(spec.hint)
        self._field_widgets[key] = check
        return check

    def _capture_settings(self) -> None:
        for (plugin_id, key), widget in self._field_widgets.items():
            if isinstance(widget, QLineEdit):
                value: Any = widget.text()
            elif isinstance(widget, QSpinBox):
                value = widget.value()
            elif isinstance(widget, QCheckBox):
                value = widget.isChecked()
            else:
                continue
            self._settings_cache.setdefault(plugin_id, {})[key] = value

    def _browse_folder_path(self) -> None:
        start = self.path_edit.text().strip() or str(paths.app_home())
        directory = QFileDialog.getExistingDirectory(self, tr("ui.folder.path"), start)
        if directory:
            self.path_edit.setText(directory)

    def _browse_plugin_path(self, spec: FieldSpec, edit: QLineEdit) -> None:
        start = edit.text().strip() or str(paths.app_home())
        filename, _ = QFileDialog.getOpenFileName(self, spec.title, start)
        if filename:
            edit.setText(filename)

    def _show_status(self, message: str, *, error: bool = False) -> None:
        self.status_label.setText(message)
        self.status_label.setStyleSheet("color: #b00020;" if error else "")
