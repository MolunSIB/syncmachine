"""Глобальные настройки в отдельном окне.

Окно использует общую форму ``SettingsForm``: она же открывается в
выдвижной панели. Сохранение пишет ``config.json`` через ядро, а проверка
подключения выполняется в фоне.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core import paths
from core.config import AppConfig, save_config
from core.errors import SyncMachineError
from core.i18n import set_locale, tr
from core.identity import Identity
from core.plugin_base import FolderPlugin
from core.sync_engine import SyncthingClient
from ui.settings_form import ClientFactory, DeviceIdClient, SettingsForm

__all__ = ["ClientFactory", "DeviceIdClient", "SettingsDialog"]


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
        config_path: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._config_path = config_path
        self.setWindowTitle(tr("ui.settings.title"))
        self.setMinimumWidth(620)

        self.form = SettingsForm(
            config,
            plugins,
            identity,
            self,
            client_factory=client_factory,
        )
        # Публичные поля сохранены для совместимости с тестами и внешним кодом.
        self.url_edit = self.form.url_edit
        self.api_key_edit = self.form.api_key_edit
        self.timeout_spin = self.form.timeout_spin
        self.language_combo = self.form.language_combo
        self.locales_dir_edit = self.form.locales_dir_edit
        self.locales_open_button = self.form.locales_open_button
        self.syncmeta_edit = self.form.syncmeta_edit
        self.syncmeta_browse = self.form.syncmeta_browse
        self.plugin_list = self.form.plugin_list
        self.theme_combo = self.form.theme_combo
        self.accent_button = self.form.accent_button
        self.accent_reset_button = self.form.accent_reset_button
        self.colorblind_check = self.form.colorblind_check
        self.unsigned_check = self.form.unsigned_check
        self.login_edit = self.form.login_edit
        self.public_key_edit = self.form.public_key_edit
        self.status_label = self.form.status_label
        self.check_button = self.form.check_button

        self.save_button = QPushButton(tr("ui.common.save"), self)
        self.save_button.setDefault(True)
        self.cancel_button = QPushButton(tr("ui.common.cancel"), self)
        self.save_button.clicked.connect(self.save)
        self.cancel_button.clicked.connect(self.reject)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.cancel_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.form, 1)
        layout.addLayout(buttons)

    def collect_config(self) -> AppConfig:
        """Собирает конфигурацию из полей и проверяет её."""
        return self.form.collect_config()

    def check_connection(self) -> None:
        """Проверяет Syncthing в фоновом потоке."""
        self.form.check_connection()

    def save(self) -> None:
        """Проверяет поля, сохраняет конфиг и закрывает диалог."""
        try:
            config = self.collect_config()
        except SyncMachineError as exc:
            self.form.show_status(str(exc), error=True)
            return

        try:
            save_config(config, self._config_path)
        except SyncMachineError as exc:
            self.form.show_status(tr("ui.settings.save_failed", error=exc), error=True)
            return

        self._config = config
        if config.locale:
            try:
                set_locale(config.locale)
            except SyncMachineError as exc:
                self.form.show_status(str(exc), error=True)
                return

        self.form.show_status(tr("ui.settings.saved"))
        self.accept()

    def _show_status(self, message: str, *, error: bool = False) -> None:
        self.form.show_status(message, error=error)

    def _browse_syncmeta(self) -> None:
        self.form._browse_syncmeta()


def default_config_path() -> Path:
    """Путь конфигурации по умолчанию для внешнего кода."""
    return paths.config_path()
