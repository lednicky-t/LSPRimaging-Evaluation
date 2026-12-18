"""The icon of the Stripes button (ROIs tab, Array section): three bands with two ROI outlines on the middle one."""

from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

from .general_group import ICON_SIZE


def stripe_array_icon(band_color: str, roi_color: str) -> QIcon:
    size = ICON_SIZE * 2
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    band = size / 5.0
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(band_color))
    for k in (0, 2, 4):  # three bands with two gaps between them
        painter.drawRect(QRectF(size * 0.06, k * band, size * 0.88, band * 0.9))
    pen = QPen(QColor(roi_color), max(1.5, size / 14.0))
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for x in (0.12, 0.54):  # two ROIs on the middle band
        painter.drawRect(QRectF(size * x, 2 * band - band * 0.15, size * 0.34, band * 1.2))
    painter.end()
    return QIcon(pixmap)
