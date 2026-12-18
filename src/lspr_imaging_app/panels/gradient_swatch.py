"""A colour scheme drawn as a small horizontal colour bar, for lists of schemes (the Signal map's Colours list, the
"Color groups…" window). Moved out of `panels/image/signal_map_group.py` on 2026-12-18 so both draw it the same way."""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPen, QPixmap

from ..colour_schemes import Scheme

SWATCH_SIZE = QSize(110, 14)


def scheme_swatch(s: Scheme, size: QSize = SWATCH_SIZE) -> QIcon:
    """``s`` as a colour bar of ``size``, with a thin grey frame."""
    pixmap = QPixmap(size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    gradient = QLinearGradient(QPointF(0.0, 0.0), QPointF(float(size.width()), 0.0))
    for position, (r, g, b) in s.stops:
        gradient.setColorAt(position, QColor(int(r), int(g), int(b)))
    painter.setBrush(gradient)
    painter.setPen(QPen(QColor(128, 128, 128), 1.0))
    painter.drawRect(QRectF(0.5, 0.5, size.width() - 1.0, size.height() - 1.0))
    painter.end()
    return QIcon(pixmap)
