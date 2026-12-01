"""Всплывающие уведомления и простые диалоги.

Уведомление о новом пире показывает кнопки «Разрешить» и «Отклонить».
Остальные сообщения можно закрыть. Тексты приходят уже локализованными.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr


class NotificationBanner(QFrame):
    """Одно уведомление с необязательными кнопками решения."""

    accepted = Signal()
    rejected = Signal()
    dismissed = Signal()

    def __init__(
        self,
        title: str,
        message: str,
        *,
        actions: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("notificationBanner")
        self.setFrameShape(QFrame.Shape.StyledPanel)

        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("notificationTitle")
        self.title_label.setWordWrap(True)
        self.message_label = QLabel(message, self)
        self.message_label.setWordWrap(True)

        self.accept_button = QPushButton(tr("ui.notifications.accept"), self)
        self.reject_button = QPushButton(tr("ui.notifications.reject"), self)
        self.copy_button = QPushButton(tr("ui.common.copy"), self)
        self.close_button = QPushButton(tr("ui.common.close"), self)
        self.accept_button.clicked.connect(self._accept)
        self.reject_button.clicked.connect(self._reject)
        self.copy_button.clicked.connect(self._copy)
        self.close_button.clicked.connect(self._close)

        buttons = QHBoxLayout()
        if actions:
            buttons.addWidget(self.accept_button)
            buttons.addWidget(self.reject_button)
        buttons.addStretch(1)
        buttons.addWidget(self.copy_button)
        buttons.addWidget(self.close_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.title_label)
        layout.addWidget(self.message_label)
        layout.addLayout(buttons)

    def _accept(self) -> None:
        self.accepted.emit()

    def _reject(self) -> None:
        self.rejected.emit()

    def _copy(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(f"{self.title_label.text()}\n{self.message_label.text()}")

    def _close(self) -> None:
        self.dismissed.emit()


class NotificationStack(QWidget):
    """Стопка уведомлений: новые сверху, закрытые исчезают."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self._layout.addStretch(1)
        self._banners: list[NotificationBanner] = []

    def count(self) -> int:
        """Сколько уведомлений сейчас показано."""
        return len(self._banners)

    def show_notification(
        self,
        title: str,
        message: str,
        *,
        actions: bool = False,
    ) -> NotificationBanner:
        """Добавляет уведомление и возвращает его виджет."""
        banner = NotificationBanner(title, message, actions=actions, parent=self)
        banner.accepted.connect(lambda: self._remove(banner))
        banner.rejected.connect(lambda: self._remove(banner))
        banner.dismissed.connect(lambda: self._remove(banner))
        self._layout.insertWidget(0, banner)
        self._banners.append(banner)
        return banner

    def clear(self) -> None:
        """Убирает все уведомления."""
        for banner in list(self._banners):
            self._remove(banner)

    def _remove(self, banner: NotificationBanner) -> None:
        if banner not in self._banners:
            return
        self._banners.remove(banner)
        self._layout.removeWidget(banner)
        banner.setParent(None)
        banner.deleteLater()


def show_error(parent: QWidget | None, message: str, *, title: str | None = None) -> None:
    """Показывает модальное сообщение об ошибке."""
    box = _make_box(parent, QMessageBox.Icon.Critical, title or tr("ui.common.error"), message)
    box.exec()


def show_info(parent: QWidget | None, message: str, *, title: str | None = None) -> None:
    """Показывает модальное информационное сообщение."""
    box = _make_box(parent, QMessageBox.Icon.Information, title or tr("ui.common.info"), message)
    box.exec()


def confirm(parent: QWidget | None, message: str, *, title: str | None = None) -> bool:
    """Спрашивает подтверждение и возвращает выбор пользователя."""
    box = _make_box(parent, QMessageBox.Icon.Question, title or tr("ui.common.warning"), message)
    yes_button = box.addButton(QMessageBox.StandardButton.Yes)
    box.addButton(QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    box.exec()
    return box.clickedButton() is yes_button


def _make_box(
    parent: QWidget | None,
    icon: QMessageBox.Icon,
    title: str,
    message: str,
) -> QMessageBox:
    box = QMessageBox(parent) if parent is not None else QMessageBox()
    box.setIcon(icon)
    box.setWindowTitle(title)
    box.setText(message)
    return box
