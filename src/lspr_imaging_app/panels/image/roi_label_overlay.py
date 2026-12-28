"""ROI labels on the image: each ROI's number (and name, if it has one) beside
its circle.

A child of the plot's `ViewBox`, like the scale bar (`scale_bar_overlay.py`):
it paints in screen pixels, so the text stays one size while you zoom and only
its position follows the ROI. Painted by one item for all ROIs, not one text
item per ROI, so a few hundred labels cost one paint. Only the centre of each
circle is mapped through the view; nothing here changes any ROI.

**Where a label sits** is one of nine places around its circle (`label_placement.py`, picked with the 3 x 3
grid in the ROIs tab's Display menu): centred on the circle, or just outside it on a side or corner. The
default, "right", is where the labels were always drawn.

**Painting is cached**: each distinct label text (halo + text, antialiased) is rendered once
into a small transparent bitmap and then only blitted, and every anchor is mapped through the view with one
vectorised transform. Making a bitmap costs ~0.12 ms (five `drawText` calls); blitting one, a few microseconds.

**The cache holds a bitmap for every label in use**, however many: a cache smaller than the label set is
emptied part-way through each paint and so remakes every bitmap on every repaint (3,754 labels: ~0.5 s per
repaint offscreen, 0.8 s in the app, against ~30 ms with all of them kept). Bitmaps of texts no longer
labelled are dropped when a new set of labels arrives (`set_labels`); hiding the labels (an empty set) keeps
them, so showing them again is quick. Memory: a few kB per label (more on a high-DPI screen).
"""

from __future__ import annotations

import math
from typing import NamedTuple

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPixmap
from PyQt6.QtWidgets import QStyleOptionGraphicsItem

from .label_placement import DEFAULT_ROI_PLACEMENT, PLACEMENTS, placement_origin

DEFAULT_POINT_SIZE = 9.0  # what the labels were always drawn at
POINT_SIZE_RANGE = (4, 24)  # what the ribbon's size box offers
_GAP_PX = 4.0  # between the circle's edge and the text
_MARGIN_X_PX = 200.0  # a label whose circle is this far (plus its radius) off the view is skipped; a longer name may be cut
_MARGIN_Y_PX = 40.0
_TEXT_COLOR = QColor(255, 255, 255)
_HALO_COLOR = QColor(0, 0, 0, 210)
_HALO_OFFSETS = ((-1, 0), (1, 0), (0, -1), (0, 1))  # a dark outline keeps the text readable on any background
_BITMAP_PAD = 2.0  # logical px around the text in its bitmap (room for the halo)


def label_text(roi_id: int, name: str | None, *, reference: bool = False) -> str:
    """``"12"``, or ``"12 spot A"`` when the ROI has a name; a reference ROI (phase 3) carries an ``R`` in front: ``"R12"``, ``"R12 dark patch"``.
    A sample keeps its plain number, so a session without reference ROIs is labelled as it always was."""
    text = f"{roi_id} {name}" if name else str(roi_id)
    return f"R{text}" if reference else text


class RoiLabel(NamedTuple):
    """One ROI label, in image (data) coordinates: the ROI's display centre, its outline (`roi_shapes.label_outline`) and the text."""

    x: float
    y: float
    half_width: float
    half_height: float
    box: bool
    text: str


class RoiLabelItem(pg.GraphicsObject):
    def __init__(self, view_box: pg.ViewBox) -> None:
        super().__init__()
        self._vb = view_box
        self.setParentItem(view_box)
        self.setZValue(900)
        self._entries: list[RoiLabel] = []
        self._centres = np.empty((0, 2))  # the entries' (x, y) and half sizes as arrays, made once per `set_labels`, not per paint
        self._halves = np.empty((0, 2))
        self._font = QFont()
        self._font.setPointSizeF(DEFAULT_POINT_SIZE)
        self._font.setBold(True)
        self._bitmaps: dict[tuple[str, float], QPixmap] = {}  # (text, device pixel ratio) -> halo + text, transparent
        self._advances: dict[str, float] = {}  # text -> its width in logical px (no halo padding)
        self._placement = DEFAULT_ROI_PLACEMENT
        self._text_color = QColor(_TEXT_COLOR)
        self._muted: frozenset[int] = frozenset()
        self.setVisible(False)

    def set_text_color(self, color: QColor) -> None:
        """The text colour (white by default; the Reorder preview's copy of this item wears the accent colour). Drops the cached bitmaps."""
        if QColor(color) != self._text_color:
            self._text_color = QColor(color)
            self._bitmaps.clear()
            self.update()

    def set_muted(self, indices: frozenset[int]) -> bool:
        """Entries (by position in `set_labels`' list) that are not painted: the Reorder preview draws its own labels over those ROIs. Display only; kept across
        `set_labels`, so a redraw while the preview is open does not bring the muted labels back. True when that changed anything (the
        overlay cache then drops its pictures: `RoiOverlay.set_label_muted`)."""
        if frozenset(indices) == self._muted:
            return False
        self._muted = frozenset(indices)
        self.update()
        return True

    def placement(self) -> str:
        return self._placement

    def set_placement(self, placement: str) -> None:
        """Where the labels sit around their circles: one of `label_placement.PLACEMENTS`."""
        if placement not in PLACEMENTS:
            raise ValueError(f"placement must be one of {PLACEMENTS}, got {placement!r}")
        if placement != self._placement:
            self._placement = placement
            self.update()

    def point_size(self) -> float:
        return self._font.pointSizeF()

    def set_point_size(self, points: float) -> None:
        """The text size in pt (the labels stay this size while you zoom). Drops the cached bitmaps and widths."""
        if points == self._font.pointSizeF():
            return
        self._font.setPointSizeF(points)
        self._bitmaps.clear()
        self._advances.clear()
        self.update()

    def _advance(self, text: str) -> float:
        advance = self._advances.get(text)
        if advance is None:
            advance = self._advances[text] = QFontMetricsF(self._font).horizontalAdvance(text)
        return advance

    def _bitmap(self, text: str, dpr: float) -> QPixmap:
        key = (text, dpr)
        bitmap = self._bitmaps.get(key)
        if bitmap is None:
            metrics = QFontMetricsF(self._font)
            width = metrics.horizontalAdvance(text) + 2.0 * _BITMAP_PAD
            height = metrics.ascent() + metrics.descent() + 2.0 * _BITMAP_PAD
            bitmap = QPixmap(math.ceil(width * dpr), math.ceil(height * dpr))
            bitmap.setDevicePixelRatio(dpr)
            bitmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(bitmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            painter.setFont(self._font)
            baseline = QPointF(_BITMAP_PAD, _BITMAP_PAD + metrics.ascent())
            painter.setPen(_HALO_COLOR)
            for dx, dy in _HALO_OFFSETS:
                painter.drawText(QPointF(baseline.x() + dx, baseline.y() + dy), text)
            painter.setPen(self._text_color)
            painter.drawText(baseline, text)
            painter.end()
            self._bitmaps[key] = bitmap
        return bitmap

    def set_labels(self, entries: list[RoiLabel]) -> None:
        """One `RoiLabel` per ROI; empty hides the item."""
        self._entries = list(entries)
        self._centres = np.asarray([(e.x, e.y) for e in self._entries], dtype=np.float64).reshape(-1, 2)
        self._halves = np.asarray([(e.half_width, e.half_height) for e in self._entries], dtype=np.float64).reshape(-1, 2)
        if self._entries:
            self._forget_unused({e.text for e in self._entries})
        self.setVisible(bool(self._entries))
        self.update()

    def _forget_unused(self, texts: set[str]) -> None:
        """Drop the bitmaps and widths of texts not in ``texts`` (module docstring: the cache follows the labels in use)."""
        if any(text not in texts for text in self._advances):
            self._advances = {text: a for text, a in self._advances.items() if text in texts}
        if any(text not in texts for text, _dpr in self._bitmaps):
            self._bitmaps = {key: b for key, b in self._bitmaps.items() if key[0] in texts}

    def cached_texts(self) -> set[str]:
        """The label texts that have a bitmap (tests)."""
        return {text for text, _dpr in self._bitmaps}

    def labels(self) -> list[RoiLabel]:
        return list(self._entries)

    def boundingRect(self) -> QRectF:
        return QRectF(self._vb.boundingRect())

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem | None = None, *_args: object) -> None:
        if not self._entries:
            return
        # (Not cut to the exposed area like the circles: a label anchored outside a repainted strip can reach into it, so that would need
        # each label's own box, the per-label work this paint keeps small. The labels are a few ms even at 1000 ROIs.)
        view = self._vb.boundingRect()
        # All ROI centres (and their half sizes, in screen px) through the view transform in one go.
        transform = self._vb.childTransform()
        data = self._centres
        screen_x = transform.m11() * data[:, 0] + transform.m21() * data[:, 1] + transform.dx()
        screen_y = transform.m12() * data[:, 0] + transform.m22() * data[:, 1] + transform.dy()
        pixels_per_unit = math.hypot(transform.m11(), transform.m12())
        halves_px = self._halves * pixels_per_unit
        radius_px = halves_px.max(axis=1) if len(halves_px) else np.empty(0)  # for the cull margin only
        # A label may reach in from beyond the edge (its text can be long), so the cull margin is generous.
        inside = (
            (screen_x >= view.left() - _MARGIN_X_PX - radius_px) & (screen_x <= view.right() + _MARGIN_X_PX + radius_px)
            & (screen_y >= view.top() - _MARGIN_Y_PX - radius_px) & (screen_y <= view.bottom() + _MARGIN_Y_PX + radius_px)
        )
        dpr = painter.device().devicePixelRatioF()
        ascent = QFontMetricsF(self._font).ascent()
        placement = self._placement
        for index in np.flatnonzero(inside):
            if self._muted and int(index) in self._muted:
                continue
            entry = self._entries[int(index)]
            text = entry.text
            # The text box is `advance` wide and `ascent` tall (digits and capitals; descenders hang into the gap).
            left, top = placement_origin(
                float(screen_x[index]), float(screen_y[index]), float(halves_px[index, 0]), float(halves_px[index, 1]), entry.box,
                placement, self._advance(text), ascent, _GAP_PX,
            )
            # The baseline sits 1 px above the box's bottom (what keeps digits optically centred beside the circle);
            # the bitmap's own baseline is (pad, pad + ascent) from its top left.
            painter.drawPixmap(QPointF(left - _BITMAP_PAD, top - 1.0 - _BITMAP_PAD), self._bitmap(text, dpr))
