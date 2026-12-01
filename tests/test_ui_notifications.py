"""Тесты уведомлений (шаг 11)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from ui.notifications import NotificationBanner, NotificationStack


def test_banner_accept(qtbot: QtBot) -> None:
    """Кнопка «Разрешить» испускает сигнал accepted."""
    banner = NotificationBanner("Новый пир", "PC-1", actions=True)
    qtbot.addWidget(banner)

    with qtbot.waitSignal(banner.accepted, timeout=2000):
        qtbot.mouseClick(banner.accept_button, Qt.MouseButton.LeftButton)


def test_banner_reject(qtbot: QtBot) -> None:
    """Кнопка «Отклонить» испускает сигнал rejected."""
    banner = NotificationBanner("Новый пир", "PC-1", actions=True)
    qtbot.addWidget(banner)

    with qtbot.waitSignal(banner.rejected, timeout=2000):
        qtbot.mouseClick(banner.reject_button, Qt.MouseButton.LeftButton)


def test_banner_without_actions_hides_buttons(qtbot: QtBot) -> None:
    """Без решения кнопки действий скрыты."""
    banner = NotificationBanner("Готово", "Синхронизация завершена")
    qtbot.addWidget(banner)

    assert not banner.accept_button.isVisible()
    assert not banner.reject_button.isVisible()


def test_banner_copies_error(qtbot: QtBot) -> None:
    """Кнопка копирования кладёт заголовок и текст в буфер обмена."""
    banner = NotificationBanner("Ошибка", "Нет связи")
    qtbot.addWidget(banner)

    banner.copy_button.click()

    assert QApplication.clipboard().text() == "Ошибка\nНет связи"


def test_stack_adds_and_removes(qtbot: QtBot) -> None:
    """Закрытое уведомление исчезает из стопки."""
    stack = NotificationStack()
    qtbot.addWidget(stack)

    first = stack.show_notification("Первое", "Текст")
    stack.show_notification("Второе", "Текст")
    assert stack.count() == 2

    first.close_button.click()
    qtbot.waitUntil(lambda: stack.count() == 1, timeout=2000)

    stack.clear()
    assert stack.count() == 0
