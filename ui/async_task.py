"""Фоновые задачи интерфейса на ``QThreadPool``.

Долгие операции — обращения к Syncthing, проверки и запись файлов — не должны
блокировать главный поток. Задача возвращает результат через сигнал, а ошибка
приходит уже в виде готового для показа сообщения.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from core.errors import SyncMachineError
from core.i18n import tr

logger = logging.getLogger(__name__)

SuccessCallback = Callable[[Any], None]
ErrorCallback = Callable[[str], None]


class TaskSignals(QObject):
    """Сигналы завершения фоновой задачи."""

    finished = Signal(object)
    failed = Signal(str)


class Task(QRunnable):
    """Одна функция, выполненная в пуле потоков."""

    def __init__(self, func: Callable[[], Any]) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self.signals = TaskSignals()
        self._func = func

    def run(self) -> None:
        """Выполняет функцию и сообщает результат или ошибку."""
        try:
            result = self._func()
        except SyncMachineError as exc:
            self.signals.failed.emit(str(exc))
        except Exception as exc:
            logger.exception("Фоновая задача завершилась ошибкой")
            self.signals.failed.emit(tr("ui.error.unexpected", error=exc))
        else:
            self.signals.finished.emit(result)


# Завершённые задачи удерживает главный поток: последнюю ссылку на задачу
# может отпустить рабочий поток, а удалять объекты Qt оттуда нельзя.
_RETAINED_TASKS: deque[Task] = deque(maxlen=64)


class _TaskBridge(QObject):
    """Приёмник сигналов задачи; живёт не дольше запуска."""

    def __init__(
        self,
        runner: TaskRunner,
        task: Task,
        on_success: SuccessCallback | None,
        on_error: ErrorCallback | None,
    ) -> None:
        # Не привязываем к TaskRunner: отложенное удаление дочернего объекта
        # при уничтожении запуска приводило к падению в processEvents.
        super().__init__()
        self._runner = runner
        self._task = task
        self._on_success = on_success
        self._on_error = on_error

    @Slot(object)
    def _finished(self, result: object) -> None:
        self._runner._forget(self._task, self)
        if self._on_success is not None:
            self._on_success(result)
        self.deleteLater()

    @Slot(str)
    def _failed(self, message: str) -> None:
        self._runner._forget(self._task, self)
        if self._on_error is not None:
            self._on_error(message)
        self.deleteLater()


class TaskRunner(QObject):
    """Запускает задачи и удерживает ссылки до их завершения."""

    def __init__(self, parent: QObject | None = None, pool: QThreadPool | None = None) -> None:
        super().__init__(parent)
        self._pool = pool or QThreadPool.globalInstance()
        self._tasks: set[Task] = set()
        self._bridges: set[_TaskBridge] = set()

    @property
    def busy(self) -> bool:
        """Есть ли ещё незавершённые задачи."""
        return bool(self._tasks)

    def run(
        self,
        func: Callable[[], Any],
        *,
        on_success: SuccessCallback | None = None,
        on_error: ErrorCallback | None = None,
    ) -> Task:
        """Запускает функцию в фоне и вызывает нужный обработчик."""
        task = Task(func)
        bridge = _TaskBridge(self, task, on_success, on_error)
        self._tasks.add(task)
        self._bridges.add(bridge)
        task.signals.finished.connect(bridge._finished)
        task.signals.failed.connect(bridge._failed)
        self._pool.start(task)
        return task

    def _forget(self, task: Task, bridge: _TaskBridge) -> None:
        self._tasks.discard(task)
        self._bridges.discard(bridge)
        _RETAINED_TASKS.append(task)
