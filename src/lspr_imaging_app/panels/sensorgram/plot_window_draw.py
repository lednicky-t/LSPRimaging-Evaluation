"""Drawing pieces the LbL and S_bulk plot windows share: the legend, the shaded uncertainty band and the look settings they follow. Display only.

The windows draw from the shared look (`SharedPlotLook`: a `SensorgramViewSettings` and an `UncertaintyLook`); what is common to both is here so they cannot drift apart:

- ``make_legend`` / ``style_legend`` / ``add_legend_entry``: the legend is the Sensorgram's own class (`plot._Legend`, sized to exactly what its rows need), its text size and row gap are the
  View tab's, "Hide" hides it, and an entry is a sample line that is **not in the plot** (so a hidden line still has its colour in the legend, as in the Sensorgram).
- ``add_band``: a translucent band between two curves along the points, optionally on the smooth (PCHIP) curve.
- ``WindowItems``: the LbL and S_bulk windows' plot items, kept between redraws (`PlotItemPool`) instead of cleared and made again, line by line.
- ``segment_mode``: how a curve is stroked, so that a line wider than 1 px stays affordable to draw (also the ROI table's column plot).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QEvent, QObject, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QPen
from PyQt6.QtWidgets import QGraphicsItem, QPushButton, QWidget

from ..axis_cursor import AxisCursor
from ..image.mark_colors import cube_color
from ..plot_item_pool import PlotItemPool
from .curve_smoothing import smooth_run
from .draw_order import back_to_front
from .legend_order import SORT_VALUE, VALUE_MEAN, order_rows
from .line_order_dialog import LineRow
from .plot import _Legend, fit_legend, legend_names_lines
from .view_settings import LEGEND_HIDE, SensorgramViewSettings, UncertaintyLook, legend_text

BAND_ALPHA = 45
_INVISIBLE_PEN = pg.mkPen(QColor(0, 0, 0, 0))  # a curve that only gives the view its extent
LEGEND_OFFSET = (8, 8)
_CURSOR_Z = 1000.0
_STACK_STEP = 0.01  # the z between two lines of a window plot: the lines' items are at 0, 0.01, 0.02 ... (the step cursor is far above, `StepCursor.readd`)
_ITEM_STEP = _STACK_STEP / 1000.0  # the z between two items of one line, in the order the line drew them (a line draws a handful)
_MAX_SHARED_STYLES = 4096  # `WindowItems._shared`: pens and brushes kept (two per line colour and look)


def segment_mode(pen: QPen) -> str:
    """pyqtgraph's `segmentedLineMode` for a curve drawn with `pen`. A solid line wider than 1 px is drawn as separate segments ("on"): Qt strokes a wide antialiased polyline
    slowly (136 LbL lines of 40 points at 1.5 px: 574 ms per wheel notch as one polyline, 349 ms as segments). pyqtgraph does not choose this itself for antialiased lines, because the
    overlapping segment ends are blended twice; at these widths that is a slightly darker pixel at each point. A dashed pen stays one polyline ("auto"), so its pattern runs on along the
    curve; a 1 px pen is fast either way. docs/plot_window_line_width_cost_2026-12-28.md"""
    return "on" if pen.widthF() > 1.0 and pen.style() == Qt.PenStyle.SolidLine else "auto"


def make_legend(item: pg.PlotItem) -> _Legend:
    """The plot item's legend (an `_Legend`, registered as the item's own so a named curve would join it too)."""
    legend = _Legend(offset=LEGEND_OFFSET)
    legend.setParentItem(item.vb)
    item.legend = legend
    return legend


def style_legend(legend: _Legend, view: SensorgramViewSettings) -> None:
    """The View tab's legend options: the text size (entries added afterwards take it), the row gap, the corner of the plot area it sits in and whether it is drawn. Call after `clear()`,
    before adding entries. The corner is applied only when it changed, so a legend the user dragged stays where it was dropped through every redraw."""
    legend.place_in_corner(view.legend_corner, *LEGEND_OFFSET)
    legend.setLabelTextSize(f"{view.legend_text_pt}pt")
    legend.layout.setVerticalSpacing(float(view.legend_spacing_px))
    legend.setVisible(view.legend_mode != LEGEND_HIDE)


def legend_name(label: str, short_label: str, view: SensorgramViewSettings) -> str:
    """A line's name in the legend: with or without its number of ROIs ("Group A (n=12)" / "Group A")."""
    return legend_text(label, short_label, view.legend_counts)


def add_legend_entry(legend: _Legend, color: str, width: float, text: str) -> None:
    """One entry: a short line in `color` and `text`. The sample is a curve of its own, not an item of the plot."""
    legend.addItem(pg.PlotCurveItem(pen=pg.mkPen(color, width=width)), text)


@dataclass(frozen=True)
class LegendEntry:
    """One line's legend row before it is placed: `index` is the line's place in the plot's own order (the Group order), `name` is what Name sorts by, `text` is what is written,
    `mean` / `at_cursor` are the two numbers Value can sort by (NaN: the line has none). `key` is the line's name in the Manual draw order's list, `rough` its roughness for Auto."""

    index: int
    name: str
    text: str
    color: str
    width: float
    mean: float = math.nan
    at_cursor: float = math.nan
    key: str = ""
    rough: float = 0.0
    # The line's number at a cursor position (`at_cursor` is its value at the position the cursor had when the line was drawn): lets a moved cursor re-order the rows without drawing again.
    value_at: Callable[[float | None], float] | None = field(default=None, compare=False, repr=False)


def ordered_entries(entries: Sequence[LegendEntry], view: SensorgramViewSettings, *, step_known: bool) -> list[LegendEntry]:
    """The entries in the order the Legend menu asks for (`legend_order.py`), whatever order they come in (the plot's own order is `index`). `step_known`: the plot has a step to read
    `at_cursor` at; without one, a Value order by step is the default order (the plot says why)."""
    own = sorted(entries, key=lambda e: e.index)
    order = view.legend_order()
    values = None
    if order.key == SORT_VALUE and (order.value == VALUE_MEAN or step_known):
        values = [e.mean if order.value == VALUE_MEAN else e.at_cursor for e in own]
    return [own[position] for position in order_rows([e.name for e in own], values, order)]


def fill_legend(legend: _Legend, entries: Sequence[LegendEntry], view: SensorgramViewSettings, *, step_known: bool) -> None:
    """Write the entries into the (cleared, styled) legend in the order the view asks for, with one layout pass (`_Legend.add_entries`). Auto follows the Sensorgram's rule, as the
    Legend menu says: no names past `MAX_LEGEND_ENTRIES` lines (`legend_names_lines`), and a legend taller than half the plot is taken away (`fit_legend`); Show names every line."""
    if not legend_names_lines(view.legend_mode, len(entries)):
        return
    legend.add_entries([(pg.PlotCurveItem(pen=pg.mkPen(e.color, width=e.width)), e.text) for e in ordered_entries(entries, view, step_known=step_known)])
    box = legend.parentItem()  # (the plot's view box: `make_legend`)
    fit_legend(legend, len(entries), float(box.height()) if box is not None else 0.0, view.legend_mode)


def stack_lines(
    groups: Mapping[int, Sequence[QGraphicsItem]], entries: Sequence[LegendEntry], view: SensorgramViewSettings, manual: Sequence[str], *, step_known: bool
) -> list[int]:
    """Put the lines in the draw order of the view (`draw_order.py`: Auto / Legend / Manual): every item of a line (`groups[entry.index]`: its curve, bars, band, points, in the order
    the line drew them) gets the z of the line's place, the line at the back the lowest, plus a step per item far below the next line's, so a line's own items stack in the order
    it drew them also when they were made in another order (items kept between redraws, `WindowItems`). Returns the entries' indices, back to front."""
    own = sorted(entries, key=lambda e: e.index)
    legend = ordered_entries(own, view, step_known=step_known)
    place = {e.index: i for i, e in enumerate(own)}
    back = back_to_front(
        [e.key for e in own], view.draw_mode,
        legend_order=[place[e.index] for e in legend], roughness_of=[e.rough for e in own], manual=manual,
    )
    for rank, position in enumerate(back):
        for k, item in enumerate(groups.get(own[position].index, ())):
            z = _STACK_STEP * rank + _ITEM_STEP * k
            if item.zValue() != z:
                item.setZValue(z)
    return [own[position].index for position in back]


def rows_of(entries: Sequence[LegendEntry]) -> list[LineRow]:
    """The Line order table's rows for these entries, in the plot's own order."""
    return [LineRow(e.key, e.name, e.color) for e in sorted(entries, key=lambda e: e.index)]


def median_abs_residual(pairs: Sequence[tuple[float, float]], slope: float, intercept: float) -> float:
    """The median absolute distance of the points (x, y) from the line y = slope * x + intercept; 0 when there is nothing to judge. For a plot whose lines are fits (S_bulk), a line
    whose points sit far from its fit is the rough one."""
    return median_abs([y - (slope * x + intercept) for x, y in pairs if math.isfinite(x) and math.isfinite(y)])


def median_abs(values: Sequence[float]) -> float:
    """The median of the absolute finite values; 0 when there are none (a line with nothing to judge is smooth)."""
    finite = [abs(float(v)) for v in values if math.isfinite(float(v))]
    return float(np.median(finite)) if finite else 0.0


def cursor_value_at(xs: Sequence[float], ys: Sequence[float], x: float | None) -> float:
    """The y of the point at exactly `x` (the cursor snaps to a point's x, so no interpolation); NaN when there is none."""
    if x is None:
        return math.nan
    for px, py in zip(xs, ys):
        if px == x:
            return float(py)
    return math.nan


def mean_of(values: Sequence[float]) -> float:
    """The mean of the finite values; NaN when there are none."""
    finite = [float(v) for v in values if math.isfinite(float(v))]
    return sum(finite) / len(finite) if finite else math.nan


class StepCursor(QObject):
    """The cursor of the LbL and S_bulk plots: the Image panel's own cursor (`AxisCursor`: dashed line + circle on the x axis, the Cube slider's gold) that **jumps from one
    step to the next** (a cycle in the LbL plot, a step's refractive index in the S_bulk plot), because "the value at a step" has to be a measured one. It picks the step the Legend's
    order reads when it sorts by the value At step. Drawn only while that order is on and the plot's Cursor toggle is on; the place is remembered (`key`)."""

    moved = pyqtSignal()

    def __init__(self, plot_item: pg.PlotItem, key: str, parent: QObject) -> None:
        super().__init__(parent)
        self._item = plot_item
        self._key = key
        self._store = None
        self._steps: list[float] = []
        self._x: float | None = None
        self._cursor = AxisCursor(plot_item, cube_color(), self)
        self._cursor.dragged.connect(self._dragged)

    def x(self) -> float | None:
        """The x of the step the cursor stands on (None: the plot has no steps)."""
        return self._x

    def restore_ui_state(self, store) -> None:
        self._store = store
        saved = store.get(self._key)
        if isinstance(saved, (int, float)) and not isinstance(saved, bool):
            self._x = self._nearest(float(saved)) if self._steps else float(saved)

    def readd(self) -> None:
        """Put the cursor's line into the plot (back after `PlotItem.clear()` took every item out); nothing when it is there."""
        self._cursor.line.setZValue(_CURSOR_Z)
        if self._cursor.line not in self._item.items:
            self._item.addItem(self._cursor.line, ignoreBounds=True)

    def set_steps(self, xs: Sequence[float]) -> None:
        """The x of every step the cursor may stand on. It stays where it is if that is still one; else it goes to the nearest, or to the last step when it had no place yet."""
        self._steps = sorted({float(x) for x in xs if math.isfinite(float(x))})
        if not self._steps:
            self._x = None
        elif self._x is None:
            self._x = self._steps[-1]
        elif self._x not in self._steps:
            self._x = self._nearest(self._x)

    def show(self, shown: bool) -> None:
        self._cursor.set_hidden(not shown)
        self._cursor.set_x(self._x)

    def refresh_theme(self) -> None:
        self._cursor.set_color(cube_color())

    def _nearest(self, x: float) -> float:
        return min(self._steps, key=lambda s: abs(s - x))

    def _dragged(self, x: float) -> None:
        if not self._steps:
            return
        snapped = self._nearest(x)
        if snapped == self._x:
            return
        self._x = snapped
        self._cursor.set_x(snapped)
        if self._store is not None:
            self._store.set(self._key, snapped)
        self.moved.emit()


def add_band(item: pg.PlotItem, x: np.ndarray, low: np.ndarray, high: np.ndarray, color: str, *, spline: bool = False) -> None:
    """A translucent band between `low` and `high` along `x` (strictly increasing). The two edges are invisible curves that frame the view; the fill itself stays out of the
    auto-range (its own bounding rectangle can reach far outside the band: the Sensorgram's band has the same rule)."""
    if x.size < 2:
        return
    band_x, lo = (smooth_run(x, low) if spline else (x, low))
    hi = smooth_run(x, high)[1] if spline else high
    low_curve, high_curve = pg.PlotDataItem(band_x, lo, pen=_INVISIBLE_PEN), pg.PlotDataItem(band_x, hi, pen=_INVISIBLE_PEN)
    fill_color = QColor(color)
    fill_color.setAlpha(BAND_ALPHA)
    item.addItem(low_curve)
    item.addItem(high_curve)
    item.addItem(pg.FillBetweenItem(low_curve, high_curve, brush=pg.mkBrush(fill_color)), ignoreBounds=True)


class WindowItems:
    """The plot items of a window plot (LbL, S_bulk), kept in the scene between redraws (`PlotItemPool`) and given new data, instead of `PlotItem.clear()` and new items: with 136
    lines taking ~400 items out and putting ~400 new ones in cost ~0.3 s of pyqtgraph bookkeeping per redraw, and new point items ~0.14 s more.

    Use: ``begin()``; per line ``start_line()``, then the drawing methods (each takes an item of its kind and adds it to the line's list, in drawing order: `stack_lines` stacks them
    in that order); ``end()`` hides what this redraw did not take. Every item comes out at z = 0 until `stack_lines` places it, as a new item did."""

    def __init__(self, plot_item: pg.PlotItem) -> None:
        self._pool = PlotItemPool(plot_item)
        self._line: list[QGraphicsItem] = []
        self._styles: dict[tuple, QPen | QBrush] = {}  # one pen / brush object per look, handed to the point items again at every redraw (`_shared`)

    def begin(self) -> None:
        self._pool.begin()
        self._line = []

    def end(self) -> None:
        self._pool.end()

    def start_line(self) -> list[QGraphicsItem]:
        """A new line: the list its items go into (what `stack_lines` gets for it)."""
        self._line = []
        return self._line

    def _take(self, kind: str, factory: Callable[[], QGraphicsItem], *, ignore_bounds: bool = False) -> QGraphicsItem:
        item = self._pool.take(kind, factory, ignore_bounds=ignore_bounds, z=0.0)
        self._line.append(item)
        return item

    def curve(self, x: np.ndarray, y: np.ndarray, pen) -> pg.PlotCurveItem:
        """A line through the points (antialiased), with `pen` (a dashed pen for a fitted curve); a wide solid line in segments (`segment_mode`)."""
        curve = self._take("curve", lambda: pg.PlotCurveItem(antialias=True))
        pen = pg.mkPen(pen)
        curve.setSegmentedLineMode(segment_mode(pen))  # every time: a kept item may have drawn another pen before
        curve.setData(x, y, pen=pen)
        return curve

    def points(self, x: np.ndarray, y: np.ndarray, *, size: float, pen, brush, tips: list[str]) -> pg.ScatterPlotItem:
        """The points, each with its hover text."""
        scatter = self._take("points", pg.ScatterPlotItem)
        scatter.setData(x=x, y=y, size=size, pen=self._shared(pg.mkPen(pen)), brush=self._shared(pg.mkBrush(brush)), data=tips, hoverable=True, tip=_tip_of_point)
        return scatter

    def _shared(self, style: QPen | QBrush) -> QPen | QBrush:
        """The pen or brush object kept for this look (the first one given). A point item keeps the picture of its marker under the *object* of its pen and brush (pyqtgraph's
        `SymbolAtlas` keys on an id it stamps on them): a new pen at every redraw drew the marker again and added it to the item's picture store, one more per redraw up to
        pyqtgraph's limit of 1,000 (136 lines: ~21 ms of a redraw). The same object finds its picture."""
        if isinstance(style, QPen):
            key: tuple = ("pen", style.color().rgba(), style.widthF(), style.style(), style.capStyle(), style.joinStyle(), style.isCosmetic(), style.brush().style())
        else:
            key = ("brush", style.color().rgba(), style.style())
        if len(self._styles) > _MAX_SHARED_STYLES:  # many colours seen over a long session: start again (only costs the pictures once more)
            self._styles.clear()
        return self._styles.setdefault(key, style)

    def error_bars(self, x: np.ndarray, y: np.ndarray, *, height: np.ndarray, pen, width: np.ndarray | None = None) -> pg.ErrorBarItem:
        """Vertical bars (`height`) and, when given, horizontal ones (`width`); every option is set, so nothing of the item's last use is left."""
        bars = self._take("error_bars", pg.ErrorBarItem)
        bars.setData(x=x, y=y, height=height, width=width, beam=0.0, pen=pen)
        return bars

    def band(self, x: np.ndarray, low: np.ndarray, high: np.ndarray, color: str, *, spline: bool = False) -> None:
        """`add_band` with kept items: two invisible edges that frame the view and the fill between them, out of the auto-range."""
        if x.size < 2:
            return
        band_x, lo = (smooth_run(x, low) if spline else (x, low))
        hi = smooth_run(x, high)[1] if spline else high
        low_curve = self._take("band_edge", lambda: pg.PlotDataItem(pen=_INVISIBLE_PEN))
        high_curve = self._take("band_edge", lambda: pg.PlotDataItem(pen=_INVISIBLE_PEN))
        for edge, values in ((low_curve, lo), (high_curve, hi)):
            edge.blockSignals(True)  # a kept edge is still joined to the fill it had: each `setData` would make that fill work its path out again; `setCurves` does it once
            edge.setData(band_x, values)
            edge.blockSignals(False)
        fill_color = QColor(color)
        fill_color.setAlpha(BAND_ALPHA)
        self._fill("band_fill", low_curve, high_curve, pg.mkBrush(fill_color), ignore_bounds=True)

    def fit_band(self, x: np.ndarray, upper: np.ndarray, lower: np.ndarray, brush) -> None:
        """The S_bulk fit's uncertainty band: a fill between two curves that are not in the plot, counted in the auto-range (as before)."""
        # PlotCurveItem, not PlotDataItem(pen=None): a PlotDataItem without a pen never hands its data to its curve (an empty path at (0, 0) that pulled the autoscale to 0).
        self._fill("fit_band", pg.PlotCurveItem(x, upper), pg.PlotCurveItem(x, lower), brush)

    def _fill(self, kind: str, first, second, brush, *, ignore_bounds: bool = False) -> None:
        fill = self._take(kind, lambda: pg.FillBetweenItem(first, second), ignore_bounds=ignore_bounds)
        fill.setCurves(first, second)
        fill.setBrush(brush)


def _tip_of_point(x: float, y: float, data: str) -> str:
    """A point's hover text: its own (`WindowItems.points`)."""
    return data


class PlotAreaButton(QPushButton):
    """A button that sits **in the plot area** (a child of the plot widget), e.g. "Calculate groups" when the numbers the plot needs are not there. In the middle of an empty plot, in its
    top right corner when there is something drawn (so it does not cover the data). It follows the plot's size."""

    def __init__(self, text: str, plot: QWidget) -> None:
        super().__init__(text, plot)
        self._plot = plot
        self._centered = True
        self.setVisible(False)
        plot.installEventFilter(self)

    def set_centered(self, centered: bool) -> None:
        """True: the middle of the plot (nothing is drawn); False: the top right corner."""
        self._centered = bool(centered)
        self.place()

    def place(self) -> None:
        self.adjustSize()
        area = self._plot.rect()
        if self._centered:
            self.move((area.width() - self.width()) // 2, (area.height() - self.height()) // 2)
        else:
            self.move(area.width() - self.width() - 10, 10)
        self.raise_()

    def setVisible(self, visible: bool) -> None:
        super().setVisible(visible)
        if visible:
            self.place()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._plot and event.type() == QEvent.Type.Resize and self.isVisible():
            self.place()
        return False


@dataclass(frozen=True)
class DrawnState:
    """What a plot window drew last: the look it drew with, its legend entries and, per entry, the plot items of that line. With it a change that only re-orders (the legend's order,
    the Draw order, the legend's corner, the cursor: `SensorgramViewSettings.differs_only_in_order`) puts the rows and the stacking in the new order **without drawing the lines again**
    (~80-120 ms -> ~30 ms). A window sets it at the end of `redraw` and drops it (None) whenever its lines, steps or weighting change."""

    view: SensorgramViewSettings
    unc: UncertaintyLook  # drawn with (any change of it redraws)
    entries: list[LegendEntry]
    groups: dict[int, list]

    def can_reorder(self, view: SensorgramViewSettings, unc: UncertaintyLook) -> bool:
        return unc == self.unc and view.differs_only_in_order(self.view)

    def reordered(self, view: SensorgramViewSettings, cursor_x: float | None) -> DrawnState:
        """The same drawing under `view`, the entries' number at the cursor read at `cursor_x` (the cursor may have moved since the draw)."""
        entries = [replace(e, at_cursor=e.value_at(cursor_x)) if e.value_at is not None else e for e in self.entries]
        return replace(self, view=view, entries=entries)
