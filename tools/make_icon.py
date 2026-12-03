"""Генерация иконки приложения без внешних зависимостей.

Рисует тёмный квадрат с янтарными стрелками обмена и собирает
многоразмерный ICO из PNG-кадров.
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QPolygonF

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
SIZES = (16, 24, 32, 48, 64, 128, 256)
BACKGROUND = QColor("#14161a")
BORDER = QColor("#2e333b")
ACCENT = QColor("#f0a03c")


def draw_icon(size: int) -> QImage:
    """Рисует иконку заданного размера в исходной системе координат 256."""
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(size / 256.0, size / 256.0)

    painter.setPen(QPen(BORDER, 6))
    painter.setBrush(BACKGROUND)
    painter.drawRoundedRect(QRectF(6, 6, 244, 244), 52, 52)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(ACCENT)
    bar = 20.0
    painter.drawRoundedRect(QRectF(58, 92, 116, bar), bar / 2, bar / 2)
    painter.drawRoundedRect(QRectF(82, 144, 116, bar), bar / 2, bar / 2)

    top_head = QPolygonF([QPointF(168, 78), QPointF(204, 102), QPointF(168, 126)])
    bottom_head = QPolygonF([QPointF(88, 130), QPointF(52, 154), QPointF(88, 178)])
    painter.drawPolygon(top_head)
    painter.drawPolygon(bottom_head)

    painter.end()
    return image


def png_bytes(image: QImage) -> bytes:
    """Кодирует изображение в PNG."""
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    buffer.close()
    return bytes(data)


def build_ico(images: list[tuple[int, bytes]]) -> bytes:
    """Собирает ICO с PNG-кадрами."""
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = len(header) + 16 * len(images)
    entries = bytearray()
    payload = bytearray()
    for size, data in images:
        dimension = 0 if size >= 256 else size
        entries += struct.pack(
            "<BBBBHHII",
            dimension,
            dimension,
            0,
            0,
            1,
            32,
            len(data),
            offset,
        )
        payload += data
        offset += len(data)
    return header + bytes(entries) + bytes(payload)


def main() -> int:
    """Создаёт assets/icon.png и assets/icon.ico."""
    app = QGuiApplication(sys.argv)
    ASSETS.mkdir(parents=True, exist_ok=True)

    preview = draw_icon(256)
    if not preview.save(str(ASSETS / "icon.png"), "PNG"):
        print("Не удалось сохранить assets/icon.png", file=sys.stderr)
        return 1

    frames = [(size, png_bytes(draw_icon(size))) for size in SIZES]
    (ASSETS / "icon.ico").write_bytes(build_ico(frames))
    app.quit()
    print(f"Иконка создана: {ASSETS / 'icon.ico'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
