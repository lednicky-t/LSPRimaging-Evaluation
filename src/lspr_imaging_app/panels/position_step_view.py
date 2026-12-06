"""The "Per step" view of the position window (2026-12-05, in place of the table per step): two plots over the same x axis as the shift plot.

Layout::

    Range    three bars per experiment step (x, y, r), a dashed line at the limit
    Jitter   the same, with its own limit

Both carry the Sensorgram's plan bar, which names the steps (`position_plan_bar.py`). Each plot has **one** limit line for x and y (maintainer,
2026-12-06). The limits are set in pixels; in micrometers the line stands at the mean of the x and y calibration, while who is over a limit is still
judged in pixels, axis by axis, as the report does. Where the two calibrations differ, a bar closer to the line than half that difference can
therefore be marked on the other side of it; the tool tip says so.

**Range**: largest minus smallest position inside the step. **Jitter**: the cube-to-cube shake, with steady drift largely removed. The **r** bar
(2026-12-06) is the same in the plane: range r = the largest distance between two positions of the step, jitter r = sqrt(jitter x^2 + jitter y^2)
(`position_summary.StepPosition`). In micrometers r is scaled by the mean of the two calibrations (x and y are each scaled by their own). They are separate
plots, not a value with an error bar: jitter is not the uncertainty of the range. A bar over its limit has a gold outline (the limits and who is over
them are `analysis/position_summary.py`'s, in pixels). Hovering a bar gives the numbers; a click is the window's (it goes to the cube there).
Display only.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget

from lspr_ui import get_active_theme

from ..analysis.position_summary import DRIFT_LIMIT_PX, JITTER_LIMIT_PX, StepPosition
from .position_plan_bar import PlotStepBar, StepStrip
from .position_plot_units import LIMIT_LABEL_OPTS, R_COLOR, X_COLOR, Y_COLOR, PlotUnits, style_axes

NO_STEPS_TEXT = "No experiment step holds at least 3 measured cubes: nothing to show per step."
RANGE, JITTER = "Range", "Jitter"
_TIPS = {
    RANGE: "Range: largest minus smallest position inside the step; r: the largest distance between two of its positions.",
    JITTER: "Jitter: the shake from one cube to the next, with steady drift largely removed; r: sqrt(x² + y²).",
}
_LIMITS = {RANGE: DRIFT_LIMIT_PX, JITTER: JITTER_LIMIT_PX}
_GAP = 0.08  # of a step's width, left free at each side of its bars
_COLOURS = (X_COLOR, Y_COLOR, R_COLOR)
_HEADROOM = 1.2  # above the highest bar or limit


def _values(step: StepPosition, quantity: str) -> tuple[float, float, float]:
    """(x, y, r) in pixels."""
    if quantity == RANGE:
        return (*step.range_px, step.range_r_px)
    return (*step.jitter_px, step.jitter_r_px)


def _shown(px: tuple[float, float, float], units: PlotUnits) -> np.ndarray:
    """(x, y, r) in the plot's unit: x and y by their own calibration; r is a distance in no one direction, so the mean of the two (as the
    limit line), except the jitter, whose r follows from x and y exactly."""
    sx, sy = units.xy_scale
    return np.array([px[0] * sx, px[1] * sy, px[2] * units.length_scale])


class PositionStepView(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._steps: tuple[StepPosition, ...] = ()
        self._tops: dict[str, float] = {}  # quantity -> the highest bar or limit plus headroom
        self._units = PlotUnits()
        self._extent: tuple[float, float] | None = None
        self.bars: dict[str, list[pg.BarGraphItem]] = {RANGE: [], JITTER: []}
        self.limit_lines: dict[str, list[pg.InfiniteLine]] = {RANGE: [], JITTER: []}
        self._strip = StepStrip()
        self.plots: dict[str, pg.PlotWidget] = {}
        self.step_bars: dict[str, PlotStepBar] = {}
        self.cursors: list[pg.InfiniteLine] = []
        self.hint = QLabel(NO_STEPS_TEXT, self)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.hint)
        for quantity in (RANGE, JITTER):
            plot = pg.PlotWidget(self)
            plot.showGrid(y=True, alpha=0.2)
            cursor = pg.InfiniteLine(angle=90, movable=False)
            cursor.hide()
            plot.addItem(cursor, ignoreBounds=True)
            self.plots[quantity] = plot
            self.step_bars[quantity] = PlotStepBar(plot)
            self.cursors.append(cursor)
            layout.addWidget(plot, 1)
        legend = self.plots[RANGE].addLegend(offset=(10, 4), colCount=3)
        for name, colour in zip(("x", "y", "r"), _COLOURS):
            legend.addItem(pg.PlotDataItem(pen=pg.mkPen(colour, width=6)), name)
        self.plots[JITTER].setXLink(self.plots[RANGE])
        for plot in self.plots.values():
            plot.getPlotItem().vb.sigResized.connect(self._range_y)  # the bar is never lower than a line of text: its share of the height follows
        self.refresh_theme()

    def set_data(self, steps: Sequence[StepPosition], units: PlotUnits, cubes: np.ndarray) -> None:
        """Draw ``steps``; the x axis covers all the measured ``cubes``, as the shift plot does."""
        self._steps, self._units = tuple(steps), units
        known = units.x_of(cubes)
        known = known[np.isfinite(known)]
        self._extent = (float(known.min()), float(known.max())) if known.size else None
        self._draw()

    def set_step_strip(self, strip: StepStrip) -> None:
        """The Sensorgram's plan bar on this view's x axis."""
        if strip != self._strip:
            self._strip = strip
            self._draw()

    def set_cursor(self, x: float | None) -> None:
        for cursor in self.cursors:
            if x is not None:
                cursor.setPos(x)
            cursor.setVisible(x is not None)

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        for quantity, plot in self.plots.items():
            style_axes(plot)
            self.step_bars[quantity].refresh_theme()
        for cursor in self.cursors:
            cursor.setPen(pg.mkPen(theme.text_dim, style=Qt.PenStyle.DashLine))
        self.hint.setStyleSheet(f"color: {theme.text_dim};")
        self._draw()

    # -- internals ------------------------------------------------------------------------------------------------------------

    def _clear(self) -> None:
        for quantity, plot in self.plots.items():
            for item in (*self.bars[quantity], *self.limit_lines[quantity]):
                plot.removeItem(item)
            self.bars[quantity].clear()
            self.limit_lines[quantity].clear()
        self._tops.clear()

    def _draw(self) -> None:
        self._clear()
        shown = bool(self._steps)
        self.hint.setVisible(not shown)
        for plot in self.plots.values():
            plot.setVisible(shown)
        if not shown:
            return
        units, theme = self._units, get_active_theme()
        placed = [(step, units.span(step.first_cube, step.last_cube)) for step in self._steps]
        placed = [(step, span) for step, span in placed if span is not None]
        for quantity, plot in self.plots.items():
            plot.setLabel("left", f"{quantity} ({units.length_unit})")
            limit = _LIMITS[quantity]
            top = 0.0
            xs: list[float] = []
            ys: list[float] = []
            for step, (x0, x1) in placed:
                px = _values(step, quantity)
                height = _shown(px, units) if quantity == RANGE else self._jitter_shown(px, units)
                top = max(top, float(np.nanmax(height)))
                inset = _GAP * (x1 - x0)
                edges = np.linspace(x0 + inset, x1 - inset, len(_COLOURS) + 1)
                xs += [float(a + b) / 2.0 for a, b in zip(edges[:-1], edges[1:])]
                ys += [float(h) for h in height]
                pens = [pg.mkPen(theme.accent_gold, width=2) if value > limit else pg.mkPen(colour, width=0) for value, colour in zip(px, _COLOURS)]
                brushes = []
                for colour in _COLOURS:
                    fill = QColor(colour)
                    fill.setAlpha(150)
                    brushes.append(pg.mkBrush(fill))
                item = pg.BarGraphItem(x0=edges[:-1], x1=edges[1:], height=height, pens=pens, brushes=brushes)
                item.setToolTip(self._tip(step, quantity))
                plot.addItem(item)
                self.bars[quantity].append(item)
            value = limit * units.length_scale
            line = pg.InfiniteLine(pos=value, angle=0, movable=False, pen=pg.mkPen(theme.accent_gold, width=1.5, style=Qt.PenStyle.DashLine),
                                   label=f"limit {value:.3g} {units.length_unit}", labelOpts={**LIMIT_LABEL_OPTS, "color": theme.accent_gold})
            plot.addItem(line, ignoreBounds=True)
            self.limit_lines[quantity].append(line)
            top = max(top, value)
            self._tops[quantity] = top * _HEADROOM
            self.step_bars[quantity].show(self._strip, [(np.array(xs), np.array(ys))])
        self.plots[RANGE].setLabel("bottom", "")
        self.plots[RANGE].getPlotItem().getAxis("bottom").showLabel(False)
        self.plots[JITTER].setLabel("bottom", units.x_label)
        if self._extent is not None:
            lows = [self._extent[0], *(span[0] for _step, span in placed)]
            highs = [self._extent[1], *(span[1] for _step, span in placed)]
            self.plots[RANGE].setXRange(min(lows), max(highs), padding=0.02)
        self._range_y()

    @staticmethod
    def _jitter_shown(px: tuple[float, float, float], units: PlotUnits) -> np.ndarray:
        x, y, _r = _shown(px, units)
        return np.array([x, y, float(np.hypot(x, y))])

    def _range_y(self, *_args: object) -> None:
        for quantity, top in self._tops.items():
            self.plots[quantity].setYRange(*self.step_bars[quantity].y_range(0.0, top), padding=0)

    def _tip(self, step: StepPosition, quantity: str) -> str:
        px = _values(step, quantity)
        x, y, r = _shown(px, self._units) if quantity == RANGE else self._jitter_shown(px, self._units)
        cubes = f"cube {step.first_cube}" if step.first_cube == step.last_cube else f"cubes {step.first_cube}-{step.last_cube}"
        limit = _LIMITS[quantity]
        sx, sy = self._units.xy_scale
        told = f"limit {limit:g} px"
        if self._units.um_per_px is not None:
            told += f", the line at {limit * self._units.length_scale:.3g} µm"
            if f"{sx:.3g}" != f"{sy:.3g}":
                told += (f": the mean of the x and y calibration ({sx:.3g} and {sy:.3g} µm per pixel). "
                         "The gold outline is judged in pixels, x and y each")
        return (f"{step.label} ({cubes}, {step.cubes} measured)\n{quantity}: x {x:.3f}, y {y:.3f}, r {r:.3f} {self._units.length_unit}\n"
                f"{told}\n{_TIPS[quantity]}")
