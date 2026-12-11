"""Вкладки выбранной папки: пиры и включённые плагины.

Панели не ходят в сеть сами: главное окно передаёт им уже полученные
сведения о подключениях, очереди файлов и списке плагинов. Это позволяет
обновлять вкладки тем же опросом Syncthing, что и основную таблицу.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from core.sync_engine import ConnectionStats, DeviceConnection, FolderNeed, FolderStatus
from ui.formatting import format_bytes, format_rate
from ui.table_sizing import configure_table_sizing

__all__ = ["FolderPeersPanel", "FolderPluginsPanel"]


def _device_key(device_id: str) -> str:
    """Приводит device ID к виду без разделителей для сравнения."""
    return device_id.strip().replace("-", "").replace(" ", "").upper()


class FolderPeersPanel(QWidget):
    """Пиры выбранной папки, скорость обмена и очередь файлов."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.speed_label = QLabel("", self)
        self.speed_label.setObjectName("chip")
        self.queue_label = QLabel("", self)
        self.queue_label.setObjectName("chip")
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(self.speed_label)
        header.addWidget(self.queue_label)
        header.addStretch(1)

        self.table = QTableWidget(0, 4, self)
        self.table.setHorizontalHeaderLabels(
            [
                tr("ui.folder_peers.peer"),
                tr("ui.folder_peers.network"),
                tr("ui.folder_peers.received"),
                tr("ui.folder_peers.sent"),
            ]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        configure_table_sizing(
            self.table,
            widths={0: 220, 1: 110, 2: 130, 3: 130},
            minimum_section=70,
        )

        self.empty_label = QLabel(tr("ui.folder_peers.empty"), self)
        self.empty_label.setObjectName("hint")
        self.empty_label.setWordWrap(True)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addLayout(header)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.table, 1)

    def set_data(
        self,
        *,
        peers: Sequence[tuple[str, str]],
        connections: Mapping[str, bool] | None,
        stats: ConnectionStats | None,
        need: FolderNeed | None,
        status: FolderStatus | None,
        speed_in: float | None,
        speed_out: float | None,
    ) -> None:
        """Заполняет вкладку сведениями о пирах и текущем обмене."""
        if speed_in is None or speed_out is None:
            speed_text = tr("ui.activity.speed_unknown")
        else:
            speed_text = tr(
                "ui.folder_peers.speed",
                down=format_rate(speed_in),
                up=format_rate(speed_out),
            )
        self.speed_label.setText(speed_text)

        active = len(need.progress) if need is not None else 0
        queued = len(need.queued) if need is not None else 0
        total = active + queued
        size = need.queued_bytes if need is not None else 0
        if total == 0 and status is not None:
            total = max(0, status.need_files + status.need_deletes)
            size = status.need_bytes
        self.queue_label.setText(
            tr(
                "ui.folder_peers.queue",
                active=active,
                total=total,
                size=format_bytes(size),
            )
        )

        conn_by_key = (
            {_device_key(key): value for key, value in connections.items()}
            if connections is not None
            else {}
        )
        devices = (
            {_device_key(key): value for key, value in stats.devices.items()}
            if stats is not None
            else {}
        )

        self.table.setRowCount(len(peers))
        for row, (name, device_id) in enumerate(peers):
            key = _device_key(device_id)
            name_item = QTableWidgetItem(name)
            name_item.setToolTip(device_id)
            self.table.setItem(row, 0, name_item)
            connected = conn_by_key.get(key) if connections is not None else None
            if connected is None:
                network = tr("ui.peers.network_unknown")
            elif connected:
                network = tr("ui.peers.network_online")
            else:
                network = tr("ui.peers.network_offline")
            self.table.setItem(row, 1, QTableWidgetItem(network))
            device: DeviceConnection | None = devices.get(key)
            received = format_bytes(device.in_bytes_total) if device is not None else "—"
            sent = format_bytes(device.out_bytes_total) if device is not None else "—"
            self.table.setItem(row, 2, QTableWidgetItem(received))
            self.table.setItem(row, 3, QTableWidgetItem(sent))

        has_peers = bool(peers)
        self.table.setVisible(has_peers)
        self.empty_label.setVisible(not has_peers)


class FolderPluginsPanel(QWidget):
    """Плагины, включённые для выбранной папки."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.list = QListWidget(self)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

        self.empty_label = QLabel(tr("ui.folder_plugins.empty"), self)
        self.empty_label.setObjectName("hint")
        self.empty_label.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.list, 1)

    def set_plugins(self, plugins: Sequence[tuple[str, str, str]]) -> None:
        """Показывает пары «название — описание — идентификатор»."""
        self.list.clear()
        for title, description, plugin_id in plugins:
            item = QListWidgetItem(title if not description else f"{title} — {description}")
            item.setToolTip(plugin_id)
            self.list.addItem(item)
        has_plugins = bool(plugins)
        self.list.setVisible(has_plugins)
        self.empty_label.setVisible(not has_plugins)
