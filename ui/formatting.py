"""Форматирование значений для интерфейса.

Модуль не зависит от конкретного окна: им пользуются сводка синхронизации
и подсказки в таблице папок.
"""

from __future__ import annotations

from core.i18n import tr

_UNITS = (
    (1024**4, "ui.units.tb"),
    (1024**3, "ui.units.gb"),
    (1024**2, "ui.units.mb"),
    (1024, "ui.units.kb"),
)


def format_bytes(size: int) -> str:
    """Возвращает размер в удобных единицах с локализованным суффиксом."""
    if size <= 0:
        return tr("ui.units.zero_bytes")
    for threshold, key in _UNITS:
        if size >= threshold:
            value = size / threshold
            digits = 1 if value < 100 else 0
            return f"{value:.{digits}f} {tr(key)}"
    return tr("ui.units.bytes_line", size=size)


def format_rate(size: float) -> str:
    """Возвращает скорость в удобных единицах, например «1,2 МБ/с»."""
    return tr("ui.units.rate", value=format_bytes(int(max(0.0, size))))
