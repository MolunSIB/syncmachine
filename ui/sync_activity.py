"""Подробная панель синхронизации: скорость, прогресс и очередь файлов.

Виджет повторяет главное из браузерного интерфейса Syncthing: общую скорость
приёма и отправки, состояние каждой папки, прогресс и список файлов, которые
передаются прямо сейчас. Пауза работает как для всего обмена, так и для
отдельной папки.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.config import FolderConfig
from core.i18n import tr
from core.sync_engine import DeviceConnection, FolderNeed, FolderStatus, SyncState
from ui.formatting import format_bytes, format_rate
from ui.table_sizing import configure_table_sizing

__all__ = ["SyncActivityPanel"]

_STATE_KEYS = {
    SyncState.UP_TO_DATE: "ui.status.up_to_date",
    SyncState.SYNCING: "ui.status.syncing",
    SyncState.OUT_OF_SYNC: "ui.status.out_of_sync",
    SyncState.ERROR: "ui.status.error",
}

_MAX_FILES = 120


def _device_key(device_id: str) -> str:
    """Приводит device ID к виду без разделителей для сравнения."""
    return device_id.strip().replace("-", "").replace(" ", "").upper()


class SyncActivityPanel(QWidget):
    """Сводка обмена, таблица папок и очередь передаваемых файлов."""

    refresh_requested = Signal()
    toggle_global_pause = Signal()
    folder_pause_requested = Signal(str, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._paused = False

        header = QHBoxLayout()
        title = QLabel(tr("ui.activity.title"), self)
        title.setObjectName("pageTitle")
        self.speed_label = QLabel("", self)
        self.speed_label.setObjectName("chip")
        self.peers_label = QLabel("", self)
        self.peers_label.setObjectName("chip")
        self.pause_button = QPushButton(tr("ui.activity.pause"), self)
        self.pause_button.clicked.connect(self.toggle_global_pause.emit)
        self.refresh_button = QPushButton(tr("ui.activity.refresh"), self)
        self.refresh_button.clicked.connect(self.refresh_requested.emit)
        header.addWidget(title)
        header.addSpacing(12)
        header.addWidget(self.speed_label)
        header.addWidget(self.peers_label)
        header.addStretch(1)
        header.addWidget(self.pause_button)
        header.addWidget(self.refresh_button)

        hint = QLabel(tr("ui.activity.hint"), self)
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        self.remaining_label = QLabel("", self)
        self.remaining_label.setObjectName("sectionTitle")

        self.folders_table = QTableWidget(0, 6, self)
        self.folders_table.setHorizontalHeaderLabels(
            [
                tr("ui.activity.folder"),
                tr("ui.activity.state"),
                tr("ui.activity.progress"),
                tr("ui.activity.left"),
                tr("ui.activity.files"),
                tr("ui.activity.pause_column"),
            ]
        )
        self.folders_table.verticalHeader().setVisible(False)
        self.folders_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.folders_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.folders_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.folders_table.setAlternatingRowColors(True)
        configure_table_sizing(
            self.folders_table,
            stretch_column=0,
            widths={1: 120, 2: 150, 3: 110, 4: 80, 5: 90},
        )

        files_title = QLabel(tr("ui.activity.files_title"), self)
        files_title.setObjectName("sectionTitle")
        self.files_table = QTableWidget(0, 4, self)
        self.files_table.setHorizontalHeaderLabels(
            [
                tr("ui.activity.folder"),
                tr("ui.activity.file"),
                tr("ui.activity.size"),
                tr("ui.activity.file_state"),
            ]
        )
        self.files_table.verticalHeader().setVisible(False)
        self.files_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.files_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.files_table.setAlternatingRowColors(True)
        configure_table_sizing(
            self.files_table,
            stretch_column=1,
            widths={0: 160, 2: 110, 3: 130},
        )

        self.empty_label = QLabel(tr("ui.activity.empty"), self)
        self.empty_label.setObjectName("hint")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)

        self.updated_label = QLabel("", self)
        self.updated_label.setObjectName("hint")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(header)
        layout.addWidget(hint)
        layout.addWidget(self.remaining_label)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.folders_table, 3)
        layout.addWidget(files_title)
        layout.addWidget(self.files_table, 5)
        layout.addWidget(self.updated_label)

    def set_data(
        self,
        *,
        folders: Sequence[FolderConfig],
        statuses: Mapping[str, FolderStatus],
        needs: Mapping[str, FolderNeed],
        connections: Mapping[str, DeviceConnection] | None,
        speed_in: float | None,
        speed_out: float | None,
        paused: bool,
        updated_at: str,
        peer_names: Mapping[str, str] | None = None,
    ) -> None:
        """Обновляет все значения панели одним снимком."""
        self._paused = paused
        self.pause_button.setText(tr("ui.activity.resume") if paused else tr("ui.activity.pause"))
        self.pause_button.setObjectName("primary" if paused else "")
        self.pause_button.style().unpolish(self.pause_button)
        self.pause_button.style().polish(self.pause_button)

        if speed_in is None or speed_out is None:
            speed_text = tr("ui.activity.speed_unknown")
        else:
            speed_text = tr(
                "ui.activity.speed",
                down=format_rate(speed_in),
                up=format_rate(speed_out),
            )
        self.speed_label.setText(speed_text)

        online = 0
        total = 0
        if connections is not None:
            total = len(connections)
            online = sum(1 for item in connections.values() if item.connected)
            self.peers_label.setText(tr("ui.activity.peers", online=online, total=total))
            names = self._peer_names(connections, peer_names)
            self.peers_label.setToolTip(
                tr("ui.activity.peers_tooltip", names=", ".join(names)) if names else ""
            )
            self.peers_label.setVisible(True)
        else:
            self.peers_label.setToolTip("")
            self.peers_label.setVisible(False)

        active = 0
        need_bytes = 0
        rows: list[tuple[FolderConfig, FolderStatus | None]] = []
        for folder in folders:
            status = statuses.get(folder.folder_id)
            rows.append((folder, status))
            if status is None:
                continue
            state = status.app_state()
            if state in (SyncState.SYNCING, SyncState.OUT_OF_SYNC):
                active += 1
            need_bytes += max(0, status.need_bytes)

        self.remaining_label.setText(
            tr(
                "ui.activity.summary",
                active=active,
                left=format_bytes(need_bytes),
                total=len(folders),
            )
        )
        self.empty_label.setVisible(not folders)
        self.folders_table.setVisible(bool(folders))
        self._fill_folders(rows)
        self._fill_files(folders, needs)
        self.updated_label.setText(tr("ui.activity.updated", time=updated_at))

    @staticmethod
    def _peer_names(
        connections: Mapping[str, DeviceConnection],
        names: Mapping[str, str] | None,
    ) -> list[str]:
        """Собирает понятные имена пиров для подсказки к счётчику сети."""
        if not names:
            return []
        result: list[str] = []
        for device_id in connections:
            name = names.get(device_id) or names.get(_device_key(device_id))
            if name:
                result.append(name)
        return result

    def _fill_folders(self, rows: Sequence[tuple[FolderConfig, FolderStatus | None]]) -> None:
        self.folders_table.setRowCount(len(rows))
        for row, (folder, status) in enumerate(rows):
            name_item = QTableWidgetItem(folder.label)
            name_item.setData(Qt.ItemDataRole.UserRole, folder.folder_id)
            name_item.setToolTip(folder.path)
            self.folders_table.setItem(row, 0, name_item)

            if folder.paused:
                state_text = tr("ui.status.paused")
            elif status is None:
                state_text = tr("ui.status.unknown")
            else:
                state_text = tr(_STATE_KEYS.get(status.app_state(), "ui.status.unknown"))
            self.folders_table.setItem(row, 1, QTableWidgetItem(state_text))

            progress = 100
            if status is not None and status.global_bytes > 0:
                progress = round(100 * (1 - min(1.0, status.need_bytes / status.global_bytes)))
            bar = QProgressBar(self.folders_table)
            bar.setRange(0, 100)
            bar.setValue(max(0, min(100, progress)))
            bar.setTextVisible(True)
            bar.setFormat("%p%")
            self.folders_table.setCellWidget(row, 2, bar)

            left = status.need_bytes if status is not None else 0
            self.folders_table.setItem(row, 3, QTableWidgetItem(format_bytes(left)))
            files = 0
            if status is not None:
                files = status.need_files + status.need_deletes
            self.folders_table.setItem(row, 4, QTableWidgetItem(str(files)))

            button = QPushButton(
                tr("ui.activity.resume_short") if folder.paused else tr("ui.activity.pause_short"),
                self.folders_table,
            )
            tooltip_key = (
                "ui.activity.resume_tooltip" if folder.paused else "ui.activity.pause_tooltip"
            )
            button.setToolTip(tr(tooltip_key))
            button.clicked.connect(
                lambda _checked=False, folder_id=folder.folder_id, value=not folder.paused: (
                    self.folder_pause_requested.emit(folder_id, value)
                )
            )
            self.folders_table.setCellWidget(row, 5, button)

    def _fill_files(
        self,
        folders: Sequence[FolderConfig],
        needs: Mapping[str, FolderNeed],
    ) -> None:
        labels = {folder.folder_id: folder.label for folder in folders}
        entries: list[tuple[str, str, int, str, str]] = []
        for folder in folders:
            need = needs.get(folder.folder_id)
            if need is None:
                continue
            for item in need.files:
                status = (
                    tr("ui.activity.file_progress")
                    if item.is_progress
                    else tr("ui.activity.file_queued")
                )
                entries.append(
                    (
                        folder.folder_id,
                        item.name,
                        item.size,
                        status,
                        labels.get(folder.folder_id, ""),
                    )
                )
        entries = entries[:_MAX_FILES]
        self.files_table.setRowCount(len(entries))
        for row, (folder_id, name, size, status, label) in enumerate(entries):
            folder_item = QTableWidgetItem(label)
            folder_item.setData(Qt.ItemDataRole.UserRole, folder_id)
            self.files_table.setItem(row, 0, folder_item)
            name_item = QTableWidgetItem(name)
            name_item.setToolTip(name)
            self.files_table.setItem(row, 1, name_item)
            self.files_table.setItem(row, 2, QTableWidgetItem(format_bytes(size)))
            self.files_table.setItem(row, 3, QTableWidgetItem(status))
