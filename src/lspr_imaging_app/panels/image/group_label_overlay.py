"""Group labels on the image: each group's name, drawn beside its first or last ROI.

Like the ROI labels (`roi_label_overlay.py`) one item paints every label in screen pixels, a child of the plot's
`ViewBox`. Differences: a label sits at one of nine places around its anchor ROI (on it, or outside it on a side
or corner: `label_placement.py`), the text may be turned in 45-degree steps (`GroupLabelSettings.angle`),
and it is kept from running into the next group's labels by a **box**: the longest a label may be, set as a
percent of the distance to the nearest other group's label **along the direction the text runs** (default 90 %, so two
neighbouring labels just do not meet), counting only labels close enough sideways to touch it (`along_text_spacings`).
Where no other group's label is in the way (e.g. row labels of an
array, written along the rows), the distance between neighbouring ROIs of the label's own group is used, as it always
was. Until 2026-12-18 that in-group distance was the only rule: for columns of tall stripe rectangles it is the pitch
down the column, while the next column's label is a few pixels to the side, so labels ran over several columns. A name that does not fit on one line is first shrunk, down to the smallest
size the user finds readable (`min_point_size`), and only then broken into several lines (at spaces, or inside a long word), each no longer than the box;
only past `_MAX_LINES` lines is the end cut with "…".
The box follows the image, so the guarantee holds at any zoom.

Pure helpers (no Qt widgets, easy to test): `group_label_entries`, `label_rect`. Display only: nothing here
changes any ROI or group.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QPointF, QRectF
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QPainter
from PyQt6.QtWidgets import QGraphicsItem, QStyleOptionGraphicsItem

from ...domain.roi_model import AreaRoi, AreaRoiGroup
from ...domain.roi_shapes import label_outline, nominal_diameter
from .label_placement import DEFAULT_GROUP_PLACEMENT, placement_origin

POSITIONS = ("first", "last")
ANGLE_STEP_DEG = 45  # the rotate button turns the text this much each press
# What the text direction was called before it became an angle (older saved settings still carry these names).
LEGACY_DIRECTION_ANGLES = {"horizontal": 0, "vertical": 90, "diagonal": 45}
MIN_BOX_PERCENT = 10
MAX_BOX_PERCENT = 300
DEFAULT_BOX_PERCENT = 90

_GAP_PX = 3.0  # between the anchor circle's edge and the label
_POINT_SIZE = 9.0  # the normal size; shrunk towards `GroupLabelSettings.min_point_size` for long names
MIN_POINT_SIZE_RANGE = (4, 14)
DEFAULT_MIN_POINT_SIZE = 6
_MAX_LINES = 4
_MIN_BOX_PX = 12.0  # a box smaller than this on screen is not worth a label
_HALO_COLOR = QColor(0, 0, 0, 210)
_HALO_OFFSETS = ((-1, 0), (1, 0), (0, -1), (0, 1))
_FIT_CACHE_LIMIT = 4000  # remembered fits (text x zoom level); cleared when full


@dataclass
class GroupLabelSettings:
    visible: bool = False
    angle: int = 0  # degrees counter-clockwise, a multiple of ANGLE_STEP_DEG: 0 horizontal, 45 rising, 90 reads bottom to top
    position: str = "first"  # the group's "first" or "last" ROI (by ROI number) carries the label
    side: str = DEFAULT_GROUP_PLACEMENT  # where around that ROI: one of `label_placement.PLACEMENTS` ("top", "center", "bottom-left", ...)
    box_percent: float = float(DEFAULT_BOX_PERCENT)
    min_point_size: float = float(DEFAULT_MIN_POINT_SIZE)  # the smallest text the shrinking may reach (points)


@dataclass(frozen=True)
class GroupLabelEntry:
    """One label, in image (data) coordinates."""

    text: str
    x: float  # centre of the anchor ROI
    y: float
    half_width: float  # the anchor ROI's outline (`roi_shapes.label_outline`): the label goes around it
    half_height: float
    box: bool
    spacing: float  # distance between neighbouring ROIs of the group: the box when no other group's label lies along the text
    color: str  # ``#rrggbb``


def group_label_entries(
    groups: Sequence[AreaRoiGroup],
    rois: Sequence[AreaRoi],
    centers: Sequence[Sequence[float]],
    *,
    position: str,
    default_color: str,
) -> list[GroupLabelEntry]:
    """The labels to draw: one per group that has a ROI among ``rois`` (``centers[i]`` is the display centre of
    ``rois[i]``). The anchor is the group's first or last ROI by number. The colour is the middle member's own
    colour (a group's members run through a gradient, so the middle one represents it), else the group's base
    colour. The spacing is the median distance between consecutive members (by number); a group of one ROI uses
    twice its diameter. (The distance to the other groups' labels is worked out when drawing: it depends on the text's angle.)"""
    index_of = {roi.area_roi_id: i for i, roi in enumerate(rois)}
    entries: list[GroupLabelEntry] = []
    for group in groups:
        members = sorted(roi_id for roi_id in group.area_roi_ids if roi_id in index_of)
        if not members:
            continue
        points = [(float(centers[index_of[m]][0]), float(centers[index_of[m]][1])) for m in members]
        anchor = members[0] if position != "last" else members[-1]
        anchor_roi = rois[index_of[anchor]]
        steps = sorted(math.dist(a, b) for a, b in zip(points, points[1:], strict=False))
        if steps:
            middle = len(steps) // 2
            spacing = steps[middle] if len(steps) % 2 else 0.5 * (steps[middle - 1] + steps[middle])
        else:
            spacing = 2.0 * nominal_diameter(anchor_roi.shape, anchor_roi.center_x, anchor_roi.center_y)
        middle_roi = rois[index_of[members[len(members) // 2]]]
        color = middle_roi.sample_color_hex or group.sample_color_hex or default_color
        half_width, half_height, box = label_outline(anchor_roi.shape, anchor_roi.center_x, anchor_roi.center_y)
        entries.append(
            GroupLabelEntry(
                text=group.name,
                x=float(centers[index_of[anchor]][0]),
                y=float(centers[index_of[anchor]][1]),
                half_width=half_width,
                half_height=half_height,
                box=box,
                spacing=max(spacing, 1e-6),
                color=color,
            )
        )
    return entries


def rotated_extent(width: float, height: float, angle: float) -> tuple[float, float]:
    """The width and height of the box that just holds a ``width`` x ``height`` block turned by ``angle`` degrees
    (what the label's place is worked out from: 90 swaps the two, 45 gives a square of side (w + h) / sqrt(2))."""
    radians = math.radians(angle)
    cosine, sine = abs(math.cos(radians)), abs(math.sin(radians))
    return width * cosine + height * sine, width * sine + height * cosine


def label_rect(
    anchor: QPointF, half_width: float, half_height: float, box: bool, side: str, width: float, height: float, gap: float = _GAP_PX
) -> QRectF:
    """Where a ``width`` x ``height`` label goes (screen pixels, y down) at ``side`` (a placement, see `label_placement.py`) of the
    anchor ROI's outline (``half_width`` x ``half_height``, a circle or a ``box``): just outside it, or centred on it."""
    left, top = placement_origin(anchor.x(), anchor.y(), half_width, half_height, box, side, width, height, gap)
    return QRectF(left, top, width, height)


def along_text_spacings(anchors_px: np.ndarray, angle_deg: float, clearance_px: float) -> np.ndarray:
    """For each label anchor (``[n, 2]`` screen pixels, y down), the distance along the text direction (``angle_deg``
    counter-clockwise on screen) to the nearest other anchor whose label it could run into; ``inf`` where none could.

    Labels at the same angle and placement are parallel strips, shifted from each other just as their anchors are.
    Two strips can meet only if they are closer **sideways** (across the text) than ``clearance_px`` (the text
    height plus halo); then the label may be no longer than the distance between them **along** the text. A
    neighbour farther away sideways never meets it, however long the labels are.

    Until 2026-12-18 the test was "within 45 degrees of the text direction". At 45-degree text a row of column
    labels lies exactly on that edge, so sub-pixel wobble in the anchors decided label by label whether a neighbour
    counted, and the labels came out a random mix of tiny and long ones."""
    points = np.asarray(anchors_px, dtype=np.float64).reshape(-1, 2)
    n = len(points)
    if n < 2:
        return np.full(n, np.inf)
    radians = math.radians(angle_deg)
    ux, uy = math.cos(radians), -math.sin(radians)  # screen y points down
    dx = points[None, :, 0] - points[:, None, 0]
    dy = points[None, :, 1] - points[:, None, 1]
    along = np.abs(dx * ux + dy * uy)
    across = np.abs(dx * uy - dy * ux)
    candidate = (across < float(clearance_px)) & (along > 0.0)
    return np.where(candidate, along, np.inf).min(axis=1)


def label_clearance_px() -> float:
    """How far apart sideways two labels must be never to touch: the height of one line at the normal (largest)
    size plus the 1 px halo on each side. Fixed, so a label's box does not depend on how its own text was fitted
    (a wrapped label of several lines is taller and may still touch a close neighbour sideways)."""
    font = QFont()
    font.setBold(True)
    font.setPointSizeF(_POINT_SIZE)
    return QFontMetricsF(font).height() + 2.0


def wrap_text(text: str, width_of: Callable[[str], float], box_px: float, max_lines: int = _MAX_LINES) -> list[str]:
    """``text`` broken into lines no wider than ``box_px`` (``width_of`` measures a string): at spaces where
    possible, inside a word that is wider than the box on its own. Past ``max_lines`` the last line ends in "…"."""
    lines: list[str] = []
    line = ""
    for word in text.split():
        candidate = f"{line} {word}" if line else word
        if width_of(candidate) <= box_px:
            line = candidate
            continue
        if line:
            lines.append(line)
        line = ""
        while width_of(word) > box_px and len(word) > 1:  # a word wider than the box: break it
            cut = len(word) - 1
            while cut > 1 and width_of(word[:cut]) > box_px:
                cut -= 1
            lines.append(word[:cut])
            word = word[cut:]
        line = word
    if line:
        lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip() + "…"
    return lines or [text]


class GroupLabelItem(pg.GraphicsObject):
    def __init__(self, view_box: pg.ViewBox) -> None:
        super().__init__()
        self._vb = view_box
        self.setParentItem(view_box)
        self.setZValue(901)
        self._entries: list[GroupLabelEntry] = []
        self._settings = GroupLabelSettings()
        # (text, box width px, smallest size) -> the fitted font, lines, their widths, line height and ascent (2026-12-16, audit finding 5:
        # the fit ran at every paint, ~8 ms per repaint at 40 groups). Exact keys, so the result is the one `_fit` gives; the box
        # width changes only with the zoom, so a pan or a repaint reuses every entry.
        self._fits: dict[tuple[str, float, float], tuple[QFont, list[str], list[float], float, float]] = {}
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption, True)  # `paint` gets the exposed rectangle (culling)
        # (zoom / turn of the view, text angle) -> `along_text_spacings` in screen px: a pan keeps them, so they are worked out once
        # per zoom and angle (n^2 in the number of groups), not at every repaint. Cleared with new entries.
        self._spacings: tuple[tuple[float, ...], np.ndarray] | None = None
        self.setVisible(False)

    def set_entries(self, entries: Collection[GroupLabelEntry]) -> None:
        self._entries = list(entries)
        self._spacings = None
        self._refresh_visibility()
        self.update()

    def entries(self) -> list[GroupLabelEntry]:
        return list(self._entries)

    def set_settings(self, settings: GroupLabelSettings) -> None:
        self._settings = settings
        self._refresh_visibility()
        self.update()

    def _refresh_visibility(self) -> None:
        self.setVisible(bool(self._entries) and self._settings.visible)

    def boundingRect(self) -> QRectF:
        return QRectF(self._vb.boundingRect())

    @staticmethod
    def _fit(text: str, box_px: float, min_point_size: float) -> tuple[QFont, list[str]]:
        """The font and lines for ``text`` in a box ``box_px`` long: the normal size if it fits on one line, else
        shrunk (in half-point steps) until it does or ``min_point_size`` is reached, where it is broken into lines."""
        font = QFont()
        font.setBold(True)
        low = min(float(min_point_size), _POINT_SIZE)
        size = _POINT_SIZE
        while True:
            font.setPointSizeF(size)
            metrics = QFontMetricsF(font)
            if metrics.horizontalAdvance(text) <= box_px or size <= low:
                break
            size = max(low, size - 0.5)
        return font, wrap_text(text, QFontMetricsF(font).horizontalAdvance, box_px)

    def _fitted(self, text: str, box_px: float, min_point_size: float) -> tuple[QFont, list[str], list[float], float, float]:
        key = (text, float(box_px), float(min_point_size))
        fitted = self._fits.get(key)
        if fitted is None:
            if len(self._fits) >= _FIT_CACHE_LIMIT:
                self._fits.clear()
            font, lines = self._fit(text, box_px, min_point_size)
            metrics = QFontMetricsF(font)
            fitted = (font, lines, [metrics.horizontalAdvance(line) for line in lines], metrics.height(), metrics.ascent())
            self._fits[key] = fitted
        return fitted

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem | None = None, *_args: object) -> None:
        if not self._entries or not self._settings.visible:
            return
        settings = self._settings
        visible = self._vb.boundingRect().adjusted(-60.0, -60.0, 60.0, 60.0)
        exposed = getattr(option, "exposedRect", None)  # a repainted strip: labels whose own box misses it are skipped below
        if exposed is not None and (exposed.isNull() or exposed.contains(self._vb.boundingRect())):
            exposed = None
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        transform = self._vb.childTransform()  # view -> this item's (screen) coordinates, what `mapFromView` uses
        pixels_per_unit = math.hypot(transform.m11(), transform.m12())
        neighbours = self._along_spacings(transform, float(settings.angle))
        for entry, neighbour_px in zip(self._entries, neighbours, strict=True):
            anchor = transform.map(QPointF(entry.x, entry.y))
            if not visible.contains(anchor):
                continue
            room_px = neighbour_px if math.isfinite(neighbour_px) else entry.spacing * pixels_per_unit
            box_px = room_px * settings.box_percent / 100.0
            if box_px < _MIN_BOX_PX or not entry.text:
                continue
            font, lines, widths, line_height, ascent = self._fitted(entry.text, box_px, settings.min_point_size)
            width = max(widths)
            height = line_height * len(lines)
            across_w, across_h = rotated_extent(width, height, settings.angle)  # the bounding box of the turned block
            rect = label_rect(
                anchor, entry.half_width * pixels_per_unit, entry.half_height * pixels_per_unit, entry.box, settings.side, across_w, across_h
            )
            if exposed is not None and not rect.adjusted(-2.0, -2.0, 2.0, 2.0).intersects(exposed):  # (2 px: the halo)
                continue
            painter.save()
            painter.setFont(font)
            painter.translate(rect.center())
            if settings.angle:
                painter.rotate(-float(settings.angle))  # counter-clockwise: 90 reads from the bottom up
            for n, (line, line_width) in enumerate(zip(lines, widths, strict=True)):  # each line centred in the block
                origin = QPointF(-line_width / 2.0, -height / 2.0 + n * line_height + ascent)
                painter.setPen(_HALO_COLOR)
                for dx, dy in _HALO_OFFSETS:
                    painter.drawText(QPointF(origin.x() + dx, origin.y() + dy), line)
                painter.setPen(QColor(entry.color))
                painter.drawText(origin, line)
            painter.restore()

    def _along_spacings(self, transform, angle: float) -> np.ndarray:
        """`along_text_spacings` of the entries' anchors in screen px, for the view's present zoom / turn and ``angle``."""
        key = (transform.m11(), transform.m12(), transform.m21(), transform.m22(), angle)
        if self._spacings is None or self._spacings[0] != key:
            data = np.asarray([(entry.x, entry.y) for entry in self._entries], dtype=np.float64).reshape(-1, 2)
            screen = np.column_stack((
                transform.m11() * data[:, 0] + transform.m21() * data[:, 1],
                transform.m12() * data[:, 0] + transform.m22() * data[:, 1],
            ))  # (the translation drops out of the distances)
            self._spacings = (key, along_text_spacings(screen, angle, label_clearance_px()))
        return self._spacings[1]
