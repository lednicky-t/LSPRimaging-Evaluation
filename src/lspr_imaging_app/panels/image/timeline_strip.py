"""``TimelineStrip`` - a thin row of marks under a slider (2026-10-16, maintainer request). Used for the ROIs row (the ROI
*layout*, all ROIs together) and the two Mask rows (under the Cube slider and under the wavelength slider). Named
`RoiLayoutStrip` until the Mask rows came.

It has the slider's axis: the same x position for every tick (`data_axis_slider.axis_x`, one formula for both), so a mark sits
right under the tick it belongs to. A mark is a tick where something changes:

- ``>`` (persistent): it holds from this tick on, until the next persistent mark. (ROIs: the first cube always has one, the
  start layout.)
- a plain thin line (individual): this tick only.
- a **filled** ``>`` (mixed, the Mask row under the Cube slider): the cube has a persistent mask *and* individual masks of
  some of its wavelengths.

All are a few pixels wide on purpose (hundreds of ticks share the row). The mark that governs the tick shown now is
drawn at full strength, the others softer, and a hairline shows the tick shown now.

Display only: marks, colour, axis and cursor are handed in; a click or drag on a mark leaves as `index_requested` (its tick,
exactly: the panel moves the slider there), on empty row space as `position_requested` (the nearest tick; the panel moves the
slider as its own drag would, obeying the Range and the slideshow's Skip settings: 2026-12-17, maintainer), and the mouse wheel as `step_requested` (+1 = the next mark, -1 = the previous one;
one per wheel notch, wheel up = next, like the sliders), and a right click on a mark as `mark_menu_requested` (the
menu itself: `roi_layout_menu.py` / `mask_rows.py`).

**Zoom** (2026-10-16): the row draws through an `AxisWindow`, its slider's own (`set_window`), so it always shows the same
stretch as the slider above it, and Ctrl + wheel, Shift + wheel, a side wheel, a middle-button drag and a middle
double-click work here exactly as on the slider (the window does the work). Which marks exist, and the text of each tooltip,
is the owner's call (`RoiToolbox.layout_points` for ROIs, `MaskModule` for the Mask rows).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

from PyQt6.QtCore import QEvent, QPointF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import QSizePolicy, QToolTip, QWidget

from lspr_ui import get_active_theme

from ...domain.roi_model import SCOPE_PERSISTENT
from .data_axis_slider import AxisWindow, axis_index, axis_track, axis_x

_HEIGHT = 14
_MARK_TOP = 2.0
_MARK_BOTTOM = 12.0
_CHEVRON_WIDTH = 4.0
_EVENT_TOP = 0.5  # the scan's pointers sit in the upper half of the row, mask marks use the rest
_EVENT_BOTTOM = 6.5
_DISMISSED_ALPHA = 70
_HIT_PX = 5.0  # how close (pixels) the pointer must be to a mark for its tooltip
_SOFT_ALPHA = 150
_WHEEL_NOTCH = 120  # Qt: one notch of a wheel mouse is 120 eighths of a degree
_MAX_WHEEL_STEPS = 5  # a free-spinning wheel can deliver a lot at once


KIND_MIXED = "mixed"  # persistent and individual together (Mask row under the Cube slider)
KIND_EVENT = "event"  # a pointer from the transient scan (not a mask change): a short tick in the upper half of the row
KIND_EVENT_DISMISSED = "event_dismissed"  # the same, but the user dismissed it: drawn faintly


class StripMark(NamedTuple):
    index: int  # tick position on the axis
    kind: str  # "persistent" | "individual" | "mixed"
    tip: str  # the tooltip, e.g. "Cube 79 - persistent: 3 ROIs changed"


def governing_mark(marks: Sequence[StripMark], cursor: int | None) -> int | None:
    """The index (into `marks`, sorted by tick index) of the mark that decides what holds at tick `cursor`: a mark of its own
    exactly there (individual or mixed), else the latest persistent-or-mixed mark at or before it (a persistent change holds
    from its tick on). ``None`` when there is none."""
    if cursor is None:
        return None
    best: int | None = None
    for position, mark in enumerate(marks):
        if mark.index > cursor:
            break
        if mark.index == cursor and mark.kind != SCOPE_PERSISTENT:
            return position
        if mark.kind in (SCOPE_PERSISTENT, KIND_MIXED):
            best = position
    return best


class TimelineStrip(QWidget):
    index_requested = pyqtSignal(int)  # the tick of the mark the user clicked or dragged onto: go exactly there
    position_requested = pyqtSignal(int)  # the tick nearest a click or drag on empty row space: go there as a slider drag would
    step_requested = pyqtSignal(int)  # +1 / -1: the wheel asks for the next / previous mark
    mark_menu_requested = pyqtSignal(object, object)  # a right click on a mark: the StripMark and the global QPoint
    event_menu_requested = pyqtSignal(object, object)  # a right click on an event pointer (upper half of the row): mark and QPoint

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._wheel_remainder = 0  # angle units not yet worth a step (a touchpad sends many small ones)
        self._count = 0
        self._window = AxisWindow(self)
        self._window.changed.connect(self.update)
        self._marks: tuple[StripMark, ...] = ()
        self._event_marks: tuple[StripMark, ...] = ()  # the scan's pointers: drawn above the marks, never part of "what holds here"
        self._cursor: int | None = None
        self.hop_possible: bool | None = None  # the owner's say on whether the wheel has anywhere to go (a mark in another cube counts); None = look at this row
        self._color = "#38bdf8"
        self._event_color = "#f472b6"
        self._static: QPixmap | None = None  # the line and the marks (`_static_picture`)
        self._static_key: tuple | None = None
        self._marks_version = 0
        self.setFixedHeight(_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    # -- what to show ------------------------------------------------------------------------

    def set_window(self, window: AxisWindow) -> None:
        """Draw through `window` (the Cube slider's) from now on."""
        if window is self._window:
            return
        self._window.release(self)
        self._window.changed.disconnect(self.update)
        self._window = window
        window.changed.connect(self.update)
        self.update()

    def _view(self) -> tuple[float, float]:
        return self._window.view_for(self._count)

    def set_axis_count(self, count: int) -> None:
        """How many ticks the cube axis has (the cube slider's `set_ticks` length)."""
        if count != self._count:
            self._count = int(count)
            self._window.set_count(self._count)
            self.update()

    def set_marks(self, marks: Sequence[StripMark]) -> None:
        ordered = tuple(sorted(marks, key=lambda mark: mark.index))
        if ordered != self._marks:
            self._marks = ordered
            self._marks_version += 1
            self.update()

    def set_event_marks(self, marks: Sequence[StripMark]) -> None:
        """The transient scan's pointers (`KIND_EVENT` / `KIND_EVENT_DISMISSED`). A separate list on purpose: a pointer can sit on
        a tick that also has a mask mark, and it is not a change of anything, so `governing_mark` never sees it."""
        ordered = tuple(sorted(marks, key=lambda mark: mark.index))
        if ordered != self._event_marks:
            self._event_marks = ordered
            self._marks_version += 1
            self.update()

    def event_marks(self) -> tuple[StripMark, ...]:
        return self._event_marks

    def set_event_color(self, color: str) -> None:
        if color != self._event_color:
            self._event_color = color
            self.update()

    def set_cursor(self, index: int | None) -> None:
        if index != self._cursor:
            self._cursor = index
            self.update()

    def set_color(self, color: str) -> None:
        if color != self._color:
            self._color = color
            self.update()

    def marks(self) -> tuple[StripMark, ...]:
        return self._marks

    def has_marks_to_hop_to(self) -> bool:
        """Whether the wheel has anywhere to go from this row: what the owner says (`hop_possible`: the wavelength Mask row can go on
        into another cube), else a mark of the row or a scan pointer that is not dismissed (a dismissed one is drawn faintly and is not
        a place to go). A row with nowhere to go leaves the wheel to whoever is underneath."""
        if self.hop_possible is not None:
            return self.hop_possible
        return bool(self._marks) or any(mark.kind == KIND_EVENT for mark in self._event_marks)

    def mark_near(self, x: float) -> StripMark | None:
        """The mark within a few pixels of the x pixel `x`, the nearest one if several."""
        best: StripMark | None = None
        best_distance = _HIT_PX + 1.0
        view = self._view()
        for mark in self._marks:
            mark_x = axis_x(mark.index, self._count, self.width(), view)
            distance = abs(mark_x - x)
            if self._on_screen(mark_x) and distance <= _HIT_PX and distance < best_distance:
                best, best_distance = mark, distance
        return best

    def event_near(self, x: float) -> StripMark | None:
        """The event pointer within a few pixels of the x pixel `x`, the nearest one if several."""
        best: StripMark | None = None
        best_distance = _HIT_PX + 1.0
        view = self._view()
        for mark in self._event_marks:
            mark_x = axis_x(mark.index, self._count, self.width(), view)
            distance = abs(mark_x - x)
            if self._on_screen(mark_x) and distance <= _HIT_PX and distance < best_distance:
                best, best_distance = mark, distance
        return best

    def _on_screen(self, x: float) -> bool:
        """Whether a mark at pixel `x` is drawn at all (a zoomed axis pushes the others off to the sides); a ``>`` just left
        of the track still reaches into it."""
        left, width = axis_track(self.width())
        return left - _CHEVRON_WIDTH <= x <= left + width + 0.5

    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), _HEIGHT)

    # -- painting ------------------------------------------------------------------------------

    def paintEvent(self, _event) -> None:
        """The line and the marks come from a picture made once per change (`_static_picture`); only the cursor is drawn each time.
        During Play the cursor moves at every frame and every strip was redrawn mark by mark (2026-11-11: ~1 ms of the GUI thread
        per frame at 4K over the strips)."""
        if self._count < 1 or not self.isEnabled():
            return
        theme = get_active_theme()
        view = self._view()
        governing = governing_mark(self._marks, self._cursor)
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._static_picture(theme, view, governing))
        if self._cursor is not None and 0 <= self._cursor < self._count:
            left, width = axis_track(self.width())
            x = axis_x(self._cursor, self._count, self.width(), view)
            if left - 0.5 <= x <= left + width + 0.5:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(QColor(theme.text_dim), 1.0))
                painter.drawLine(QPointF(x, 0.0), QPointF(x, float(_HEIGHT)))
        painter.end()

    def _static_picture(self, theme, view: tuple[float, float], governing: int | None) -> QPixmap:
        """Everything but the cursor, redrawn only when something it shows changed: the size, the theme colour, the zoomed window,
        the marks (`_marks_version`, counted by `set_marks` / `set_event_marks`), the colours, and which mark governs the cursor's tick."""
        dpr = self.devicePixelRatioF()
        key = (
            self.width(), self.height(), dpr, self._count, tuple(view), theme.control_border, self._marks_version,
            self._color, self._event_color, governing,
        )
        if self._static is None or key != self._static_key:
            picture = QPixmap(max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr)))
            picture.setDevicePixelRatio(dpr)
            picture.fill(Qt.GlobalColor.transparent)
            painter = QPainter(picture)
            self._paint_static(painter, theme, view, governing)
            painter.end()
            self._static, self._static_key = picture, key
        return self._static

    def _paint_static(self, painter: QPainter, theme, view: tuple[float, float], governing: int | None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        left, width = axis_track(self.width())
        mid = (_MARK_TOP + _MARK_BOTTOM) / 2.0
        painter.setPen(QPen(QColor(theme.control_border), 1.0))
        painter.drawLine(QPointF(left, mid), QPointF(left + width, mid))
        for position, mark in enumerate(self._marks):
            x = axis_x(mark.index, self._count, self.width(), view)
            if not self._on_screen(x):
                continue  # off screen after a zoom
            color = QColor(self._color)
            if position != governing:
                color.setAlpha(_SOFT_ALPHA)
            pen = QPen(color, 1.5)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(pen)
            corners = [QPointF(x, _MARK_TOP), QPointF(x + _CHEVRON_WIDTH, mid), QPointF(x, _MARK_BOTTOM)]
            if mark.kind == KIND_MIXED:  # a filled ">" : persistent and individual together
                painter.setBrush(color)
                painter.drawPolygon(QPolygonF(corners))
                painter.setBrush(Qt.BrushStyle.NoBrush)
            elif mark.kind == SCOPE_PERSISTENT:
                painter.drawPolyline(corners)
            else:
                painter.drawLine(QPointF(x, _MARK_TOP), QPointF(x, _MARK_BOTTOM))

        for mark in self._event_marks:  # the scan's pointers: a short tick in the upper half, over whatever mask mark is there
            x = axis_x(mark.index, self._count, self.width(), view)
            if not self._on_screen(x):
                continue
            color = QColor(self._event_color)
            if mark.kind == KIND_EVENT_DISMISSED:
                color.setAlpha(_DISMISSED_ALPHA)
            pen = QPen(color, 2.0)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(x, _EVENT_TOP), QPointF(x, _EVENT_BOTTOM))

    # -- mouse -----------------------------------------------------------------------------------

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled() and self._count > 0:
            self._window.hold(self)  # the axis stands still under the pointer until the button is up (a drag scrubs)
            self._request(event.position().x())
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton and self.isEnabled() and self._count > 0:
            self._window.start_pan(event.position().x())
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if event.buttons() & Qt.MouseButton.LeftButton and self.isEnabled() and self._count > 0:
            self._request(event.position().x())
            event.accept()
            return
        if event.buttons() & Qt.MouseButton.MiddleButton and self._window.drag_pan(event.position().x(), self.width()):
            event.accept()
            return
        super().mouseMoveEvent(event)

    def _request(self, x: float) -> None:
        """A left press or drag at pixel `x`: on a mark (or a scan pointer), its tick exactly; elsewhere the nearest tick, as a
        position the slider filters like its own drag."""
        mark = self.mark_near(x) or self.event_near(x)
        if mark is not None:
            self.index_requested.emit(mark.index)
        else:
            self.position_requested.emit(axis_index(x, self._count, self.width(), self._view()))

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._window.release(self)  # centres on the value now
        if event.button() == Qt.MouseButton.MiddleButton and self._window.is_panning():
            self._window.end_pan()
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def hideEvent(self, event) -> None:  # type: ignore[override]
        self._window.release(self)  # never leave the axis held by a widget that can no longer see its mouse release
        super().hideEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.MiddleButton and self.isEnabled():
            self._window.reset()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # type: ignore[override]
        mark = self.mark_near(event.pos().x()) if self.isEnabled() else None
        pointer = self.event_near(event.pos().x()) if self.isEnabled() else None
        upper = event.pos().y() < (_MARK_TOP + _MARK_BOTTOM) / 2.0
        if pointer is not None and (mark is None or upper):  # the pointers are the upper half of the row
            self.event_menu_requested.emit(pointer, event.globalPos())
            event.accept()
            return
        if mark is None:
            event.ignore()  # nothing under the pointer: no menu
            return
        self.mark_menu_requested.emit(mark, event.globalPos())
        event.accept()

    def wheelEvent(self, event) -> None:  # type: ignore[override]
        if self.isEnabled() and self._window.handle_wheel(event, self.width()):  # Ctrl: zoom, Shift / side wheel: pan
            event.accept()
            return
        if event.modifiers() != Qt.KeyboardModifier.NoModifier or not self.isEnabled() or not self.has_marks_to_hop_to():
            event.ignore()
            return
        self._wheel_remainder += event.angleDelta().y()
        notches = int(self._wheel_remainder / _WHEEL_NOTCH)  # towards zero: 119 units is not a notch yet
        if notches:
            self._wheel_remainder -= notches * _WHEEL_NOTCH
            for _ in range(min(abs(notches), _MAX_WHEEL_STEPS)):
                self.step_requested.emit(1 if notches > 0 else -1)
        event.accept()

    def event(self, event) -> bool:  # type: ignore[override]
        if event.type() == QEvent.Type.ToolTip:
            mark = self.mark_near(event.pos().x())
            pointer = self.event_near(event.pos().x())
            tips = [m.tip for m in (pointer, mark) if m is not None]  # the scan's pointer first: it is on top
            if not tips:
                QToolTip.hideText()
                event.ignore()
            else:
                QToolTip.showText(event.globalPos(), "\n".join(tips), self)
            return True
        return super().event(event)
