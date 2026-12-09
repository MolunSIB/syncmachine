"""Тесты панели подробной синхронизации."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTableWidget
from pytestqt.qtbot import QtBot

from core.config import FolderConfig
from core.i18n import tr
from core.sync_engine import (
    DeviceConnection,
    FolderNeed,
    FolderStatus,
    NeedFile,
)
from ui.formatting import format_rate
from ui.sync_activity import SyncActivityPanel
from ui.table_sizing import configure_table_sizing

FOLDER_ID = "1" * 32
DEVICE = "-".join(["A" * 7] * 8)


def make_folder(tmp_path: Path) -> FolderConfig:
    """Папка с корректным абсолютным путём."""
    return FolderConfig(folder_id=FOLDER_ID, label="Мир", path=str(tmp_path))


def test_activity_shows_speed_progress_and_files(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    """Панель показывает скорость, прогресс и очередь файлов."""
    panel = SyncActivityPanel()
    qtbot.addWidget(panel)
    folder = make_folder(tmp_path)
    status = FolderStatus(FOLDER_ID, "syncing", 2048, 4096, need_files=2)
    need = FolderNeed(
        folder_id=FOLDER_ID,
        progress=(NeedFile(FOLDER_ID, "world/level.dat", 1024, "progress"),),
        queued=(NeedFile(FOLDER_ID, "world/region/r.0.0.mca", 2048, "queued"),),
    )
    connections = {
        DEVICE: DeviceConnection(
            device_id=DEVICE,
            connected=True,
            paused=False,
            address="10.0.0.2:22000",
            client_version="v2.0.0",
            in_bytes_total=100,
            out_bytes_total=200,
        )
    }

    panel.set_data(
        folders=[folder],
        statuses={FOLDER_ID: status},
        needs={FOLDER_ID: need},
        connections=connections,
        speed_in=1024.0,
        speed_out=512.0,
        paused=False,
        updated_at="12:00:00",
        peer_names={DEVICE: "Друг"},
    )

    assert panel.folders_table.rowCount() == 1
    assert panel.files_table.rowCount() == 2
    assert panel.folders_table.item(0, 0).text() == "Мир"
    assert panel.files_table.item(0, 1).text() == "world/level.dat"
    assert panel.speed_label.text() == tr(
        "ui.activity.speed",
        down=format_rate(1024.0),
        up=format_rate(512.0),
    )
    assert "12:00:00" in panel.updated_label.text()
    assert panel.peers_label.text() == tr("ui.activity.peers", online=1, total=1)
    assert panel.peers_label.toolTip() == tr("ui.activity.peers_tooltip", names="Друг")


def test_activity_folder_pause_button_emits_request(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    """Кнопка паузы в строке папки просит приостановить обмен."""
    panel = SyncActivityPanel()
    qtbot.addWidget(panel)
    folder = make_folder(tmp_path)
    panel.set_data(
        folders=[folder],
        statuses={FOLDER_ID: FolderStatus(FOLDER_ID, "idle", 0, 100)},
        needs={},
        connections=None,
        speed_in=None,
        speed_out=None,
        paused=False,
        updated_at="—",
    )

    button = panel.folders_table.cellWidget(0, 5)
    assert button is not None
    with qtbot.waitSignal(panel.folder_pause_requested, timeout=2000) as blocker:
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)

    assert blocker.args == [FOLDER_ID, True]


def test_activity_global_pause_and_empty_state(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    """Общая пауза переключает подпись, пустой список показывает подсказку."""
    panel = SyncActivityPanel()
    qtbot.addWidget(panel)

    with qtbot.waitSignal(panel.toggle_global_pause, timeout=2000):
        qtbot.mouseClick(panel.pause_button, Qt.MouseButton.LeftButton)

    panel.set_data(
        folders=[],
        statuses={},
        needs={},
        connections=None,
        speed_in=None,
        speed_out=None,
        paused=True,
        updated_at="—",
    )

    assert panel.pause_button.text() == tr("ui.activity.resume")
    assert panel.empty_label.isHidden() is False
    assert panel.folders_table.isHidden() is True
    assert panel.speed_label.text() == tr("ui.activity.speed_unknown")


def test_table_sizing_keeps_last_section_stable(qtbot: QtBot) -> None:
    """Помощник назначает один растягиваемый столбец и фиксирует остальные."""
    table = QTableWidget(0, 3)
    qtbot.addWidget(table)

    configure_table_sizing(table, stretch_column=1, widths={0: 120, 2: 90})

    header = table.horizontalHeader()
    assert header.stretchLastSection() is False
    assert header.sectionResizeMode(1).name == "Stretch"
    assert header.sectionResizeMode(0).name == "Interactive"
    assert table.columnWidth(0) == 120
    assert table.columnWidth(2) == 90
