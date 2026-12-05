"""Диалог конфликтных копий Syncthing.

Показывает копии, найденные в папках, и позволяет оставить текущий файл,
взять конфликтную версию или открыть каталог. Удаление и замена выполняются
в фоновом потоке, чтобы интерфейс не зависал на медленном диске.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.conflicts import (
    ConflictFile,
    ConflictResolution,
    ConflictScanReport,
    resolve_conflict,
)
from core.i18n import tr
from ui.async_task import TaskRunner
from ui.notifications import confirm


class ConflictDialog(QDialog):
    """Список конфликтных копий и действия по ним."""

    resolved = Signal(object)

    def __init__(
        self,
        report: ConflictScanReport,
        *,
        scanner: Callable[[], ConflictScanReport] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._report = report
        self._scanner = scanner
        self._conflicts: list[ConflictFile] = list(report.conflicts)
        self._runner = TaskRunner(self)
        self._busy = False

        self.setWindowTitle(tr("ui.conflicts.title"))
        self.setMinimumSize(860, 460)

        self.hint_label = QLabel(tr("ui.conflicts.hint"), self)
        self.hint_label.setWordWrap(True)
        self.hint_label.setObjectName("hint")

        self.table = QTableWidget(0, 5, self)
        self.table.setHorizontalHeaderLabels(
            [
                tr("ui.conflicts.folder"),
                tr("ui.conflicts.original"),
                tr("ui.conflicts.copy"),
                tr("ui.conflicts.size"),
                tr("ui.conflicts.modified"),
            ]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._update_buttons)

        self.empty_label = QLabel(tr("ui.conflicts.empty"), self)
        self.empty_label.setObjectName("hint")
        self.empty_label.setWordWrap(True)

        self.failures_label = QLabel("", self)
        self.failures_label.setObjectName("hint")
        self.failures_label.setWordWrap(True)
        self.failures_label.setStyleSheet("color: #b00020;")

        self.open_button = QPushButton(tr("ui.conflicts.open_folder"), self)
        self.keep_current_button = QPushButton(tr("ui.conflicts.keep_current"), self)
        self.keep_conflict_button = QPushButton(tr("ui.conflicts.keep_conflict"), self)
        self.refresh_button = QPushButton(tr("ui.conflicts.refresh"), self)
        self.close_button = QPushButton(tr("ui.common.close"), self)
        self.open_button.clicked.connect(self._open_folder)
        self.keep_current_button.clicked.connect(self._keep_current)
        self.keep_conflict_button.clicked.connect(self._keep_conflict)
        self.refresh_button.clicked.connect(self._refresh)
        self.close_button.clicked.connect(self.accept)
        self.refresh_button.setEnabled(scanner is not None)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)

        buttons = QHBoxLayout()
        buttons.addWidget(self.open_button)
        buttons.addWidget(self.keep_current_button)
        buttons.addWidget(self.keep_conflict_button)
        buttons.addStretch(1)
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.close_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.failures_label)
        layout.addWidget(self.status_label)
        layout.addLayout(buttons)

        self._fill()
        self._update_buttons()

    def selected_conflict(self) -> ConflictFile | None:
        """Выбранная конфликтная копия или ``None``."""
        row = self.table.currentRow()
        if row < 0 or row >= len(self._conflicts):
            return None
        return self._conflicts[row]

    def _fill(self) -> None:
        self.table.setRowCount(len(self._conflicts))
        for row, conflict in enumerate(self._conflicts):
            folder_item = QTableWidgetItem(conflict.folder_label)
            folder_item.setData(Qt.ItemDataRole.UserRole, row)
            self.table.setItem(row, 0, folder_item)

            original_item = QTableWidgetItem(conflict.original_relative)
            original_item.setToolTip(str(conflict.original_path))
            if not conflict.original_exists:
                original_item.setText(
                    tr("ui.conflicts.original_missing", file=conflict.original_relative)
                )
            self.table.setItem(row, 1, original_item)

            copy_item = QTableWidgetItem(conflict.relative_path)
            copy_item.setToolTip(str(conflict.conflict_path))
            self.table.setItem(row, 2, copy_item)

            self.table.setItem(row, 3, QTableWidgetItem(_format_size(conflict.size)))
            modified = datetime.fromtimestamp(conflict.modified).strftime("%Y-%m-%d %H:%M")
            self.table.setItem(row, 4, QTableWidgetItem(modified))

        self.table.resizeColumnsToContents()
        has_conflicts = bool(self._conflicts)
        self.table.setVisible(has_conflicts)
        self.empty_label.setVisible(not has_conflicts)

        failures = self._report.failures
        if failures:
            self.failures_label.setText(tr("ui.conflicts.failures", details="\n".join(failures)))
        else:
            self.failures_label.clear()

        if has_conflicts:
            self._show_status(tr("ui.conflicts.found", count=len(self._conflicts)))
        elif failures:
            self._show_status(tr("ui.conflicts.scan_failed"), error=True)
        else:
            self._show_status(tr("ui.conflicts.empty"))
        self._update_buttons()

    def _update_buttons(self) -> None:
        selected = self.selected_conflict() is not None
        enabled = selected and not self._busy
        self.table.setEnabled(not self._busy)
        self.open_button.setEnabled(enabled)
        self.keep_current_button.setEnabled(enabled)
        self.keep_conflict_button.setEnabled(enabled)
        self.refresh_button.setEnabled(self._scanner is not None and not self._busy)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_buttons()

    def _open_folder(self) -> None:
        conflict = self.selected_conflict()
        if conflict is None:
            return
        directory = conflict.conflict_path.parent
        if not directory.is_dir():
            self._show_status(
                tr("ui.conflicts.open_failed", path=directory),
                error=True,
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def _keep_current(self) -> None:
        conflict = self.selected_conflict()
        if conflict is None:
            return
        if not confirm(
            self,
            tr("ui.conflicts.keep_current_confirm", file=conflict.relative_path),
        ):
            return
        self._resolve(conflict, ConflictResolution.KEEP_CURRENT)

    def _keep_conflict(self) -> None:
        conflict = self.selected_conflict()
        if conflict is None:
            return
        key = (
            "ui.conflicts.keep_conflict_missing"
            if not conflict.original_exists
            else "ui.conflicts.keep_conflict_confirm"
        )
        if not confirm(self, tr(key, file=conflict.relative_path)):
            return
        self._resolve(conflict, ConflictResolution.KEEP_CONFLICT)

    def _resolve(self, conflict: ConflictFile, resolution: ConflictResolution) -> None:
        self._set_busy(True)
        self._show_status(tr("ui.conflicts.loading"))
        self._runner.run(
            lambda: resolve_conflict(conflict, resolution),
            on_success=lambda _result: self._resolved(conflict),
            on_error=self._failed,
        )

    def _resolved(self, conflict: ConflictFile) -> None:
        self._set_busy(False)
        self._conflicts = [item for item in self._conflicts if item != conflict]
        self._report = ConflictScanReport(
            conflicts=tuple(self._conflicts),
            failures=self._report.failures,
            scanned_folders=self._report.scanned_folders,
        )
        self._fill()
        self._show_status(tr("ui.conflicts.resolved", file=conflict.relative_path))
        self.resolved.emit(conflict)

    def _refresh(self) -> None:
        if self._scanner is None:
            return
        self._set_busy(True)
        self._show_status(tr("ui.conflicts.loading"))
        self._runner.run(
            self._scanner,
            on_success=self._refreshed,
            on_error=self._failed,
        )

    def _refreshed(self, report: object) -> None:
        self._set_busy(False)
        if not isinstance(report, ConflictScanReport):
            self._failed(tr("ui.error.unexpected", error=report))
            return
        self._report = report
        self._conflicts = list(report.conflicts)
        self._fill()

    def _failed(self, message: str) -> None:
        self._set_busy(False)
        self._show_status(message, error=True)

    def _show_status(self, message: str, *, error: bool = False) -> None:
        self.status_label.setText(message)
        self.status_label.setStyleSheet("color: #b00020;" if error else "")


def _format_size(size: int) -> str:
    """Размер в удобных единицах."""
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"
