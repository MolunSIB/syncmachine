"""Мастер первого запуска.

Показывает выбор каталогов и способа получения Syncthing. Долгие операции
(скачивание) выполняются в ``TaskRunner``, чтобы окно не замирало.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
    QWizard,
    QWizardPage,
)

from core import bootstrap
from core.bootstrap import BootstrapConfig
from core.errors import SyncMachineError, SyncthingInstallError
from core.i18n import LOCALE_ENV_VAR, available_locales, get_locale, locale_name, set_locale, tr
from core.syncthing_install import (
    bundled_syncthing_path,
    download_latest_syncthing,
    install_bundled_syncthing,
    install_external_syncthing,
    syncthing_binary_name,
)
from ui.async_task import TaskRunner

T = TypeVar("T")

PAGE_WELCOME = 0
PAGE_PATHS = 1
PAGE_SYNCTHING = 2
PAGE_SUMMARY = 3

SOURCE_EMBEDDED = "embedded"
SOURCE_EXTERNAL = "external"
SOURCE_DOWNLOAD = "downloaded"


class SetupWizard(QWizard):
    """Первый запуск: каталоги, язык и Syncthing."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        defaults: BootstrapConfig | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("ui.setup.title"))
        self.setWizardStyle(QWizard.WizardStyle.ModernStyle)
        self.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
        self.resize(680, 460)

        self.result_config: BootstrapConfig | None = None
        self._defaults = defaults or bootstrap.default_bootstrap_config()
        self._plugins_touched = False
        self._syncthing_touched = False
        self._runner: TaskRunner | None = None
        self._source_group = QButtonGroup(self)

        self.setPage(PAGE_WELCOME, self._build_welcome_page())
        self.setPage(PAGE_PATHS, self._build_paths_page())
        self.setPage(PAGE_SYNCTHING, self._build_syncthing_page())
        self.setPage(PAGE_SUMMARY, self._build_summary_page())
        self.currentIdChanged.connect(self._on_page_changed)

    def _build_welcome_page(self) -> QWizardPage:
        page = QWizardPage(self)
        page.setTitle(tr("ui.setup.welcome_title"))
        layout = QVBoxLayout(page)
        text = QLabel(tr("ui.setup.welcome_text"), page)
        text.setWordWrap(True)
        layout.addWidget(text)
        layout.addSpacing(12)

        form = QFormLayout()
        self.language_combo = QComboBox(page)
        for code in available_locales():
            self.language_combo.addItem(locale_name(code), code)
        current = get_locale()
        index = self.language_combo.findData(current)
        if index >= 0:
            self.language_combo.setCurrentIndex(index)
        form.addRow(tr("ui.setup.language"), self.language_combo)
        layout.addLayout(form)
        layout.addStretch(1)
        return page

    def _build_paths_page(self) -> QWizardPage:
        page = QWizardPage(self)
        page.setTitle(tr("ui.setup.paths_title"))
        page.setSubTitle(tr("ui.setup.paths_text"))
        layout = QVBoxLayout(page)
        form = QFormLayout()

        self.data_edit = QLineEdit(str(self._defaults.data_path), page)
        self.plugins_edit = QLineEdit(str(self._defaults.plugins_path), page)
        self.syncthing_dir_edit = QLineEdit(str(self._defaults.syncthing_path), page)

        self.data_edit.textEdited.connect(self._on_data_edited)
        self.plugins_edit.textEdited.connect(lambda _text: self._mark_touched("plugins"))
        self.syncthing_dir_edit.textEdited.connect(lambda _text: self._mark_touched("syncthing"))

        form.addRow(
            tr("ui.setup.data_dir"),
            self._path_row(page, self.data_edit, self._browse_data),
        )
        form.addRow(
            tr("ui.setup.plugins_dir"),
            self._path_row(page, self.plugins_edit, self._browse_plugins),
        )
        form.addRow(
            tr("ui.setup.syncthing_dir"),
            self._path_row(page, self.syncthing_dir_edit, self._browse_syncthing_dir),
        )
        layout.addLayout(form)
        hint = QLabel(tr("ui.setup.paths_hint"), page)
        hint.setWordWrap(True)
        hint.setObjectName("hint")
        layout.addWidget(hint)
        layout.addStretch(1)
        return page

    def _build_syncthing_page(self) -> QWizardPage:
        page = QWizardPage(self)
        page.setTitle(tr("ui.setup.syncthing_title"))
        page.setSubTitle(tr("ui.setup.syncthing_text"))
        layout = QVBoxLayout(page)

        self.source_embedded = QRadioButton(tr("ui.setup.source_embedded"), page)
        self.source_external = QRadioButton(tr("ui.setup.source_external"), page)
        self.source_download = QRadioButton(tr("ui.setup.source_download"), page)
        for button in (self.source_embedded, self.source_external, self.source_download):
            self._source_group.addButton(button)
            layout.addWidget(button)

        embedded_hint = QLabel(tr("ui.setup.embedded_hint"), page)
        embedded_hint.setWordWrap(True)
        embedded_hint.setObjectName("hint")
        layout.addWidget(embedded_hint)

        self.exe_edit = QLineEdit(page)
        self.exe_edit.setPlaceholderText(tr("ui.setup.exe_placeholder"))
        self.browse_exe_button = QPushButton(tr("ui.common.browse"), page)
        self.browse_exe_button.clicked.connect(self._browse_executable)
        exe_row = QHBoxLayout()
        exe_row.addWidget(self.exe_edit, 1)
        exe_row.addWidget(self.browse_exe_button)
        layout.addLayout(exe_row)

        external_hint = QLabel(tr("ui.setup.external_hint"), page)
        external_hint.setWordWrap(True)
        external_hint.setObjectName("hint")
        layout.addWidget(external_hint)

        download_hint = QLabel(tr("ui.setup.download_hint"), page)
        download_hint.setWordWrap(True)
        download_hint.setObjectName("hint")
        layout.addWidget(download_hint)

        license_note = QLabel(tr("ui.setup.license_note"), page)
        license_note.setWordWrap(True)
        license_note.setObjectName("hint")
        layout.addWidget(license_note)

        if bundled_syncthing_path().is_file():
            self.source_embedded.setChecked(True)
        else:
            self.source_download.setChecked(True)
        self.source_external.toggled.connect(self._update_source_fields)
        self._update_source_fields()
        layout.addStretch(1)
        return page

    def _build_summary_page(self) -> QWizardPage:
        page = QWizardPage(self)
        page.setTitle(tr("ui.setup.summary_title"))
        self.summary_label = QLabel(page)
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout = QVBoxLayout(page)
        layout.addWidget(self.summary_label)
        self.status_label = QLabel("", page)
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("status")
        layout.addWidget(self.status_label)
        layout.addStretch(1)
        return page

    def _path_row(self, page: QWidget, edit: QLineEdit, handler: Callable[[], None]) -> QWidget:
        container = QWidget(page)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(edit, 1)
        button = QPushButton(tr("ui.common.browse"), container)
        button.clicked.connect(lambda _checked=False: handler())
        layout.addWidget(button)
        return container

    def _on_data_edited(self, text: str) -> None:
        if not self._plugins_touched:
            self.plugins_edit.setText(str(Path(text) / "plugins"))
        if not self._syncthing_touched:
            self.syncthing_dir_edit.setText(str(Path(text) / "syncthing"))

    def _mark_touched(self, field: str) -> None:
        if field == "plugins":
            self._plugins_touched = True
        elif field == "syncthing":
            self._syncthing_touched = True

    def _browse_data(self) -> None:
        self._choose_directory(self.data_edit)

    def _browse_plugins(self) -> None:
        self._choose_directory(self.plugins_edit)
        self._plugins_touched = True

    def _browse_syncthing_dir(self) -> None:
        self._choose_directory(self.syncthing_dir_edit)
        self._syncthing_touched = True

    def _choose_directory(self, edit: QLineEdit) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            tr("ui.setup.choose_directory"),
            edit.text().strip() or str(Path.home()),
        )
        if selected:
            edit.setText(selected)

    def _browse_executable(self) -> None:
        selected, _filter = QFileDialog.getOpenFileName(
            self,
            tr("ui.setup.choose_exe", name=syncthing_binary_name()),
            "",
            tr("ui.setup.exe_filter", name=syncthing_binary_name()),
        )
        if selected:
            self.source_external.setChecked(True)
            self.exe_edit.setText(selected)

    def _update_source_fields(self) -> None:
        external = self.source_external.isChecked()
        self.exe_edit.setEnabled(external)
        self.browse_exe_button.setEnabled(external)

    def _selected_source(self) -> str:
        if self.source_embedded.isChecked():
            return SOURCE_EMBEDDED
        if self.source_external.isChecked():
            return SOURCE_EXTERNAL
        return SOURCE_DOWNLOAD

    def _config_from_fields(self) -> BootstrapConfig:
        config = BootstrapConfig(
            data_dir=self.data_edit.text().strip(),
            plugins_dir=self.plugins_edit.text().strip(),
            syncthing_dir=self.syncthing_dir_edit.text().strip(),
            syncthing_source=self._selected_source(),
        )
        config.validate()
        return config

    def _validate_paths(self) -> bool:
        try:
            self._config_from_fields()
        except SyncMachineError as exc:
            self._show_error(str(exc))
            return False
        return True

    def _validate_syncthing(self) -> bool:
        source = self._selected_source()
        if source == SOURCE_EMBEDDED and not bundled_syncthing_path().is_file():
            self._show_error(
                tr("error.syncthing_install.bundled_missing", path=bundled_syncthing_path())
            )
            return False
        if source == SOURCE_EXTERNAL:
            selected = Path(self.exe_edit.text().strip()).expanduser()
            if not selected.is_file():
                self._show_error(tr("error.syncthing_install.external_missing", path=selected))
                return False
        return True

    def validateCurrentPage(self) -> bool:
        """Проверяет текущую страницу перед переходом дальше."""
        current = self.currentId()
        if current == PAGE_PATHS and not self._validate_paths():
            return False
        if current == PAGE_SYNCTHING and not self._validate_syncthing():
            return False
        return super().validateCurrentPage()

    def _on_page_changed(self, page_id: int) -> None:
        if page_id == PAGE_SUMMARY:
            self._update_summary()

    def _update_summary(self) -> None:
        try:
            self._config_from_fields()
        except SyncMachineError:
            return
        source_key = {
            SOURCE_EMBEDDED: "ui.setup.summary_embedded",
            SOURCE_EXTERNAL: "ui.setup.summary_external",
            SOURCE_DOWNLOAD: "ui.setup.summary_download",
        }.get(self._selected_source(), "ui.setup.summary_embedded")
        self.summary_label.setText(
            tr(
                "ui.setup.summary_text",
                data=self.data_edit.text().strip(),
                plugins=self.plugins_edit.text().strip(),
                syncthing=self.syncthing_dir_edit.text().strip(),
                source=tr(source_key),
            )
        )

    def accept(self) -> None:
        """Создаёт каталоги, устанавливает Syncthing и закрывает мастер."""
        if not self._validate_paths() or not self._validate_syncthing():
            return
        try:
            config = self._install()
        except SyncMachineError as exc:
            self._show_error(str(exc))
            return
        self.result_config = config
        self._apply_language()
        super().accept()

    def _install(self) -> BootstrapConfig:
        config = self._config_from_fields()
        bootstrap.ensure_directories(config)
        self.status_label.setText(tr("ui.setup.installing"))
        source = config.syncthing_source
        if source == SOURCE_EMBEDDED:
            install_bundled_syncthing(config.syncthing_path)
        elif source == SOURCE_EXTERNAL:
            install_external_syncthing(
                Path(self.exe_edit.text().strip()).expanduser(),
                config.syncthing_path,
            )
        else:
            self._run_task(lambda: download_latest_syncthing(config.syncthing_path))
        if not config.syncthing_executable.is_file():
            raise SyncthingInstallError(
                tr(
                    "error.syncthing_install.binary_missing",
                    path=config.syncthing_executable,
                )
            )
        return config

    def _run_task(self, func: Callable[[], T]) -> T:
        loop = QEventLoop(self)
        result: dict[str, Any] = {}
        errors: dict[str, str] = {}
        self._runner = TaskRunner(self)

        def success(value: object) -> None:
            result["value"] = value
            loop.quit()

        def failure(message: str) -> None:
            errors["message"] = message
            loop.quit()

        self._runner.run(func, on_success=success, on_error=failure)
        loop.exec()
        if "message" in errors:
            raise SyncthingInstallError(errors["message"])
        return result["value"]

    def _apply_language(self) -> None:
        code = self.language_combo.currentData()
        if isinstance(code, str) and code:
            os.environ[LOCALE_ENV_VAR] = code
            set_locale(code)

    def _show_error(self, message: str) -> None:
        self.status_label.setText(message)
        QMessageBox.warning(self, tr("ui.setup.error_title"), message)


def run_setup_wizard(parent: QWidget | None = None) -> BootstrapConfig | None:
    """Показывает мастер; при отказе пользователя возвращает None."""
    wizard = SetupWizard(parent)
    if wizard.exec() == QDialog.DialogCode.Accepted:
        return wizard.result_config
    return None


__all__ = ["SetupWizard", "run_setup_wizard"]
