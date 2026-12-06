"""Диалог истории версий Syncthing.

Слева перечислены файлы, для которых есть сохранённые версии, справа —
версии выбранного файла. Восстановление и удаление выполняются в фоновом
потоке, чтобы интерфейс не зависал на медленном диске.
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
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr
from core.versions import (
    FileVersion,
    VersionScanReport,
    delete_version,
    restore_version,
)
from ui.async_task import TaskRunner
from ui.notifications import confirm

_GroupKey = tuple[str, str]


class VersionsDialog(QDialog):
    """История версий и действия по выбранной версии."""

    changed = Signal(str, object)

    def __init__(
        self,
        report: VersionScanReport,
        *,
        scanner: Callable[[], VersionScanReport] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._report = report
        self._scanner = scanner
        self._versions: list[FileVersion] = list(report.versions)
        self._groups: list[tuple[str, str, list[FileVersion]]] = []
        self._visible_groups: list[tuple[str, str, list[FileVersion]]] = []
        self._current: list[FileVersion] = []
        self._shown_folder_id: str | None = None
        self._shown_relative: str | None = None
        self._pending_status: str | None = None
        self._runner = TaskRunner(self)
        self._busy = False

        self.setWindowTitle(tr("ui.versions.title"))
        self.setMinimumSize(900, 520)

        self.hint_label = QLabel(tr("ui.versions.hint"), self)
        self.hint_label.setWordWrap(True)
        self.hint_label.setObjectName("hint")

        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText(tr("ui.versions.search_placeholder"))
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(lambda _text: self._fill_files())

        self.files_list = QListWidget(self)
        self.files_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.files_list.itemSelectionChanged.connect(self._on_file_selected)

        self.versions_table = QTableWidget(0, 4, self)
        self.versions_table.setHorizontalHeaderLabels(
            [
                tr("ui.versions.time"),
                tr("ui.versions.size"),
                tr("ui.versions.stored_as"),
                tr("ui.versions.type"),
            ]
        )
        self.versions_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.versions_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.versions_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.versions_table.horizontalHeader().setStretchLastSection(True)
        self.versions_table.itemSelectionChanged.connect(self._update_buttons)

        left = QWidget(self)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_title = QLabel(tr("ui.versions.files"), left)
        left_title.setObjectName("sectionTitle")
        left_layout.addWidget(left_title)
        left_layout.addWidget(self.files_list, 1)

        right = QWidget(self)
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.original_label = QLabel("", right)
        self.original_label.setObjectName("hint")
        self.original_label.setWordWrap(True)
        right_layout.addWidget(self.original_label)
        right_layout.addWidget(self.versions_table, 1)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.addWidget(left)
        self.splitter.addWidget(right)
        self.splitter.setSizes([320, 560])

        self.empty_label = QLabel(tr("ui.versions.empty"), self)
        self.empty_label.setObjectName("hint")
        self.empty_label.setWordWrap(True)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.failures_label = QLabel("", self)
        self.failures_label.setObjectName("hint")
        self.failures_label.setWordWrap(True)
        self.failures_label.setStyleSheet("color: #b00020;")

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)

        self.open_button = QPushButton(tr("ui.versions.open_folder"), self)
        self.restore_button = QPushButton(tr("ui.versions.restore"), self)
        self.delete_button = QPushButton(tr("ui.versions.delete"), self)
        self.refresh_button = QPushButton(tr("ui.versions.refresh"), self)
        self.close_button = QPushButton(tr("ui.common.close"), self)
        self.open_button.clicked.connect(self._open_folder)
        self.restore_button.clicked.connect(self._restore)
        self.delete_button.clicked.connect(self._delete)
        self.refresh_button.clicked.connect(self._refresh)
        self.close_button.clicked.connect(self.accept)
        self.refresh_button.setEnabled(scanner is not None)

        buttons = QHBoxLayout()
        buttons.addWidget(self.open_button)
        buttons.addWidget(self.restore_button)
        buttons.addWidget(self.delete_button)
        buttons.addStretch(1)
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.close_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.search_edit)
        layout.addWidget(self.splitter, 1)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.failures_label)
        layout.addWidget(self.status_label)
        layout.addLayout(buttons)

        self._rebuild()

    @property
    def busy(self) -> bool:
        """Выполняется ли фоновая операция."""
        return self._busy

    def selected_version(self) -> FileVersion | None:
        """Выбранная версия или ``None``."""
        row = self.versions_table.currentRow()
        if row < 0 or row >= len(self._current):
            return None
        return self._current[row]

    def _selected_group_key(self) -> _GroupKey | None:
        item = self.files_list.currentItem()
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(value, tuple) and len(value) == 2:
            return str(value[0]), str(value[1])
        return None

    def _filtered_groups(self) -> list[tuple[str, str, list[FileVersion]]]:
        query = self.search_edit.text().strip().casefold()
        if not query:
            return list(self._groups)
        result: list[tuple[str, str, list[FileVersion]]] = []
        for key, relative, versions in self._groups:
            first = versions[0]
            haystack = " ".join(
                [first.folder_label.casefold(), relative.casefold()]
                + [item.version_relative.casefold() for item in versions]
            )
            if query in haystack:
                result.append((key, relative, versions))
        return result

    def _fill_files(self) -> None:
        previous = self._selected_group_key()
        self._visible_groups = self._filtered_groups()

        self.files_list.blockSignals(True)
        self.files_list.clear()
        target = 0
        for row, (folder_id, relative, versions) in enumerate(self._visible_groups):
            first = versions[0]
            item = QListWidgetItem(f"{first.folder_label} — {relative}")
            item.setData(Qt.ItemDataRole.UserRole, (folder_id, relative))
            item.setToolTip(str(first.original_path))
            self.files_list.addItem(item)
            if previous == (folder_id, relative):
                target = row
        self.files_list.blockSignals(False)

        has_groups = bool(self._groups)
        has_visible = bool(self._visible_groups)
        self.splitter.setVisible(has_visible)
        self.empty_label.setVisible(not has_visible)
        if not has_visible:
            self._current = []
            self.original_label.clear()
            self._fill_versions()
            if has_groups:
                self.empty_label.setText(tr("ui.versions.no_matches"))
            else:
                self.empty_label.setText(tr("ui.versions.empty"))
            self._show_default_status()
            return

        self.files_list.setCurrentRow(target)
        self._show_group(target)
        self._show_default_status()

    def _on_file_selected(self) -> None:
        row = self.files_list.currentRow()
        if row < 0 or row >= len(self._visible_groups):
            return
        self._show_group(row)

    def _show_group(self, row: int) -> None:
        if row < 0 or row >= len(self._visible_groups):
            return
        folder_id, relative, versions = self._visible_groups[row]
        if folder_id != self._shown_folder_id or relative != self._shown_relative:
            self._shown_folder_id = folder_id
            self._shown_relative = relative
            self._current = list(versions)
            self._fill_versions()
        first = self._current[0] if self._current else None
        if first is None:
            self.original_label.clear()
            return
        state = (
            tr("ui.versions.original_exists")
            if first.original_exists
            else tr("ui.versions.original_missing")
        )
        self.original_label.setText(
            tr("ui.versions.original_line", file=first.original_relative, state=state)
        )

    def _fill_versions(self) -> None:
        self.versions_table.blockSignals(True)
        self.versions_table.setRowCount(len(self._current))
        for row, version in enumerate(self._current):
            time_item = QTableWidgetItem(_format_time(version.version_time))
            time_item.setData(Qt.ItemDataRole.UserRole, row)
            self.versions_table.setItem(row, 0, time_item)
            self.versions_table.setItem(row, 1, QTableWidgetItem(_format_size(version.size)))
            stored_item = QTableWidgetItem(version.version_relative)
            stored_item.setToolTip(str(version.version_path))
            self.versions_table.setItem(row, 2, stored_item)
            kind = (
                tr("ui.versions.type_tagged") if version.tagged else tr("ui.versions.type_trashcan")
            )
            self.versions_table.setItem(row, 3, QTableWidgetItem(kind))
        self.versions_table.blockSignals(False)
        self.versions_table.resizeColumnsToContents()
        if self._current:
            self.versions_table.selectRow(0)
        self._update_buttons()

    def _rebuild(self) -> None:
        self._groups = _group_versions(self._versions)
        self._shown_folder_id = None
        self._shown_relative = None
        self._fill_files()
        self._show_failures()

    def _show_failures(self) -> None:
        failures = self._report.failures
        if failures:
            self.failures_label.setText(tr("ui.versions.failures", details="\n".join(failures)))
        else:
            self.failures_label.clear()

    def _show_default_status(self) -> None:
        if self._groups:
            self._show_status(
                tr(
                    "ui.versions.files_found",
                    count=len(self._groups),
                    versions=len(self._versions),
                )
            )
        elif self._report.failures:
            self._show_status(tr("ui.versions.scan_failed"), error=True)
        else:
            self._show_status(tr("ui.versions.empty"))

    def _update_buttons(self) -> None:
        selected = self.selected_version() is not None
        enabled = selected and not self._busy
        self.files_list.setEnabled(not self._busy)
        self.versions_table.setEnabled(not self._busy)
        self.open_button.setEnabled(enabled)
        self.restore_button.setEnabled(enabled)
        self.delete_button.setEnabled(enabled)
        self.refresh_button.setEnabled(self._scanner is not None and not self._busy)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_buttons()

    def _open_folder(self) -> None:
        version = self.selected_version()
        if version is None:
            return
        directory = version.original_path.parent
        if not directory.is_dir():
            directory = version.version_path.parent
        if not directory.is_dir():
            self._show_status(tr("ui.versions.open_failed", path=directory), error=True)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def _restore(self) -> None:
        version = self.selected_version()
        if version is None:
            return
        key = (
            "ui.versions.restore_confirm"
            if version.original_exists
            else "ui.versions.restore_confirm_missing"
        )
        if not confirm(
            self,
            tr(
                key,
                file=version.original_relative,
                time=_format_time(version.version_time),
            ),
        ):
            return
        self._run(version, "restore", lambda: restore_version(version))

    def _delete(self) -> None:
        version = self.selected_version()
        if version is None:
            return
        if not confirm(
            self,
            tr(
                "ui.versions.delete_confirm",
                file=version.original_relative,
                time=_format_time(version.version_time),
            ),
        ):
            return
        self._run(version, "delete", lambda: delete_version(version))

    def _run(self, version: FileVersion, operation: str, task: Callable[[], None]) -> None:
        self._set_busy(True)
        self._pending_status = None
        self._show_status(tr("ui.versions.loading"))
        self._runner.run(
            task,
            on_success=lambda _result: self._operation_done(operation, version),
            on_error=self._failed,
        )

    def _operation_done(self, operation: str, version: FileVersion) -> None:
        self._set_busy(False)
        key = "ui.versions.restored" if operation == "restore" else "ui.versions.deleted"
        message = tr(key, file=version.original_relative)
        self.changed.emit(operation, version)
        self._pending_status = message
        if self._scanner is not None:
            self._refresh()
            return
        self._versions = [item for item in self._versions if item != version]
        self._rebuild()
        self._pending_status = None
        self._show_status(message)

    def _refresh(self) -> None:
        if self._scanner is None:
            return
        self._set_busy(True)
        self._show_status(tr("ui.versions.loading"))
        self._runner.run(self._scanner, on_success=self._refreshed, on_error=self._failed)

    def _refreshed(self, report: object) -> None:
        self._set_busy(False)
        if not isinstance(report, VersionScanReport):
            self._failed(tr("ui.error.unexpected", error=report))
            return
        self._report = report
        self._versions = list(report.versions)
        self._rebuild()
        message = self._pending_status
        self._pending_status = None
        if message is not None:
            self._show_status(message)

    def _failed(self, message: str) -> None:
        self._set_busy(False)
        self._pending_status = None
        self._show_status(message, error=True)

    def _show_status(self, message: str, *, error: bool = False) -> None:
        self.status_label.setText(message)
        self.status_label.setStyleSheet("color: #b00020;" if error else "")


def _group_versions(
    versions: list[FileVersion],
) -> list[tuple[str, str, list[FileVersion]]]:
    """Группирует версии по папке и исходному файлу."""
    grouped: dict[_GroupKey, list[FileVersion]] = {}
    for version in versions:
        grouped.setdefault((version.folder_id, version.original_relative), []).append(version)

    result: list[tuple[str, str, list[FileVersion]]] = []
    for (folder_id, relative), items in grouped.items():
        items.sort(key=lambda item: (-item.version_time, item.version_relative.casefold()))
        result.append((folder_id, relative, items))
    result.sort(
        key=lambda group: (
            group[2][0].folder_label.casefold(),
            group[1].casefold(),
        )
    )
    return result


def _format_time(timestamp: float) -> str:
    """Локальные дата и время версии."""
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")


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
