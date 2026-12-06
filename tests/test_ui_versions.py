"""Тесты диалога истории версий и его запуска из главного окна."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QDialog
from pytestqt.qtbot import QtBot

from core.config import FolderConfig
from core.versions import VersionScanReport, scan_folder_versions
from tests.test_ui_main import FOLDER_ID, make_env, make_folder
from ui.versions_dialog import VersionsDialog

VERSION_NAME = "world~20260101-120000.dat"
NEWER_VERSION_NAME = "world~20260102-120000.dat"


def make_version_folder(tmp_path: Path) -> tuple[FolderConfig, Path, Path]:
    """Папка с каталогом ``world`` и подкаталогом версий."""
    root = tmp_path / "world"
    versions = root / ".stversions"
    versions.mkdir(parents=True)
    folder = FolderConfig(folder_id=FOLDER_ID, label="Мир", path=str(root))
    return folder, root, versions


def make_report(folder: FolderConfig) -> VersionScanReport:
    """Отчёт по версиям одной тестовой папки."""
    return VersionScanReport(
        versions=scan_folder_versions(folder),
        scanned_folders=1,
    )


def test_dialog_groups_versions_by_file(qtbot: QtBot, tmp_path: Path) -> None:
    """Слева файлы, справа версии выбранного файла, новые сверху."""
    folder, _root, versions = make_version_folder(tmp_path)
    (versions / VERSION_NAME).write_text("old", encoding="utf-8")
    (versions / NEWER_VERSION_NAME).write_text("newer", encoding="utf-8")
    (versions / "notes.txt").write_text("trash", encoding="utf-8")

    dialog = VersionsDialog(make_report(folder))
    qtbot.addWidget(dialog)

    assert dialog.files_list.count() == 2
    assert dialog.files_list.item(0).text() == "Мир — notes.txt"
    assert dialog.selected_version() is not None
    assert dialog.selected_version().original_relative == "notes.txt"  # type: ignore[union-attr]

    dialog.files_list.setCurrentRow(1)

    assert dialog.selected_version() is not None
    assert dialog.selected_version().original_relative == "world.dat"  # type: ignore[union-attr]
    assert dialog.versions_table.rowCount() == 2
    assert dialog.versions_table.item(0, 0).text() == "2026-01-02 12:00:00"
    assert dialog.versions_table.item(1, 0).text() == "2026-01-01 12:00:00"
    assert dialog.versions_table.item(0, 3).text() == "С меткой"


def test_dialog_restore_replaces_file(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Кнопка «Восстановить» заменяет файл и обновляет историю."""
    folder, root, versions = make_version_folder(tmp_path)
    (root / "world.dat").write_text("current", encoding="utf-8")
    (versions / VERSION_NAME).write_text("old", encoding="utf-8")
    dialog = VersionsDialog(make_report(folder), scanner=lambda: make_report(folder))
    qtbot.addWidget(dialog)
    monkeypatch.setattr("ui.versions_dialog.confirm", lambda *args, **kwargs: True)

    dialog.restore_button.click()

    qtbot.waitUntil(lambda: not dialog.busy, timeout=5000)
    assert (root / "world.dat").read_text(encoding="utf-8") == "old"
    assert dialog.versions_table.rowCount() == 1
    assert "Версия восстановлена" in dialog.status_label.text()
    archived = list(versions.glob("world~*.dat"))
    assert len(archived) == 1
    assert archived[0].read_text(encoding="utf-8") == "current"


def test_dialog_delete_removes_one_version(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Кнопка «Удалить версию» убирает только выбранную запись."""
    folder, _root, versions = make_version_folder(tmp_path)
    (versions / VERSION_NAME).write_text("old", encoding="utf-8")
    (versions / NEWER_VERSION_NAME).write_text("newer", encoding="utf-8")
    dialog = VersionsDialog(make_report(folder))
    qtbot.addWidget(dialog)
    monkeypatch.setattr("ui.versions_dialog.confirm", lambda *args, **kwargs: True)

    assert dialog.versions_table.rowCount() == 2
    dialog.versions_table.selectRow(0)
    dialog.delete_button.click()

    qtbot.waitUntil(lambda: not dialog.busy, timeout=5000)
    assert dialog.versions_table.rowCount() == 1
    assert not (versions / NEWER_VERSION_NAME).exists()
    assert (versions / VERSION_NAME).exists()
    assert "Версия удалена" in dialog.status_label.text()


def test_dialog_refresh_rescans_folder(qtbot: QtBot, tmp_path: Path) -> None:
    """Кнопка «Обновить» заново ищет версии и обновляет список."""
    folder, _root, versions = make_version_folder(tmp_path)
    dialog = VersionsDialog(
        VersionScanReport(),
        scanner=lambda: make_report(folder),
    )
    qtbot.addWidget(dialog)

    assert dialog.files_list.count() == 0
    assert dialog.empty_label.isVisibleTo(dialog)

    (versions / VERSION_NAME).write_text("old", encoding="utf-8")
    dialog.refresh_button.click()

    qtbot.waitUntil(lambda: dialog.files_list.count() == 1, timeout=5000)
    assert dialog.status_label.text() == "Файлов: 1 · версий: 1"
    assert dialog.selected_version() is not None


class FakeVersionsDialog(QDialog):
    """Диалог, который только запоминает полученный отчёт."""

    changed = Signal(str, object)
    last_report: VersionScanReport | None = None

    def __init__(
        self,
        report: VersionScanReport,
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


def test_main_window_scans_versions(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Кнопка в главном окне ищет версии в фоне и открывает историю."""
    root = tmp_path / "world"
    versions = root / ".stversions"
    versions.mkdir(parents=True)
    (versions / VERSION_NAME).write_text("old", encoding="utf-8")
    folder = make_folder(tmp_path)
    env = make_env(qtbot, tmp_path, folder=folder)
    FakeVersionsDialog.last_report = None
    monkeypatch.setattr("ui.main_window.VersionsDialog", FakeVersionsDialog)

    env.window.versions_button.click()

    qtbot.waitUntil(lambda: FakeVersionsDialog.last_report is not None, timeout=5000)
    report = FakeVersionsDialog.last_report
    assert report is not None
    assert [item.original_relative for item in report.versions] == ["world.dat"]
    assert env.window.status_label.text() == "Найдено версий: 1"
    qtbot.waitUntil(lambda: env.window.versions_button.isEnabled(), timeout=5000)
