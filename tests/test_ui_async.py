"""Тесты фоновых задач интерфейса (шаг 11)."""

from __future__ import annotations

import threading
import time

from pytestqt.qtbot import QtBot

from core.errors import ConfigError
from ui.async_task import TaskRunner


def test_success_callback(qtbot: QtBot) -> None:
    """Результат приходит в главный поток через колбэк."""
    runner = TaskRunner()
    results: list[object] = []

    runner.run(lambda: 42, on_success=results.append)

    qtbot.waitUntil(lambda: results == [42], timeout=5000)
    assert not runner.busy


def test_domain_error_message_is_preserved(qtbot: QtBot) -> None:
    """Понятное сообщение доменной ошибки не оборачивается повторно."""
    runner = TaskRunner()
    errors: list[str] = []

    def fail() -> None:
        raise ConfigError("Понятная ошибка")

    runner.run(fail, on_error=errors.append)

    qtbot.waitUntil(lambda: errors == ["Понятная ошибка"], timeout=5000)


def test_unexpected_error_is_reported(qtbot: QtBot) -> None:
    """Неожиданное исключение превращается в сообщение для UI."""
    runner = TaskRunner()
    errors: list[str] = []

    def fail() -> None:
        raise RuntimeError("boom")

    runner.run(fail, on_error=errors.append)

    qtbot.waitUntil(lambda: len(errors) == 1, timeout=5000)
    assert "boom" in errors[0]


def test_run_does_not_block_caller(qtbot: QtBot) -> None:
    """Запуск возвращает управление до завершения функции."""
    runner = TaskRunner()
    gate = threading.Event()
    results: list[object] = []

    def slow() -> str:
        gate.wait(5)
        return "done"

    started = time.perf_counter()
    runner.run(slow, on_success=results.append)
    elapsed = time.perf_counter() - started

    assert elapsed < 1.0
    assert runner.busy

    gate.set()
    qtbot.waitUntil(lambda: results == ["done"], timeout=5000)
    assert not runner.busy
