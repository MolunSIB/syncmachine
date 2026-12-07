"""Сводка синхронизации с подсказкой следующего шага.

Виджет не знает, откуда берутся данные: главное окно передаёт готовый тон,
заголовок, пояснение и действие. Кнопка действия сообщает наружу строковый
идентификатор, чтобы окно само решило, что открыть.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

__all__ = ["SyncOverview"]


class SyncOverview(QFrame):
    """Карточка «что происходит сейчас» с кнопкой следующего шага."""

    action_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("syncOverview")
        self.setProperty("tone", "neutral")

        self.title_label = QLabel(self)
        self.title_label.setObjectName("syncOverviewTitle")
        self.title_label.setWordWrap(True)
        self.detail_label = QLabel(self)
        self.detail_label.setObjectName("syncOverviewDetail")
        self.detail_label.setWordWrap(True)

        self.action_button = QPushButton(self)
        self.action_button.setObjectName("primary")
        self.action_button.hide()
        self.action_button.clicked.connect(self._emit_action)

        texts = QVBoxLayout()
        texts.setContentsMargins(0, 0, 0, 0)
        texts.setSpacing(2)
        texts.addWidget(self.title_label)
        texts.addWidget(self.detail_label)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(12)
        layout.addLayout(texts, 1)
        layout.addWidget(self.action_button)

        self._action: str | None = None

    def set_summary(
        self,
        *,
        tone: str,
        title: str,
        detail: str,
        action: str | None = None,
        action_label: str | None = None,
    ) -> None:
        """Обновляет карточку и показывает действие, если оно задано."""
        self.setProperty("tone", tone)
        self.style().unpolish(self)
        self.style().polish(self)
        self.title_label.setText(title)
        self.detail_label.setText(detail)
        self._action = action
        if action is not None and action_label is not None:
            self.action_button.setText(action_label)
            self.action_button.show()
        else:
            self.action_button.hide()

    def _emit_action(self) -> None:
        if self._action is not None:
            self.action_requested.emit(self._action)
