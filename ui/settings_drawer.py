"""Выдвижная панель настроек справа.

Панель — единственный путь к настройкам приложения. Ширина анимируется,
поэтому контент не прыгает при открытии. Сохранение выполняет сама панель,
а главное окно получает готовую конфигурацию сигналом.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QByteArray, QEasingCurve, QPropertyAnimation, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.bootstrap import BootstrapConfig, relocate_data
from core.config import AppConfig, save_config
from core.errors import SyncMachineError
from core.i18n import set_locale, tr
from core.identity import Identity
from core.plugin_base import FolderPlugin
from core.sync_engine import SyncthingClient
from ui.settings_form import ClientFactory, SettingsForm

__all__ = ["SettingsDrawer"]

_MIN_WIDTH = 320
_MAX_WIDTH = 460
_ANIMATION_MS = 180


class SettingsDrawer(QFrame):
    """Правая панель настроек с плавным появлением."""

    saved = Signal(object)
    relocated = Signal(object)
    closed = Signal()

    def __init__(
        self,
        config: AppConfig,
        plugins: Sequence[FolderPlugin] = (),
        identity: Identity | None = None,
        parent: QWidget | None = None,
        *,
        client_factory: ClientFactory = SyncthingClient,
        config_path: Path | None = None,
        bootstrap_config: BootstrapConfig | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("settingsDrawer")
        self._config = config
        self._config_path = config_path
        self._bootstrap = bootstrap_config
        self._target_width = _MAX_WIDTH
        self._open = False
        self.setMaximumWidth(0)
        self.setMinimumWidth(0)

        title = QLabel(tr("ui.settings.drawer_title"), self)
        title.setObjectName("sectionTitle")
        self.close_button = QPushButton(tr("ui.common.close"), self)
        self.close_button.clicked.connect(self.close_drawer)
        header = QHBoxLayout()
        header.addWidget(title, 1)
        header.addWidget(self.close_button)

        self.form = SettingsForm(
            config,
            plugins,
            identity,
            self,
            client_factory=client_factory,
            bootstrap_config=bootstrap_config,
        )
        self.save_button = QPushButton(tr("ui.common.save"), self)
        self.save_button.setObjectName("primary")
        self.save_button.clicked.connect(self.save)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.save_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.addLayout(header)
        layout.addWidget(self.form, 1)
        layout.addLayout(buttons)

        self._animation = QPropertyAnimation(self, QByteArray(b"maximumWidth"), self)
        self._animation.setDuration(_ANIMATION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.finished.connect(self._animation_finished)

    @property
    def is_open(self) -> bool:
        """Открыта ли панель."""
        return self._open

    def set_config(self, config: AppConfig) -> None:
        """Обновляет поля перед открытием."""
        self._config = config
        self.form.set_config(config)

    def open_drawer(self) -> None:
        """Показывает панель и запускает анимацию ширины."""
        parent = self.parentWidget()
        available = parent.width() if parent is not None else _MAX_WIDTH
        self._target_width = max(_MIN_WIDTH, min(_MAX_WIDTH, available - 280))
        self._open = True
        self.show()
        self.raise_()
        self._animate(self.maximumWidth(), self._target_width)
        self.form.setFocus(Qt.FocusReason.OtherFocusReason)

    def close_drawer(self) -> None:
        """Скрывает панель после обратной анимации."""
        if not self._open:
            return
        self._open = False
        self._animate(self.maximumWidth(), 0)

    def toggle(self) -> None:
        """Открывает или закрывает панель."""
        if self._open:
            self.close_drawer()
        else:
            self.open_drawer()

    def save(self) -> None:
        """Сохраняет настройки и сообщает главному окну о результате."""
        try:
            config = self.form.collect_config()
        except SyncMachineError as exc:
            self.form.show_status(str(exc), error=True)
            return

        try:
            save_config(config, self._config_path)
        except SyncMachineError as exc:
            self.form.show_status(tr("ui.settings.save_failed", error=exc), error=True)
            return

        if config.locale:
            try:
                set_locale(config.locale)
            except SyncMachineError as exc:
                self.form.show_status(str(exc), error=True)
                return

        relocated = self._relocate_if_needed(config)
        if relocated is False:
            return

        self._config = config
        # Закрываемся до сигнала: главное окно может пересобрать интерфейс
        # при смене языка и удалить эту панель.
        self.close_drawer()
        self.saved.emit(config)

    def _relocate_if_needed(self, config: AppConfig) -> bool | None:
        """Переносит данные, если пользователь выбрал другой каталог.

        ``None`` означает, что каталог не менялся; ``False`` — ошибку,
        после которой панель остаётся открытой.
        """
        location = self.form.data_location()
        if location is None or self._bootstrap is None:
            return None
        target, portable = location
        current = self._bootstrap.data_path.resolve()
        if portable == self._bootstrap.is_portable and (
            portable or target.expanduser().resolve() == current
        ):
            return None
        try:
            new_bootstrap, _path = relocate_data(
                self._bootstrap,
                target,
                portable=portable,
                copy=self.form.copy_current_data(),
            )
            save_config(config, new_bootstrap.data_path / "config.json")
        except SyncMachineError as exc:
            self.form.show_status(str(exc), error=True)
            return False
        self._bootstrap = new_bootstrap
        self._config_path = new_bootstrap.data_path / "config.json"
        self.form.set_data_location(new_bootstrap)
        self.relocated.emit(new_bootstrap.data_path)
        return True

    def _animate(self, start: int, end: int) -> None:
        self._animation.stop()
        self._animation.setStartValue(start)
        self._animation.setEndValue(end)
        self._animation.start()

    def _animation_finished(self) -> None:
        if not self._open:
            self.hide()
            self.closed.emit()
