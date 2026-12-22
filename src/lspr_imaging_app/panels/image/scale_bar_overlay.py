"""Scale bar for the image canvas (2026-10-06).

Two parts:

- `nice_length` / `choose_bar`: pure functions (no Qt) that pick a readable bar
  length and label for the current zoom. Lengths are rounded to 1, 2 or 5
  times a power of ten; in micrometers the unit steps through nm / µm / mm so
  the number stays small (e.g. "500 nm", "20 µm", "2 mm").
- `ScaleBarItem`: one painted item (not three separate lines like the stable
  app, which left a seam between the bar and its end ticks). The bar and both
  end ticks are a single "H" path, stroked once with a contrasting halo
  underneath, so the outline runs around the whole shape. The length label
  sits centred above it on a small chip. The item is a child of the plot's
  `ViewBox`, so it is drawn in screen pixels: line width and text stay the
  same size while zooming, only the bar length follows the zoom.

Since 2026-12-21 it can be dragged (`movable_decoration.py`) and given a fixed
length per unit (`set_fixed_length`): the label then stays, e.g. "20 µm", and the
bar grows and shrinks with the zoom. Its menu and what is remembered:
`scale_bar_actions.py`.
"""

from __future__ import annotations

import math

from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
import pyqtgraph as pg

from .movable_decoration import MovableDecoration

# Target bar length as a fraction of the visible image width. Rounding to
# 1/2/5 moves it at most about +/-50 %, so the bar stays between roughly 14 %
# and 35 % of the view.
TARGET_FRACTION = 0.2

_UNITS_UM = (("nm", 1e-3), ("µm", 1.0), ("mm", 1e3))


def nice_length(target: float) -> float:
    """Round *target* (> 0) to 1, 2 or 5 times a power of ten (nearest in a
    log sense, so the result is within about 1.5x of the target)."""
    if not target > 0.0 or not math.isfinite(target):
        return 1.0
    exponent = math.floor(math.log10(target))
    base = target / 10.0**exponent
    if base < 1.5:
        nice = 1.0
    elif base < 3.5:
        nice = 2.0
    elif base < 7.5:
        nice = 5.0
    else:
        nice = 10.0
    return nice * 10.0**exponent


def choose_bar(visible_width_px: float, um_per_px: float | None) -> tuple[float, str]:
    """Return ``(bar_length_in_image_px, label)`` for a view that shows
    *visible_width_px* image pixels across. *um_per_px* None means "show
    pixels" (no calibration, or the user chose px)."""
    visible_width_px = max(float(visible_width_px), 1.0)
    target_px = visible_width_px * TARGET_FRACTION
    if um_per_px is None or not um_per_px > 0.0:
        value = nice_length(target_px)
        return value, f"{value:g} px"
    target_um = target_px * um_per_px
    # Largest unit whose scale does not exceed the target, so the number is >= 1.
    name, factor = _UNITS_UM[0]
    for unit_name, unit_factor in _UNITS_UM:
        if target_um >= unit_factor:
            name, factor = unit_name, unit_factor
    value = nice_length(target_um / factor)
    if name != "mm" and value >= 1000.0:  # rounding pushed it over the next unit
        name, factor = _UNITS_UM[_UNITS_UM.index((name, factor)) + 1]
        value = nice_length(target_um / factor)
    return value * factor / um_per_px, f"{value:g} {name}"


def step_length(value: float, by: int) -> float:
    """The next longer (*by* = 1) or shorter (-1) of the round lengths 1, 2, 5, 10, 20 ... from *value*."""
    value = nice_length(value)
    exponent = math.floor(math.log10(value) + 1e-9)
    index = (1, 2, 5).index(round(value / 10.0**exponent)) + by
    return float(f"{(1, 2, 5)[index % 3]}e{exponent + index // 3}")


def length_label(value: float, unit: str) -> str:
    """*value* in *unit* ("px" or "um") as written above the bar; micrometers in the largest of nm / µm / mm that keeps the number at 1 or more."""
    if unit == "px":
        return f"{value:g} px"
    name, factor = _UNITS_UM[0]
    for unit_name, unit_factor in _UNITS_UM:
        if value >= unit_factor * (1.0 - 1e-9):
            name, factor = unit_name, unit_factor
    return f"{value / factor:g} {name}"


def contrast_color(color: QColor) -> QColor:
    """Black or white, whichever stands out against *color* (for the halo)."""
    luminance = 0.299 * color.redF() + 0.587 * color.greenF() + 0.114 * color.blueF()
    return QColor(0, 0, 0) if luminance > 0.5 else QColor(255, 255, 255)


class ScaleBarItem(MovableDecoration):
    """See the module docstring. Create with the plot's `ViewBox`; call
    `update_view(...)` whenever the view range, size, units or visibility
    change (`DecorationOverlays.draw_scale_bar`)."""

    double_clicked = pyqtSignal()

    _MARGIN = 16.0  # px from the view's bottom-right corner
    _BAR_WIDTH = 3.0
    _HALO_EXTRA = 3.0  # halo is this much wider than the bar
    _TICK_HALF = 6.0
    _LABEL_GAP = 4.0
    _EDGE = _BAR_WIDTH / 2.0 + _HALO_EXTRA  # what the halo adds around the "H"
    _SHORTEST = 12.0  # px on screen: a shorter bar is a dot

    def __init__(self, view_box: pg.ViewBox) -> None:
        super().__init__(view_box, Qt.CursorShape.OpenHandCursor)
        self.setToolTip("Scale bar. Drag: move it. Double-click: pixels or micrometers. Right-click: length, colour, reset position.")
        self._color = QColor(255, 255, 255)
        self._bar_px = 0.0  # length on screen
        self._label = ""
        self._length_image_px = 0.0  # the same in image pixels
        self._fixed: dict[str, float | None] = {"px": None, "um": None}  # the user's length per unit; None = follows the zoom
        self._um_per_px: float | None = None
        self._layout_key: tuple | None = None  # (bar length, label, box) last laid out: `update_view` skips a repeat
        self._font = QFont()
        self._font.setPointSizeF(9.5)
        self._font.setBold(True)
        self.setVisible(False)

    def color(self) -> QColor:
        return QColor(self._color)

    def set_color(self, color: QColor) -> None:
        self._color = QColor(color)
        self.update()

    # -- the length --------------------------------------------------------

    def unit(self) -> str:
        """The unit shown now: "px" or "um"."""
        return "px" if self._um_per_px is None else "um"

    def label(self) -> str:
        return self._label

    def fixed_length(self, unit: str) -> float | None:
        return self._fixed[unit]

    def set_fixed_length(self, unit: str, value: float | None) -> None:
        """The bar's length in *unit*, whatever the zoom; None = automatic, and so is anything but a positive number (a settings file edited by hand)."""
        self._fixed[unit] = float(value) if value is not None and math.isfinite(value) and value > 0.0 else None
        if self.isVisible():
            self.update_view(True, self._um_per_px)

    def can_step(self, by: int) -> bool:
        """Whether the next length still makes a usable bar: not wider than the plot, not a dot, no fraction of a pixel or nanometer."""
        if not self._label or self._bar_px <= 0.0:
            return False
        now = self._length()
        value = step_length(now, by)
        on_screen = self._bar_px * value / now
        if by > 0:
            return on_screen <= self._vb.width() - 2.0 * self._MARGIN
        return on_screen >= self._SHORTEST and value >= (1.0 if self.unit() == "px" else 1e-3)

    def step_length(self, by: int) -> None:
        if self.can_step(by):
            self.set_fixed_length(self.unit(), step_length(self._length(), by))

    def _length(self) -> float:
        """The length drawn now, in the unit shown."""
        fixed = self._fixed[self.unit()]
        return fixed if fixed is not None else self._length_image_px * (self._um_per_px or 1.0)

    # -- the layout --------------------------------------------------------

    def update_view(self, visible: bool, um_per_px: float | None) -> None:
        """Re-layout for the current view. *um_per_px* None = pixels."""
        self._um_per_px = um_per_px if um_per_px is not None and um_per_px > 0.0 else None
        x_range, _y_range = self._vb.viewRange()
        visible_width = abs(float(x_range[1]) - float(x_range[0]))
        screen_width = float(self._vb.width())
        if not visible or visible_width <= 0.0 or screen_width <= 0.0:
            self.setVisible(False)
            return
        fixed = self._fixed[self.unit()]
        if fixed is None:
            self._length_image_px, self._label = choose_bar(visible_width, self._um_per_px)
        else:
            self._length_image_px, self._label = fixed / (self._um_per_px or 1.0), length_label(fixed, self.unit())
        self._bar_px = self._length_image_px * screen_width / visible_width
        box = self._wanted_box()
        layout_key = (self._bar_px, self._label, box)
        if self.isVisible() and layout_key == self._layout_key:
            # Nothing to lay out again. Called at every Play frame: the needless update() used to make Qt repaint the whole Image
            # view a second time per frame, ~10 ms with the OpenGL view (2026-11-11).
            return
        self._layout_key = layout_key
        self.prepareGeometryChange()
        self._box = box
        self.setVisible(True)
        self.update()

    def _default_box(self) -> QRectF:
        """The bar's right end `_MARGIN` from the plot's bottom-right corner (`plot_rect`). The box holds the "H" with its halo, and the label chip."""
        if not self._label or self._bar_px <= 0.0:
            return QRectF()
        rect = self.plot_rect()
        chip_w, chip_h = self._chip_size()
        width = max(self._bar_px + 2.0 * self._EDGE, chip_w)
        height = chip_h + self._LABEL_GAP + 2.0 * self._TICK_HALF + self._EDGE
        box_right = rect.right() - self._MARGIN + (width - self._bar_px) / 2.0
        box_bottom = rect.bottom() - self._MARGIN + self._TICK_HALF + self._EDGE
        return QRectF(box_right - width, box_bottom - height, width, height)

    def _chip_size(self) -> tuple[float, float]:
        metrics = QFontMetricsF(self._font)
        return metrics.horizontalAdvance(self._label) + 10.0, metrics.height() + 2.0

    # -- painting and the mouse -------------------------------------------

    def _layout(self) -> tuple[QPainterPath, QRectF]:
        """The "H" path and the label chip inside the box, in the view box's pixel coordinates."""
        centre = self._box.center().x()
        left, right = centre - self._bar_px / 2.0, centre + self._bar_px / 2.0
        bottom = self._box.bottom() - self._EDGE - self._TICK_HALF
        h = QPainterPath()
        h.moveTo(left, bottom)
        h.lineTo(right, bottom)
        for x in (left, right):
            h.moveTo(x, bottom - self._TICK_HALF)
            h.lineTo(x, bottom + self._TICK_HALF)
        chip_w, chip_h = self._chip_size()
        return h, QRectF(centre - chip_w / 2.0, self._box.top(), chip_w, chip_h)

    def mouseClickEvent(self, ev: object) -> None:
        ev.accept()  # type: ignore[attr-defined]
        if ev.button() == Qt.MouseButton.RightButton:  # type: ignore[attr-defined]
            self.context_requested.emit(ev.screenPos().toPoint())  # type: ignore[attr-defined]
        elif ev.double():  # type: ignore[attr-defined]
            self.double_clicked.emit()

    def paint(self, painter: QPainter, *_args: object) -> None:
        if not self._label or self._bar_px <= 0.0:
            return
        path, chip = self._layout()
        halo = contrast_color(self._color)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # One path, two strokes: the wider halo first, then the colour on top.
        # Flat caps + miter joins keep the bar and ticks one clean shape.
        for width, color in ((self._BAR_WIDTH + 2 * self._HALO_EXTRA, halo), (self._BAR_WIDTH, self._color)):
            pen = QPen(color, width)
            pen.setCapStyle(Qt.PenCapStyle.SquareCap)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(pen)
            painter.drawPath(path)
        chip_fill = QColor(halo)
        chip_fill.setAlpha(150)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(chip_fill)
        painter.drawRoundedRect(chip, 4.0, 4.0)
        painter.setPen(QPen(self._color))
        painter.setFont(self._font)
        painter.drawText(chip, Qt.AlignmentFlag.AlignCenter, self._label)
