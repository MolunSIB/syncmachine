"""Компактные всплывающие уведомления и простые диалоги.

Уведомления показываются поверх интерфейса в правом нижнем углу и не
участвуют в компоновке страниц: появление тоста не сдвигает таблицы и
кнопки. Информационные сообщения исчезают сами, ошибки остаются до закрытия,
а повторяющиеся сообщения не дублируются.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.i18n import tr

_DEFAULT_TIMEOUT_MS = {
    "info": 4500,
    "success": 4500,
    "warning": 7000,
    "error": 0,
}


class NotificationBanner(QFrame):
    """Одно компактное уведомление с необязательными кнопками решения."""

    accepted = Signal()
    rejected = Signal()
    dismissed = Signal()

    def __init__(
        self,
        title: str,
        message: str,
        *,
        actions: bool = False,
        severity: str = "info",
        timeout_ms: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("notificationBanner")
        self.setProperty("severity", severity)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.has_actions = actions

        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("notificationTitle")
        self.title_label.setWordWrap(True)
        self.message_label = QLabel(message, self)
        self.message_label.setObjectName("notificationMessage")
        self.message_label.setWordWrap(True)

        self.accept_button = QPushButton(tr("ui.notifications.accept"), self)
        self.accept_button.setObjectName("toastAction")
        self.reject_button = QPushButton(tr("ui.notifications.reject"), self)
        self.reject_button.setObjectName("toastAction")
        self.copy_button = QPushButton("⧉", self)
        self.copy_button.setObjectName("toastIcon")
        self.copy_button.setToolTip(tr("ui.notifications.copy_tooltip"))
        self.close_button = QPushButton("×", self)
        self.close_button.setObjectName("toastIcon")
        self.close_button.setToolTip(tr("ui.notifications.close_tooltip"))
        self.accept_button.clicked.connect(self._accept)
        self.reject_button.clicked.connect(self._reject)
        self.copy_button.clicked.connect(self._copy)
        self.close_button.clicked.connect(self._close)

        self.accept_button.setVisible(actions)
        self.reject_button.setVisible(actions)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(4)
        header.addWidget(self.title_label, 1)
        header.addWidget(self.copy_button)
        header.addWidget(self.close_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 8, 7)
        layout.setSpacing(3)
        layout.addLayout(header)
        layout.addWidget(self.message_label)
        if actions:
            actions_row = QHBoxLayout()
            actions_row.setContentsMargins(0, 0, 0, 0)
            actions_row.addWidget(self.accept_button)
            actions_row.addWidget(self.reject_button)
            actions_row.addStretch(1)
            layout.addLayout(actions_row)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._close)
        if timeout_ms > 0:
            self._timer.start(timeout_ms)

    def restart_timeout(self, timeout_ms: int) -> None:
        """Перезапускает автоскрытие, если оно включено."""
        if timeout_ms > 0:
            self._timer.start(timeout_ms)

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
    """Стопка тостов: новые сверху, старые удаляются по лимиту."""

    layout_changed = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        max_visible: int = 4,
        auto_dismiss: bool = True,
        max_width: int | None = 440,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("notificationStack")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        if max_width is not None:
            self.setMaximumWidth(max_width)
        self._max_visible = max(1, max_visible)
        self._auto_dismiss = auto_dismiss
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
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
        severity: str = "info",
        timeout_ms: int | None = None,
    ) -> NotificationBanner:
        """Добавляет уведомление и возвращает его виджет."""
        if self._auto_dismiss:
            timeout = (
                timeout_ms
                if timeout_ms is not None
                else (0 if actions else _DEFAULT_TIMEOUT_MS.get(severity, 4500))
            )
        else:
            timeout = 0
        for existing in self._banners:
            if existing.title_label.text() == title and existing.message_label.text() == message:
                existing.restart_timeout(timeout)
                return existing

        banner = NotificationBanner(
            title,
            message,
            actions=actions,
            severity=severity,
            timeout_ms=timeout,
            parent=self,
        )
        banner.accepted.connect(lambda: self._remove(banner))
        banner.rejected.connect(lambda: self._remove(banner))
        banner.dismissed.connect(lambda: self._remove(banner))

        while len(self._banners) >= self._max_visible:
            candidate = next(
                (item for item in reversed(self._banners) if not item.has_actions),
                self._banners[-1],
            )
            self._remove(candidate)

        self._layout.insertWidget(0, banner)
        self._banners.append(banner)
        self.layout_changed.emit()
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
        self.layout_changed.emit()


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
