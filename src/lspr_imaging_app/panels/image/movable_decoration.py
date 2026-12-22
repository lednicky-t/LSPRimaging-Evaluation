"""Things drawn on top of the Image plot that the user can drag into place: the scale bar and the signal map's legend (2026-12-21).

Main user actions: hold the left button on the object and drag it; right-click > Reset position puts it back. The position is remembered.

**What a position is** (`Anchor`): the corner of the image the object was dropped nearest to, and how far the object's *same* corner is from it, in screen
pixels. So an object that grows (a longer bar, a wider number) grows away from its corner, and a bigger window keeps the same margin. "The image" is **the part
of it that is on screen**: zoomed in, the image's own corner is out of view and an object tied to it would be lost, also from an exported figure. The object is
never placed outside the plot. Without an `Anchor` (never moved, or reset) it stands at its default place, in a corner of the plot.

**Frame export** (2026-12-22, `set_frame_only`): while the Image plot is exported as the image frame only (`image_figure_export.ImageFigure.frame_area`),
"the plot" an object is placed in is the image's own rectangle, so its default corner and its limits are the image's: one standing in the empty space beside
the image would be cut off. The export switches it on and off around the drawing; on screen it is always off.

`Anchor`, `anchor_for` and `place` are plain geometry; `MovableDecoration` is the item. A subclass gives `_default_box()` (its size and default place), paints
inside `self._box`, and calls `refresh_place()` when its size changed. `boundingRect` is the box as last placed, never computed on the spot: Qt must be told
before it changes (`prepareGeometryChange`). Only the box takes the mouse, not the image around it.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import pyqtgraph as pg
from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, pyqtSignal


@dataclass(frozen=True)
class Anchor:
    right: bool  # the corner: right or left ...
    bottom: bool  # ... bottom or top
    dx: float  # screen pixels from the image's corner to the object's, inwards (negative: outside the image)
    dy: float

    def to_payload(self) -> list[object]:
        return [self.right, self.bottom, self.dx, self.dy]

    @staticmethod
    def from_payload(value: object) -> Anchor | None:
        """The saved form back, or None for anything that is not one (a settings file can be edited by hand)."""
        if not isinstance(value, (list, tuple)) or len(value) != 4:
            return None
        right, bottom, dx, dy = value
        if not isinstance(right, bool) or not isinstance(bottom, bool):
            return None
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in (dx, dy)):
            return None
        return Anchor(right, bottom, float(dx), float(dy))


def anchor_for(box: QRectF, image: QRectF) -> Anchor:
    """The corner of ``image`` nearest to ``box``, and the distance of the box's same corner from it."""
    left, right = box.left() - image.left(), image.right() - box.right()
    top, bottom = box.top() - image.top(), image.bottom() - box.bottom()
    return Anchor(right < left, bottom < top, min(left, right), min(top, bottom))


def inside(box: QRectF, plot: QRectF) -> QRectF:
    """``box`` moved (never resized) so that it lies in ``plot``; one too large for it starts at the plot's left / top edge."""
    x = max(plot.left(), min(box.left(), plot.right() - box.width()))
    y = max(plot.top(), min(box.top(), plot.bottom() - box.height()))
    return QRectF(x, y, box.width(), box.height())


def place(anchor: Anchor, width: float, height: float, image: QRectF, plot: QRectF) -> QRectF:
    """The box of an object of this size at ``anchor`` (see the module docstring)."""
    x = image.right() - anchor.dx - width if anchor.right else image.left() + anchor.dx
    y = image.bottom() - anchor.dy - height if anchor.bottom else image.top() + anchor.dy
    return inside(QRectF(x, y, width, height), plot)


class MovableDecoration(pg.GraphicsObject):
    """See the module docstring. A child of the plot's `ViewBox`: its coordinates are screen pixels, the same size at every zoom."""

    moved = pyqtSignal(object)  # the user dropped it (`Anchor`) or reset it (None); not sent by `set_anchor`
    context_requested = pyqtSignal(QPoint)  # right click, at this screen position

    def __init__(self, view_box: pg.ViewBox, cursor: Qt.CursorShape) -> None:
        super().__init__()
        self._vb = view_box
        self._box = QRectF()
        self._anchor: Anchor | None = None
        self._image_rect: Callable[[], QRectF | None] = lambda: None
        self._drag_from: QRectF | None = None  # the box where the drag began
        self._frame_only = False
        self._rest_cursor = cursor
        self.setParentItem(view_box)
        self.setZValue(1000)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton | Qt.MouseButton.RightButton)
        self.setCursor(cursor)

    # -- the place ----------------------------------------------------------------------------------------------------------------

    def set_image_rect(self, source: Callable[[], QRectF | None]) -> None:
        """``source()``: where the image is, in the ViewBox's coordinates (None: no image)."""
        self._image_rect = source

    def anchor(self) -> Anchor | None:
        return self._anchor

    def set_anchor(self, anchor: Anchor | None) -> None:
        self._anchor = anchor
        self.refresh_place()

    def set_frame_only(self, on: bool) -> None:
        """Place it inside the image's rectangle instead of the plot's (module docstring); only for the time of a frame export."""
        self._frame_only = bool(on)
        self.refresh_place()

    def plot_rect(self) -> QRectF:
        """The rectangle the object is placed in, in the ViewBox's coordinates: the plot, or during a frame export the visible image."""
        return self._visible_image() if self._frame_only else QRectF(self._vb.boundingRect())

    def reset_place(self) -> None:
        self.set_anchor(None)
        self.moved.emit(None)

    def refresh_place(self) -> None:
        """Put the box where it belongs now (its size, the zoom, the window or the image changed). Costs next to nothing when it already is there."""
        box = self._wanted_box()
        if box != self._box:
            self.prepareGeometryChange()
            self._box = box
            self.update()

    def _default_box(self) -> QRectF:
        """The object's size and default place; an empty rectangle when there is nothing to draw."""
        raise NotImplementedError

    def _wanted_box(self) -> QRectF:
        box = self._default_box()
        if self._anchor is None or box.isEmpty():
            return box
        return place(self._anchor, box.width(), box.height(), self._visible_image(), self.plot_rect())

    def _visible_image(self) -> QRectF:
        plot = self._vb.boundingRect()
        image = self._image_rect()
        shown = plot if image is None else plot.intersected(image)
        return plot if shown.isEmpty() else shown

    def boundingRect(self) -> QRectF:
        return QRectF(self._box)

    # -- the mouse ----------------------------------------------------------------------------------------------------------------

    def hoverEvent(self, ev: object) -> None:
        if not ev.isExit():  # type: ignore[attr-defined]  # clicks and left drags here are ours, not the image's (ROI select, an armed tool)
            ev.acceptClicks(Qt.MouseButton.LeftButton)  # type: ignore[attr-defined]
            ev.acceptClicks(Qt.MouseButton.RightButton)  # type: ignore[attr-defined]
            ev.acceptDrags(Qt.MouseButton.LeftButton)  # type: ignore[attr-defined]

    def mouseDragEvent(self, ev: object) -> None:
        if ev.button() != Qt.MouseButton.LeftButton:  # type: ignore[attr-defined]
            ev.ignore()  # type: ignore[attr-defined]  # the middle button pans the image, also from here
            return
        ev.accept()  # type: ignore[attr-defined]
        if ev.isStart() or self._drag_from is None:  # type: ignore[attr-defined]
            self._drag_from = QRectF(self._box)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        by: QPointF = self._vb.mapFromScene(ev.scenePos()) - self._vb.mapFromScene(ev.buttonDownScenePos())  # type: ignore[attr-defined]
        box = inside(self._drag_from.translated(by), self._vb.boundingRect())
        self.set_anchor(anchor_for(box, self._visible_image()))
        if ev.isFinish():  # type: ignore[attr-defined]
            self._drag_from = None
            self.setCursor(self._rest_cursor)
            self.moved.emit(self._anchor)


def owns_click(event: object) -> bool:
    """The click was on a movable object, which handled it: the image must not also select or clear ROIs, nor open its own menu."""
    return isinstance(getattr(event, "currentItem", None), MovableDecoration) and bool(getattr(event, "isAccepted", lambda: False)())
