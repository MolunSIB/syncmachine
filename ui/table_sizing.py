"""Стабильный размер столбцов таблиц.

Qt по умолчанию оставляет последний столбец растянутым на всю ширину, из-за
чего таблица выглядит по-разному после каждого обновления. Здесь один
столбец явно назначается растягиваемым, остальные получают предсказуемую
ширину и дальше не меняются при перерисовке данных.
"""

from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget

__all__ = ["configure_table_sizing"]


def configure_table_sizing(
    table: QTableWidget,
    *,
    stretch_column: int,
    widths: Mapping[int, int],
    minimum_section: int = 64,
) -> None:
    """Задаёт растягиваемый столбец и стабильные ширины остальных.

    Повторный вызов безопасен: пользовательские изменения ширины не
    сбрасываются, потому что ``resizeColumnsToContents`` здесь не вызывается.
    """
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    header.setMinimumSectionSize(minimum_section)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.setWordWrap(False)
    table.setTextElideMode(Qt.TextElideMode.ElideMiddle)

    for column in range(table.columnCount()):
        if column == stretch_column:
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        else:
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)

    for column, width in widths.items():
        if 0 <= column < table.columnCount() and column != stretch_column:
            table.setColumnWidth(column, width)
