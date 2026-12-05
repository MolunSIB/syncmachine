"""Тесты диалога конфликтных копий и его запуска из главного окна."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QDialog
from pytestqt.qtbot import QtBot

from core.config import FolderConfig
from core.conflicts import ConflictScanReport, scan_folder_conflicts
from tests.test_ui_main import FOLDER_ID, make_env, make_folder
from ui.conflicts_dialog import ConflictDialog

CONFLICT_NAME = "world.sync-conflict-20260101-120000-ABCDEFG.dat"


def make_conflict_folder(tmp_path: Path) -> tuple[FolderConfig, Path]:
    """Папка с каталогом ``world`` для проверки конфликтов."""
    root = tmp_path / "world"
    root.mkdir()
    folder = FolderConfig(folder_id=FOLDER_ID, label="Мир", path=str(root))
    return folder, root


def make_report(folder: FolderConfig) -> ConflictScanReport:
    """Отчёт по конфликтам одной тестовой папки."""
    return ConflictScanReport(
        conflicts=scan_folder_conflicts(folder),
        scanned_folders=1,
    )


def test_dialog_keep_current_deletes_copy(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """«Оставить текущий» удаляет только конфликтную копию."""
    folder, root = make_conflict_folder(tmp_path)
    original = root / "world.dat"
    original.write_text("current", encoding="utf-8")
    conflict_path = root / CONFLICT_NAME
    conflict_path.write_text("conflict", encoding="utf-8")
    report = make_report(folder)

    dialog = ConflictDialog(report)
    qtbot.addWidget(dialog)
    dialog.table.selectRow(0)
    monkeypatch.setattr("ui.conflicts_dialog.confirm", lambda *args, **kwargs: True)

    assert dialog.table.rowCount() == 1
    assert dialog.selected_conflict() is not None
    assert dialog.keep_current_button.isEnabled()

    dialog.keep_current_button.click()

    qtbot.waitUntil(lambda: not conflict_path.exists(), timeout=5000)
    qtbot.waitUntil(lambda: dialog.table.rowCount() == 0, timeout=5000)
    assert original.read_text(encoding="utf-8") == "current"
    assert "Конфликт разрешён" in dialog.status_label.text()


def test_dialog_keep_conflict_replaces_current(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """«Взять копию» заменяет текущий файл конфликтной версией."""
    folder, root = make_conflict_folder(tmp_path)
    original = root / "world.dat"
    original.write_text("current", encoding="utf-8")
    conflict_path = root / CONFLICT_NAME
    conflict_path.write_text("conflict", encoding="utf-8")
    dialog = ConflictDialog(make_report(folder))
    qtbot.addWidget(dialog)
    dialog.table.selectRow(0)
    monkeypatch.setattr("ui.conflicts_dialog.confirm", lambda *args, **kwargs: True)

    dialog.keep_conflict_button.click()

    qtbot.waitUntil(lambda: not conflict_path.exists(), timeout=5000)
    qtbot.waitUntil(
        lambda: original.read_text(encoding="utf-8") == "conflict",
        timeout=5000,
    )
    assert dialog.table.rowCount() == 0


def test_dialog_refresh_rescans_folder(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    """Кнопка «Обновить» заново ищет копии и обновляет таблицу."""
    folder, root = make_conflict_folder(tmp_path)
    dialog = ConflictDialog(
        ConflictScanReport(),
        scanner=lambda: make_report(folder),
    )
    qtbot.addWidget(dialog)

    assert dialog.table.rowCount() == 0
    assert dialog.empty_label.isVisibleTo(dialog)

    (root / CONFLICT_NAME).write_text("conflict", encoding="utf-8")
    dialog.refresh_button.click()

    qtbot.waitUntil(lambda: dialog.table.rowCount() == 1, timeout=5000)
    assert dialog.status_label.text() == "Конфликтных копий: 1"
    dialog.table.selectRow(0)
    assert dialog.selected_conflict() is not None


class FakeConflictDialog(QDialog):
    """Диалог, который только запоминает полученный отчёт."""

    resolved = Signal(object)
    last_report: ConflictScanReport | None = None

    def __init__(
        self,
        report: ConflictScanReport,
        *,
        scanner: object = None,
        parent: object = None,
    ) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self.report = report
        self.scanner = scanner
        type(self).last_report = report

    def exec(self) -> QDialog.DialogCode:
        return QDialog.DialogCode.Accepted


def test_main_window_scans_conflicts(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Кнопка в главном окне ищет конфликты в фоне и открывает диалог."""
    root = tmp_path / "world"
    root.mkdir()
    (root / CONFLICT_NAME).write_text("conflict", encoding="utf-8")
    folder = make_folder(tmp_path)
    env = make_env(qtbot, tmp_path, folder=folder)
    FakeConflictDialog.last_report = None
    monkeypatch.setattr("ui.main_window.ConflictDialog", FakeConflictDialog)

    env.window.conflicts_button.click()

    qtbot.waitUntil(lambda: FakeConflictDialog.last_report is not None, timeout=5000)
    report = FakeConflictDialog.last_report
    assert report is not None
    assert [item.relative_path for item in report.conflicts] == [CONFLICT_NAME]
    assert env.window.status_label.text() == "Найдено конфликтных копий: 1"
    qtbot.waitUntil(lambda: env.window.conflicts_button.isEnabled(), timeout=5000)
