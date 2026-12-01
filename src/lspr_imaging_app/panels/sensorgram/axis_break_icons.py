"""Pictures of the axis breaks (2026-11-27), in the style of `line_icons.py`: drawn in 20 x 20 shown pixels, not vendored icon files (`lspr_ui/ICONS.md`).

- ``breaks_icon`` (the Show group's toggle, and with ``breaks_menu_icon`` the face of the break rows): an axis line with a gap in it and the two slanted strokes of a break at the gap,
  the strokes in the gold accent; both in the dim colour and crossed out when off.
- ``edit_breaks_icon``: the Tabler pencil, the edit mode's toggle (accent colour while on).
- ``axes_menu_icon``: the Plot button: the two axes with tick marks and a faint grid, no data line (its options are about the axes).
- ``guides_menu_icon``: the Guides button: the axes, a stepped trace and a dashed guide line (gold) across it.
- ``guide_line_picture``: the picture of one guide line style (dashed / solid / dotted) in the Guides panel's pick-up menu.
"""

from __future__ import annotations

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

from lspr_ui import load_tabler_icon

from .line_icons import _SLASH, _TOGGLE_LINE_WIDTH
from ..spectra.pick_menu import PictureFor
from .stat_icons import _pen, _picture


def _draw_axis_break(painter: QPainter, axis: QColor, marks: QColor, width: float) -> None:
    painter.setPen(_pen(axis, width))
    painter.drawLine(QPointF(1.5, 13.0), QPointF(7.0, 13.0))
    painter.drawLine(QPointF(13.0, 13.0), QPointF(18.5, 13.0))
    painter.drawLine(QPointF(4.0, 13.0), QPointF(4.0, 5.0))  # a trace on each side: the axis carries something
    painter.drawLine(QPointF(16.0, 13.0), QPointF(16.0, 8.0))
    painter.setPen(_pen(marks, width))
    for x in (7.0, 13.0):
        painter.drawLine(QPointF(x - 2.2, 16.6), QPointF(x + 2.2, 9.4))


def breaks_icon(on: bool, off_color: str, on_color: str) -> QIcon:
    """The Show group's toggle: the axis with its break (marks in the gold accent) when the breaks are shown; dim and crossed out when the axis is drawn continuous."""

    def draw_into(painter: QPainter, ink: QColor, theme) -> None:
        axis, marks = (QColor(theme.text_primary), QColor(theme.accent_gold)) if on else (ink, ink)
        _draw_axis_break(painter, axis, marks, _TOGGLE_LINE_WIDTH * 0.8)
        if not on:
            painter.setPen(_pen(ink, _TOGGLE_LINE_WIDTH))
            painter.drawLine(*_SLASH)

    return QIcon(_picture(draw_into)(off_color))


def breaks_menu_icon(color: str) -> QIcon:
    """The face of the Plot menu's break rows: the axis with its break, the marks in the gold accent."""

    def draw_into(painter: QPainter, ink: QColor, theme) -> None:
        _draw_axis_break(painter, ink, QColor(theme.accent_gold), _TOGGLE_LINE_WIDTH * 0.8)

    return QIcon(_picture(draw_into)(color))


def edit_breaks_icon(on: bool, off_color: str, on_color: str) -> QIcon:
    """The edit mode's toggle: the pencil, in the accent colour while the mode is on."""
    return load_tabler_icon("pencil", color=on_color if on else off_color, size=24)


def axes_menu_icon(color: str) -> QIcon:
    """The Plot group's Plot button (ticks, range, grid, breaks, zero): the two axes with a tick on each and a faint grid behind them. No data line: the options are about the axes."""

    def draw_into(painter: QPainter, ink: QColor, theme) -> None:
        width = _TOGGLE_LINE_WIDTH * 0.8
        grid = QColor(ink)
        grid.setAlpha(110)
        painter.setPen(_pen(grid, width * 0.6))
        for y in (5.0, 9.5, 14.0):
            painter.drawLine(QPointF(3.0, y), QPointF(18.0, y))
        for x in (7.5, 12.0, 16.5):
            painter.drawLine(QPointF(x, 3.0), QPointF(x, 17.0))
        painter.setPen(_pen(ink, width))
        painter.drawLine(QPointF(3.0, 3.0), QPointF(3.0, 17.0))
        painter.drawLine(QPointF(3.0, 17.0), QPointF(18.0, 17.0))
        for y in (5.0, 9.5, 14.0):  # ticks on the y axis
            painter.drawLine(QPointF(1.2, y), QPointF(3.0, y))
        for x in (7.5, 12.0, 16.5):  # ticks on the x axis
            painter.drawLine(QPointF(x, 17.0), QPointF(x, 18.8))

    return QIcon(_picture(draw_into)(color))


def guides_menu_icon(color: str) -> QIcon:
    """The Plot group's Guides button: the two axes, a stepped trace (a sensorgram with a few steps, as a profile line) and a dashed horizontal guide across it in the gold accent."""

    def draw_into(painter: QPainter, ink: QColor, theme) -> None:
        width = _TOGGLE_LINE_WIDTH * 0.8
        painter.setPen(_pen(ink, width))
        painter.drawLine(QPointF(3.0, 3.0), QPointF(3.0, 17.0))
        painter.drawLine(QPointF(3.0, 17.0), QPointF(18.0, 17.0))
        steps = ((4.5, 14.5), (8.0, 14.5), (8.0, 11.8), (11.2, 11.8), (11.2, 6.2), (14.6, 6.2), (14.6, 4.0), (18.0, 4.0))  # the trace climbs in steps through the guide
        for (x0, y0), (x1, y1) in zip(steps, steps[1:]):
            painter.drawLine(QPointF(x0, y0), QPointF(x1, y1))
        painter.setPen(_pen(QColor(theme.accent_gold), width))
        for x0, x1 in ((4.5, 7.5), (9.0, 12.0), (13.5, 16.5)):
            painter.drawLine(QPointF(x0, 9.2), QPointF(x1, 9.2))

    return QIcon(_picture(draw_into)(color))


_LINE_PICTURE = {"solid": Qt.PenStyle.SolidLine, "dash": Qt.PenStyle.DashLine, "dot": Qt.PenStyle.DotLine}
_LINE_PICTURE_W, _LINE_PICTURE_H, _LINE_PICTURE_SCALE = 34, 14, 2


def guide_line_picture(kind: str) -> PictureFor:
    """A short horizontal stroke in the guide line style ``kind`` ("solid", "dash", "dot"), in the colour it is asked for: the face of the style button and each entry of its menu."""

    def draw(color: str) -> QPixmap:
        pixmap = QPixmap(_LINE_PICTURE_W * _LINE_PICTURE_SCALE, _LINE_PICTURE_H * _LINE_PICTURE_SCALE)
        pixmap.setDevicePixelRatio(_LINE_PICTURE_SCALE)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(color), 1.8, _LINE_PICTURE.get(kind, Qt.PenStyle.SolidLine))
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        painter.setPen(pen)
        painter.drawLine(QPointF(2.0, _LINE_PICTURE_H / 2.0), QPointF(_LINE_PICTURE_W - 2.0, _LINE_PICTURE_H / 2.0))
        painter.end()
        return pixmap

    return draw
