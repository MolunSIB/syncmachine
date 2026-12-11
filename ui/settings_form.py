"""Форма глобальных настроек, общая для диалога и выдвижной панели.

Поля собраны по разделам: общие параметры, оформление, Syncthing и
идентификация. Форма не сохраняет файл сама: это делают диалог или панель,
чтобы одну и ту же проверку использовали оба варианта интерфейса.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core import paths
from core.bootstrap import BootstrapConfig, portable_data_dir
from core.config import DEFAULT_THEME, AppConfig, SyncthingConfig
from core.errors import SyncMachineError
from core.i18n import (
    active_locales_dir,
    available_locales,
    get_locale,
    install_default_catalogs,
    locale_name,
    tr,
)
from core.identity import Identity
from core.plugin_base import FolderPlugin
from core.sync_engine import SyncthingClient
from ui.async_task import TaskRunner
from ui.theme import (
    accent_text_color,
    normalize_accent,
    theme_keys,
    theme_label_key,
)


class DeviceIdClient(Protocol):
    """Минимальный клиент Syncthing, нужный для проверки подключения."""

    def my_device_id(self) -> str:
        """Возвращает device ID локального Syncthing."""


ClientFactory = Callable[[SyncthingConfig], DeviceIdClient]


class SettingsForm(QWidget):
    """Поля настроек без кнопок сохранения и отмены."""

    appearance_changed = Signal()

    def __init__(
        self,
        config: AppConfig,
        plugins: Sequence[FolderPlugin] = (),
        identity: Identity | None = None,
        parent: QWidget | None = None,
        *,
        client_factory: ClientFactory = SyncthingClient,
        bootstrap_config: BootstrapConfig | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._client_factory = client_factory
        self._runner = TaskRunner(self)
        self._accent = normalize_accent(config.accent)
        self._bootstrap = bootstrap_config
        self._custom_data_text = (
            str(bootstrap_config.data_path) if bootstrap_config is not None else ""
        )

        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._build_general(config, plugins), tr("ui.settings.general"))
        self.tabs.addTab(self._build_appearance(config), tr("ui.settings.appearance"))
        self.tabs.addTab(self._build_syncthing(config), tr("ui.settings.syncthing"))
        self.tabs.addTab(self._build_identity(identity), tr("ui.settings.identity"))

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("settingsStatus")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.status_label)

    # --- построение разделов ---------------------------------------------------

    def _build_general(
        self,
        config: AppConfig,
        plugins: Sequence[FolderPlugin],
    ) -> QWidget:
        page = QWidget(self)
        form = QFormLayout(page)

        self.language_combo = QComboBox(page)
        for code in available_locales():
            self.language_combo.addItem(locale_name(code), code)
        current_locale = config.locale or get_locale()
        index = self.language_combo.findData(current_locale)
        if index >= 0:
            self.language_combo.setCurrentIndex(index)

        self.locales_dir_edit = QLineEdit(page)
        self.locales_dir_edit.setReadOnly(True)
        self.locales_dir_edit.setText(str(active_locales_dir()))
        self.locales_open_button = QPushButton(tr("ui.main.open_folder"), page)
        self.locales_open_button.clicked.connect(self._open_locales_dir)
        locales_row = QWidget(page)
        locales_layout = QHBoxLayout(locales_row)
        locales_layout.setContentsMargins(0, 0, 0, 0)
        locales_layout.addWidget(self.locales_dir_edit)
        locales_layout.addWidget(self.locales_open_button)
        locales_hint = QLabel(tr("ui.settings.locales_hint"), page)
        locales_hint.setWordWrap(True)
        locales_hint.setObjectName("hint")

        self.syncmeta_edit = QLineEdit(page)
        self.syncmeta_edit.setText(config.syncmeta_dir or str(paths.syncmeta_dir()))
        self.syncmeta_browse = QPushButton(tr("ui.common.browse"), page)
        self.syncmeta_browse.clicked.connect(self._browse_syncmeta)
        syncmeta_row = QWidget(page)
        syncmeta_layout = QHBoxLayout(syncmeta_row)
        syncmeta_layout.setContentsMargins(0, 0, 0, 0)
        syncmeta_layout.addWidget(self.syncmeta_edit)
        syncmeta_layout.addWidget(self.syncmeta_browse)

        self.plugin_list = QListWidget(page)
        self.plugin_list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.plugin_list.setMaximumHeight(140)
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

        hint = QLabel(tr("ui.settings.language_hint"), page)
        hint.setWordWrap(True)
        hint.setObjectName("hint")

        self.data_dir_edit = QLineEdit(page)
        self.data_dir_edit.setReadOnly(True)
        self.data_browse_button = QPushButton(tr("ui.common.browse"), page)
        self.data_browse_button.clicked.connect(self._browse_data_dir)
        data_row = QWidget(page)
        data_layout = QHBoxLayout(data_row)
        data_layout.setContentsMargins(0, 0, 0, 0)
        data_layout.addWidget(self.data_dir_edit)
        data_layout.addWidget(self.data_browse_button)

        self.portable_check = QCheckBox(tr("ui.settings.portable"), page)
        self.portable_check.toggled.connect(self._on_portable_toggled)
        self.copy_data_check = QCheckBox(tr("ui.settings.copy_data"), page)
        self.copy_data_check.setChecked(True)
        self.data_hint = QLabel(tr("ui.settings.data_hint"), page)
        self.data_hint.setWordWrap(True)
        self.data_hint.setObjectName("hint")
        if self._bootstrap is not None:
            self.set_data_location(self._bootstrap)

        self.unsigned_check = QCheckBox(tr("ui.settings.allow_unsigned"), page)
        self.unsigned_check.setChecked(config.allow_unsigned_plugins)
        unsigned_hint = QLabel(tr("ui.settings.allow_unsigned_hint"), page)
        unsigned_hint.setWordWrap(True)
        unsigned_hint.setObjectName("hint")

        self.sync_notifications_check = QCheckBox(
            tr("ui.settings.sync_notifications"),
            page,
        )
        self.sync_notifications_check.setChecked(config.sync_notifications)
        self.sync_notifications_check.setToolTip(tr("ui.settings.sync_notifications_hint"))

        self.close_mode_combo = QComboBox(page)
        for key, label in (
            ("quit", "ui.settings.close_mode.quit"),
            ("tray", "ui.settings.close_mode.tray"),
            ("ask", "ui.settings.close_mode.ask"),
        ):
            self.close_mode_combo.addItem(tr(label), key)
        close_index = self.close_mode_combo.findData(config.close_mode)
        if close_index >= 0:
            self.close_mode_combo.setCurrentIndex(close_index)
        close_hint = QLabel(tr("ui.settings.close_mode_hint"), page)
        close_hint.setWordWrap(True)
        close_hint.setObjectName("hint")

        form.addRow(tr("ui.settings.language"), self.language_combo)
        form.addRow(tr("ui.settings.locales_dir"), locales_row)
        form.addRow(locales_hint)
        form.addRow(tr("ui.settings.syncmeta_dir"), syncmeta_row)
        if self._bootstrap is not None:
            form.addRow(tr("ui.settings.data_dir"), data_row)
            form.addRow(self.portable_check)
            form.addRow(self.copy_data_check)
            form.addRow(self.data_hint)
        form.addRow(tr("ui.settings.plugins"), self.plugin_list)
        form.addRow(self.unsigned_check)
        form.addRow(unsigned_hint)
        form.addRow(self.sync_notifications_check)
        form.addRow(tr("ui.settings.close_mode"), self.close_mode_combo)
        form.addRow(close_hint)
        form.addRow(hint)
        return page

    def _build_appearance(self, config: AppConfig) -> QWidget:
        page = QWidget(self)
        form = QFormLayout(page)

        self.theme_combo = QComboBox(page)
        for key in theme_keys():
            self.theme_combo.addItem(tr(theme_label_key(key)), key)
        theme_index = self.theme_combo.findData(config.theme)
        self.theme_combo.setCurrentIndex(theme_index if theme_index >= 0 else 0)
        self.theme_combo.currentIndexChanged.connect(self._on_appearance_changed)

        self.accent_button = QPushButton(page)
        self.accent_button.clicked.connect(self._pick_accent)
        self.accent_reset_button = QPushButton(tr("ui.settings.accent_reset"), page)
        self.accent_reset_button.clicked.connect(self._reset_accent)
        accent_row = QWidget(page)
        accent_layout = QHBoxLayout(accent_row)
        accent_layout.setContentsMargins(0, 0, 0, 0)
        accent_layout.addWidget(self.accent_button, 1)
        accent_layout.addWidget(self.accent_reset_button)
        self._update_accent_button()

        self.colorblind_check = QCheckBox(tr("ui.settings.colorblind"), page)
        self.colorblind_check.setChecked(config.colorblind)
        self.colorblind_check.toggled.connect(self._on_appearance_changed)

        hint = QLabel(tr("ui.settings.appearance_hint"), page)
        hint.setWordWrap(True)
        hint.setObjectName("hint")

        form.addRow(tr("ui.settings.theme"), self.theme_combo)
        form.addRow(tr("ui.settings.accent"), accent_row)
        form.addRow(self.colorblind_check)
        form.addRow(hint)
        return page

    def _build_syncthing(self, config: AppConfig) -> QWidget:
        page = QWidget(self)
        form = QFormLayout(page)

        self.url_edit = QLineEdit(config.syncthing.url, page)
        self.api_key_edit = QLineEdit(config.syncthing.api_key, page)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.timeout_spin = QDoubleSpinBox(page)
        self.timeout_spin.setRange(1.0, 600.0)
        self.timeout_spin.setDecimals(1)
        self.timeout_spin.setValue(config.syncthing.timeout)
        self.timeout_spin.setSuffix(f" {tr('ui.settings.seconds')}")

        self.check_button = QPushButton(tr("ui.settings.check_connection"), page)
        self.check_button.clicked.connect(self.check_connection)

        form.addRow(tr("ui.settings.url"), self.url_edit)
        form.addRow(tr("ui.settings.api_key"), self.api_key_edit)
        form.addRow(tr("ui.settings.timeout"), self.timeout_spin)
        form.addRow(self.check_button)
        return page

    def _build_identity(self, identity: Identity | None) -> QWidget:
        page = QWidget(self)
        form = QFormLayout(page)
        self.login_edit: QLineEdit | None = None
        self.public_key_edit: QLineEdit | None = None
        if identity is None:
            hint = QLabel(tr("ui.settings.no_identity"), page)
            hint.setWordWrap(True)
            form.addRow(hint)
            return page

        self.login_edit = QLineEdit(identity.login, page)
        self.login_edit.setReadOnly(True)
        self.public_key_edit = QLineEdit(identity.public_key, page)
        self.public_key_edit.setReadOnly(True)
        hint = QLabel(tr("ui.settings.identity_hint"), page)
        hint.setWordWrap(True)
        hint.setObjectName("hint")
        form.addRow(tr("ui.settings.login"), self.login_edit)
        form.addRow(tr("ui.settings.public_key"), self.public_key_edit)
        form.addRow(hint)
        return page

    # --- расположение данных ---------------------------------------------------

    def set_data_location(self, config: BootstrapConfig) -> None:
        """Показывает текущий каталог данных и режим переносимости."""
        self._bootstrap = config
        self._custom_data_text = str(config.data_path)
        self.portable_check.blockSignals(True)
        self.portable_check.setChecked(config.is_portable)
        self.portable_check.blockSignals(False)
        if config.is_portable:
            self.data_dir_edit.setText(str(portable_data_dir()))
            self.data_dir_edit.setReadOnly(True)
            self.data_browse_button.setEnabled(False)
        else:
            self.data_dir_edit.setText(str(config.data_path))
            self.data_dir_edit.setReadOnly(False)
            self.data_browse_button.setEnabled(True)

    def data_location(self) -> tuple[Path, bool] | None:
        """Выбранный каталог данных и признак переносимого режима."""
        if self._bootstrap is None:
            return None
        text = self.data_dir_edit.text().strip()
        return Path(text).expanduser(), self.portable_check.isChecked()

    def copy_current_data(self) -> bool:
        """Нужно ли скопировать данные в новый каталог."""
        return self.copy_data_check.isChecked()

    def _on_portable_toggled(self, checked: bool) -> None:
        if checked:
            current = self.data_dir_edit.text().strip()
            if current:
                self._custom_data_text = current
            self.data_dir_edit.setText(str(portable_data_dir()))
            self.data_dir_edit.setReadOnly(True)
            self.data_browse_button.setEnabled(False)
            return
        restored = self._custom_data_text or str(paths.app_home())
        if Path(restored).expanduser().resolve() == portable_data_dir().resolve():
            restored = str(paths.app_home())
        self.data_dir_edit.setText(restored)
        self.data_dir_edit.setReadOnly(False)
        self.data_browse_button.setEnabled(True)

    def _browse_data_dir(self) -> None:
        start = self.data_dir_edit.text().strip() or str(paths.app_home())
        directory = QFileDialog.getExistingDirectory(
            self,
            tr("ui.settings.data_dir"),
            start,
        )
        if directory:
            self._custom_data_text = directory
            self.data_dir_edit.setText(directory)

    # --- значения --------------------------------------------------------------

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
        theme = self.theme_combo.currentData()
        close_mode = self.close_mode_combo.currentData()
        config = AppConfig(
            syncthing=syncthing,
            syncmeta_dir=syncmeta_dir,
            locale=locale if isinstance(locale, str) else None,
            theme=theme if isinstance(theme, str) else DEFAULT_THEME,
            accent=self._accent,
            colorblind=self.colorblind_check.isChecked(),
            window_geometry=self._config.window_geometry,
            last_section=self._config.last_section,
            allow_unsigned_plugins=self.unsigned_check.isChecked(),
            sync_notifications=self.sync_notifications_check.isChecked(),
            close_mode=close_mode if isinstance(close_mode, str) else "quit",
            plugin_settings={
                key: dict(value) for key, value in self._config.plugin_settings.items()
            },
            folders=list(self._config.folders),
            version=self._config.version,
        )
        config.validate()
        return config

    def set_config(self, config: AppConfig) -> None:
        """Заполняет поля значениями новой конфигурации."""
        self._config = config
        self.url_edit.setText(config.syncthing.url)
        self.api_key_edit.setText(config.syncthing.api_key)
        self.timeout_spin.setValue(config.syncthing.timeout)
        locale_index = self.language_combo.findData(config.locale or get_locale())
        if locale_index >= 0:
            self.language_combo.setCurrentIndex(locale_index)
        self.syncmeta_edit.setText(config.syncmeta_dir or str(paths.syncmeta_dir()))
        theme_index = self.theme_combo.findData(config.theme)
        self.theme_combo.setCurrentIndex(theme_index if theme_index >= 0 else 0)
        self._accent = normalize_accent(config.accent)
        self._update_accent_button()
        self.colorblind_check.setChecked(config.colorblind)
        self.unsigned_check.setChecked(config.allow_unsigned_plugins)
        self.sync_notifications_check.setChecked(config.sync_notifications)
        close_index = self.close_mode_combo.findData(config.close_mode)
        if close_index >= 0:
            self.close_mode_combo.setCurrentIndex(close_index)
        self.show_status("")

    def set_accent(self, value: str | None) -> bool:
        """Устанавливает акцент; некорректное значение показывает ошибку."""
        normalized = normalize_accent(value)
        if value is not None and normalized is None:
            self.show_status(tr("error.config.accent_invalid", accent=value), error=True)
            return False
        self._accent = normalized
        self._update_accent_button()
        self.appearance_changed.emit()
        return True

    # --- проверка подключения --------------------------------------------------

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
            self.show_status(str(exc), error=True)
            return

        self.check_button.setEnabled(False)
        self.show_status(tr("ui.settings.checking"))
        client = self._client_factory(syncthing)
        self._runner.run(
            client.my_device_id,
            on_success=self._connection_ok,
            on_error=self._connection_failed,
        )

    def _connection_ok(self, device_id: object) -> None:
        self.check_button.setEnabled(True)
        self.show_status(tr("ui.settings.connection_ok", device_id=str(device_id)))

    def _connection_failed(self, message: str) -> None:
        self.check_button.setEnabled(True)
        self.show_status(tr("ui.settings.connection_failed", error=message), error=True)

    # --- служебное -------------------------------------------------------------

    def show_status(self, message: str, *, error: bool = False) -> None:
        """Показывает сообщение под полями."""
        self.status_label.setText(message)
        self.status_label.setStyleSheet("color: #f59e0b;" if error else "")

    def _open_locales_dir(self) -> None:
        """Открывает каталог переводов, чтобы файлы можно было править."""
        directory = install_default_catalogs() or active_locales_dir()
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))):
            self.show_status(tr("ui.main.open_folder_failed", error=directory), error=True)

    def _browse_syncmeta(self) -> None:
        start = self.syncmeta_edit.text().strip() or str(paths.app_home())
        directory = QFileDialog.getExistingDirectory(
            self,
            tr("ui.settings.syncmeta_dir"),
            start,
        )
        if directory:
            self.syncmeta_edit.setText(directory)

    def _pick_accent(self) -> None:
        initial = QColor(self._accent) if self._accent else QColor("#f0a03c")
        color = QColorDialog.getColor(initial, self, tr("ui.settings.accent"))
        if color.isValid():
            self.set_accent(color.name())

    def _reset_accent(self) -> None:
        self.set_accent(None)

    def _update_accent_button(self) -> None:
        if self._accent is None:
            self.accent_button.setText(tr("ui.settings.accent_default"))
            self.accent_button.setStyleSheet("")
            self.accent_reset_button.setEnabled(False)
            return
        self.accent_button.setText(self._accent.upper())
        self.accent_button.setStyleSheet(
            f"background: {self._accent}; "
            f"color: {accent_text_color(self._accent)}; font-weight: 600;"
        )
        self.accent_reset_button.setEnabled(True)

    def _on_appearance_changed(self) -> None:
        self.appearance_changed.emit()


__all__ = ["ClientFactory", "DeviceIdClient", "SettingsForm"]
