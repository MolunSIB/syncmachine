"""Глобальные настройки: Syncthing API, язык, ``_syncmeta``, плагины, логин.

Проверка подключения выполняется в фоне, чтобы окно не замирало на время
сетевого запроса. Сохранение пишет ``config.json`` через ядро.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core import paths
from core.config import AppConfig, SyncthingConfig, save_config
from core.errors import SyncMachineError
from core.i18n import available_locales, get_locale, locale_name, set_locale, tr
from core.identity import Identity
from core.plugin_base import FolderPlugin
from core.sync_engine import SyncthingClient
from ui.async_task import TaskRunner


class DeviceIdClient(Protocol):
    """Минимальный клиент Syncthing, нужный для проверки подключения."""

    def my_device_id(self) -> str:
        """Возвращает device ID локального Syncthing."""


ClientFactory = Callable[[SyncthingConfig], DeviceIdClient]


class SettingsDialog(QDialog):
    """Диалог глобальных настроек приложения."""

    def __init__(
        self,
        config: AppConfig,
        plugins: Sequence[FolderPlugin] = (),
        identity: Identity | None = None,
        parent: QWidget | None = None,
        *,
        client_factory: ClientFactory = SyncthingClient,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._client_factory = client_factory
        self._runner = TaskRunner(self)
        self.setWindowTitle(tr("ui.settings.title"))
        self.setMinimumWidth(560)

        self.url_edit = QLineEdit(config.syncthing.url, self)
        self.api_key_edit = QLineEdit(config.syncthing.api_key, self)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.timeout_spin = QDoubleSpinBox(self)
        self.timeout_spin.setRange(1.0, 600.0)
        self.timeout_spin.setDecimals(1)
        self.timeout_spin.setValue(config.syncthing.timeout)
        self.timeout_spin.setSuffix(f" {tr('ui.settings.seconds')}")

        self.language_combo = QComboBox(self)
        for code in available_locales():
            self.language_combo.addItem(locale_name(code), code)
        current_locale = config.locale or get_locale()
        index = self.language_combo.findData(current_locale)
        if index >= 0:
            self.language_combo.setCurrentIndex(index)

        self.syncmeta_edit = QLineEdit(self)
        self.syncmeta_edit.setText(config.syncmeta_dir or str(paths.syncmeta_dir()))
        self.syncmeta_browse = QPushButton(tr("ui.common.browse"), self)
        self.syncmeta_browse.clicked.connect(self._browse_syncmeta)
        syncmeta_row = QWidget(self)
        syncmeta_layout = QHBoxLayout(syncmeta_row)
        syncmeta_layout.setContentsMargins(0, 0, 0, 0)
        syncmeta_layout.addWidget(self.syncmeta_edit)
        syncmeta_layout.addWidget(self.syncmeta_browse)

        self.plugin_list = QListWidget(self)
        self.plugin_list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.plugin_list.setMaximumHeight(120)
        if plugins:
            for plugin in plugins:
                self.plugin_list.addItem(
                    tr(
                        "ui.settings.plugin_line",
                        title=plugin.title,
                        plugin_id=plugin.plugin_id,
                    )
                )
        else:
            self.plugin_list.addItem(tr("ui.settings.no_plugins"))

        form = QFormLayout()
        form.addRow(tr("ui.settings.url"), self.url_edit)
        form.addRow(tr("ui.settings.api_key"), self.api_key_edit)
        form.addRow(tr("ui.settings.timeout"), self.timeout_spin)
        form.addRow(tr("ui.settings.language"), self.language_combo)
        form.addRow(tr("ui.settings.syncmeta_dir"), syncmeta_row)
        form.addRow(tr("ui.settings.plugins"), self.plugin_list)

        self.login_edit: QLineEdit | None = None
        self.public_key_edit: QLineEdit | None = None
        if identity is not None:
            self.login_edit = QLineEdit(identity.login, self)
            self.login_edit.setReadOnly(True)
            self.public_key_edit = QLineEdit(identity.public_key, self)
            self.public_key_edit.setReadOnly(True)
            form.addRow(tr("ui.settings.login"), self.login_edit)
            form.addRow(tr("ui.settings.public_key"), self.public_key_edit)

        hint = QLabel(tr("ui.settings.language_hint"), self)
        hint.setWordWrap(True)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("settingsStatus")

        self.check_button = QPushButton(tr("ui.settings.check_connection"), self)
        self.save_button = QPushButton(tr("ui.common.save"), self)
        self.save_button.setDefault(True)
        self.cancel_button = QPushButton(tr("ui.common.cancel"), self)
        self.check_button.clicked.connect(self.check_connection)
        self.save_button.clicked.connect(self.save)
        self.cancel_button.clicked.connect(self.reject)

        buttons = QHBoxLayout()
        buttons.addWidget(self.check_button)
        buttons.addStretch(1)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.cancel_button)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(hint)
        layout.addWidget(self.status_label)
        layout.addLayout(buttons)

    def collect_config(self) -> AppConfig:
        """Собирает конфигурацию из полей и проверяет её."""
        syncthing = SyncthingConfig(
            url=self.url_edit.text().strip(),
            api_key=self.api_key_edit.text().strip(),
            timeout=float(self.timeout_spin.value()),
        )
        syncthing.validate()

        text = self.syncmeta_edit.text().strip()
        syncmeta_dir: str | None = None
        if text and Path(text).expanduser().resolve() != paths.syncmeta_dir().resolve():
            syncmeta_dir = text

        locale = self.language_combo.currentData()
        config = AppConfig(
            syncthing=syncthing,
            syncmeta_dir=syncmeta_dir,
            locale=locale if isinstance(locale, str) else None,
            plugin_settings={
                key: dict(value) for key, value in self._config.plugin_settings.items()
            },
            folders=list(self._config.folders),
            version=self._config.version,
        )
        config.validate()
        return config

    def check_connection(self) -> None:
        """Проверяет Syncthing в фоновом потоке."""
        try:
            syncthing = SyncthingConfig(
                url=self.url_edit.text().strip(),
                api_key=self.api_key_edit.text().strip(),
                timeout=float(self.timeout_spin.value()),
            )
            syncthing.validate()
        except SyncMachineError as exc:
            self._show_status(str(exc), error=True)
            return

        self.check_button.setEnabled(False)
        self._show_status(tr("ui.settings.checking"))
        client = self._client_factory(syncthing)
        self._runner.run(
            client.my_device_id,
            on_success=self._connection_ok,
            on_error=self._connection_failed,
        )

    def save(self) -> None:
        """Проверяет поля, сохраняет конфиг и закрывает диалог."""
        try:
            config = self.collect_config()
        except SyncMachineError as exc:
            self._show_status(str(exc), error=True)
            return

        try:
            save_config(config)
        except SyncMachineError as exc:
            self._show_status(tr("ui.settings.save_failed", error=exc), error=True)
            return

        self._config = config
        if config.locale:
            try:
                set_locale(config.locale)
            except SyncMachineError as exc:
                self._show_status(str(exc), error=True)
                return

        self._show_status(tr("ui.settings.saved"))
        self.accept()

    def _browse_syncmeta(self) -> None:
        start = self.syncmeta_edit.text().strip() or str(paths.app_home())
        directory = QFileDialog.getExistingDirectory(
            self,
            tr("ui.settings.syncmeta_dir"),
            start,
        )
        if directory:
            self.syncmeta_edit.setText(directory)

    def _connection_ok(self, device_id: object) -> None:
        self.check_button.setEnabled(True)
        self._show_status(tr("ui.settings.connection_ok", device_id=str(device_id)))

    def _connection_failed(self, message: str) -> None:
        self.check_button.setEnabled(True)
        self._show_status(tr("ui.settings.connection_failed", error=message), error=True)

    def _show_status(self, message: str, *, error: bool = False) -> None:
        self.status_label.setText(message)
        self.status_label.setStyleSheet("color: #b00020;" if error else "")
