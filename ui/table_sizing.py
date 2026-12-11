"""Стабильный размер столбцов таблиц.

Qt по умолчанию оставляет последний столбец растянутым на всю ширину, из-за
чего таблица выглядит по-разному после каждого обновления. Здесь столбцы
делаются интерактивными: пользователь может менять ширину вручную, а
``fit_table_columns`` подбирает стартовые значения по заголовкам и значениям.
"""

from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget

__all__ = ["configure_table_sizing", "fit_table_columns"]


def configure_table_sizing(
    table: QTableWidget,
    *,
    stretch_column: int | None = None,
    widths: Mapping[int, int] | None = None,
    minimum_section: int = 64,
) -> None:
    """Задаёт начальные ширины и оставляет возможность менять их вручную.

    ``stretch_column`` оставлен для таблиц, где действительно нужен один
    растягиваемый столбец. Для списков папок и пиров он не используется:
    иначе короткий путь занимает всё свободное место.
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

    for column, width in (widths or {}).items():
        if 0 <= column < table.columnCount() and column != stretch_column:
            table.setColumnWidth(column, width)


def fit_table_columns(
    table: QTableWidget,
    *,
    sample_rows: int = 200,
    padding: int = 26,
    minimum: int = 64,
    maximum: int = 460,
) -> None:
    """Подбирает ширину столбцов по заголовкам и значениям.

    Большие таблицы не просматриваются целиком: берётся не более
    ``sample_rows`` строк с равномерным шагом. Ширина ограничена сверху, чтобы
    длинный путь или device ID не вытесняли остальные столбцы. После вызова
    пользователь по-прежнему может тянуть границы заголовков.
    """
    columns = table.columnCount()
    if columns <= 0:
        return
    header = table.horizontalHeader()
    header_font = header.fontMetrics()
    metrics = table.fontMetrics()
    widths = [minimum] * columns
    for column in range(columns):
        item = table.horizontalHeaderItem(column)
        if item is not None and item.text():
            widths[column] = max(
                widths[column],
                header_font.horizontalAdvance(item.text()) + padding,
            )

    rows = table.rowCount()
    if rows:
        step = max(1, rows // max(1, sample_rows))
        checked = 0
        for row in range(0, rows, step):
            if checked >= sample_rows:
                break
            checked += 1
            for column in range(columns):
                cell = table.item(row, column)
                if cell is None or not cell.text():
                    continue
                widths[column] = max(
                    widths[column],
                    metrics.horizontalAdvance(cell.text()) + padding,
                )

    for column, width in enumerate(widths):
        table.setColumnWidth(column, max(minimum, min(maximum, width)))
