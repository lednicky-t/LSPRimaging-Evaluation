"""The LbL plot: a floating window with the shift of each line against the cycle number (bilayers deposited) of a layer-by-layer experiment.

Screen purpose: see how the resonance moves with every deposited bilayer, and whether the growth is regular. Two views of the same numbers: the **accumulated** shift (total
shift from the start step, a growing curve) and the shift **per cycle** (the change from the previous cycle alone, a falling curve when the layers saturate). A floating window,
not a panel (as the S_bulk plot: a rare check), opened and closed from the Sensorgram's LbL pop-up.

Layout::

    [Lines: (individual) (groups)] | [Shift: (accumulated) (per cycle)] | [Points & lines] [Uncertainty] [Legend] [Plot] [Guides] | [Fitting] [save]
    +----------------------------------------------------------+
    |  y: accumulated shift (nm)   or   shift per cycle (nm)     |   per line (its Sensorgram colour / the group colour):
    |      ●──●──●──●  points joined by a line, bars = the           |   one point per cycle, vertical bar = the two step SEMs
    |                  uncertainty of the shift                      |   added in quadrature
    |  x: cycle (0 = the start step, 1 = after the first bilayer ...) |
    +----------------------------------------------------------+
    status line: why something is missing (no series set, lines not calculated, ...)

Display only: the numbers are the ones the Sensorgram's lines carry per step (computed with the curves while this window is open, `StepOverlays.stats_wanted`) or the ROI table's
group rows (`StepTableModule.group_numbers`); the arithmetic is `analysis/lbl_series.py`. The window remembers its size, place and the Lines and Shift choices.

**Ribbon.** Lines and Shift are pairs of picture buttons (the Sensorgram's own "individual" and "average by group" pictures; a dashed baseline with strokes up from it for
Accumulated, a staircase with a stroke between neighbouring dots for Per cycle). Points & lines, Uncertainty and Legend are the same menus as the Sensorgram's View tab and the S_bulk
window (`plot_look.py`, one definition for every plot; **each plot keeps its own values**): points and lines on / off, size, width, Straight / Spline, the legend, and the bars or band of the points (SEM or SD of
the steps).

**Fitting** (`lbl_fit_controls.py`): the options of the per-ROI fit y = B + A(1 - exp(-n/τ)) behind the ROI table's S0 column (the session's, one undo step each), its summary, and the
Fitted curves toggle: each ROI line's fitted curve, dashed, over its fit window (Accumulated: the model less the line's cycle-0 mean; Per cycle: the model's change from the cycle
before). Group lines get none: a group's S0 is the mean of its ROIs' own fits. The fits are made from the ROI table's numbers, the same as an individual line's by construction
(`analysis/step_table.py`); they run while this window shows the curves or the table shows the S0 column.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QByteArray, Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from lspr_ui import get_active_theme

from ...analysis.export_tables import Table
from ...analysis.lbl_series import LblPoint, lbl_points
from ...analysis.step_table import RowNumbers
from ..plot_export_button import ExportData, PlotExportButton
from ..ui_state import UiStateStore
from ..window_trace import trace_window
from .bulk_plot import BulkLine, _separator
from .curve_smoothing import smooth_run
from ..spectra.pick_menu import PickMenu
from .draw_after_shown import DrawAfterShown
from .draw_order import roughness
from .plot_window_draw import (
    LegendEntry,
    PlotAreaButton,
    DrawnState,
    StepCursor,
    WindowItems,
    cursor_value_at,
    fill_legend,
    legend_name,
    make_legend,
    mean_of,
    rows_of,
    stack_lines,
    style_legend,
)
from ...analysis.lbl_fit import LblFit
from ...selection.lbl_fit_module import LblFitModule
from ...selection.plot_axes_module import PlotAxesModule
from .lbl_fit_controls import LblFitControls
from ...selection.plot_line_order_module import PLOT_LBL, PlotLineOrderModule
from .axis_apply import AxisStyler
from .axis_controls import AxisControls
from .guide_controls import GuideControls
from .broken_axis import BrokenAxisItem
from .guide_items import GuideGestures, GuideLines, GuideViewBox
from .view_settings import LINE_SPLINE, UNCERTAINTY_BAND, SensorgramViewSettings, UncertaintyLook
from .plot_look import LINES_SENSORGRAM, WINDOW_LOOK_DEFAULTS, PlotLookControls, PlotLookKeys, UncertaintyControls, UncertaintyKeys, lines_pick_menu, restore_pick
from .window_look_icons import accumulated_picture, cycle_picture

SHIFT_ACCUMULATED = "accumulated"
SHIFT_CYCLE = "cycle"
GEOMETRY_KEY = "sensorgram/lbl_plot_geometry"
LINES_KEY = "sensorgram/lbl_plot_lines"
SHIFT_KEY = "sensorgram/lbl_plot_shift"
CURSOR_KEY = "sensorgram/lbl_plot_cursor"  # the cycle the cursor stands on
SHIFT_LABELS = {SHIFT_ACCUMULATED: "Accumulated", SHIFT_CYCLE: "Per cycle"}
SHIFT_PICTURES = {SHIFT_ACCUMULATED: accumulated_picture(), SHIFT_CYCLE: cycle_picture()}
SHIFT_TIPS = {
    SHIFT_ACCUMULATED: "Accumulated: the total shift from the start step (cycle 0), growing with every bilayer. Every point is measured from the start level.",
    SHIFT_CYCLE: "Per cycle: the shift of each bilayer alone, the change from the previous cycle. Every point is measured from the cycle before it.",
}
MAX_TICKED_CYCLES = 30  # up to this many cycles every one is a tick; more: the axis chooses
_SHIFT_NAME = {SHIFT_ACCUMULATED: "Accumulated shift", SHIFT_CYCLE: "Shift per cycle"}


def _bytes_of(values: np.ndarray) -> tuple[str, tuple[int, ...], bytes]:
    """An array as a dictionary key: its type, shape and contents."""
    return values.dtype.str, values.shape, values.tobytes()


@dataclass(frozen=True)
class LblStep:
    """One cycle of the series as the plan has it: the step's reference, its number on the bar (``order``) and its solution's name."""

    ref: object
    order: int
    name: str


class LblPlotWindow(QWidget):
    """The floating LbL plot. The owner hands it the lines (`set_lines`) and the series' steps (`set_steps`); it asks for group numbers through `calculate_requested`.
    Its Points & lines, Legend and Uncertainty menus are the shared definitions of `plot_look.py` with this window's own values and remembered keys."""

    calculate_requested = pyqtSignal()
    lines_mode_changed = pyqtSignal(str)
    closed = pyqtSignal()
    on_screen = pyqtSignal()
    """Opened and painted with its last picture: the owner hands it new lines now (`draw_after_shown.py`)."""

    def __init__(
        self, parent: QWidget | None = None, line_order: PlotLineOrderModule | None = None, plot_axes: PlotAxesModule | None = None, fits: LblFitModule | None = None,
    ) -> None:
        """`fits`: the per-ROI LbL fits (the Fitting menu's options and summary, the fitted curves); None = a private set of options and no curves."""
        super().__init__(parent, Qt.WindowType.Window)
        self._fits = fits
        self.setWindowTitle("LbL series")
        trace_window(self, "lbl")  # shown / hidden / closed in the app log
        self._draws = 0  # redraws so far: `_draw_on_screen` draws only when the owner did not
        DrawAfterShown(self, self._draw_on_screen)
        self.resize(640, 440)
        # This window's own look: the menus are the shared definitions (`plot_look.py`), the values and the remembered keys are this window's.
        self.look = PlotLookControls(self, PlotLookKeys.with_prefix("sensorgram/lbl_plot_look"), WINDOW_LOOK_DEFAULTS, object_prefix="lbl_plot", joined=True)
        self.uncertainty = UncertaintyControls(self, UncertaintyKeys.with_prefix("sensorgram/lbl_plot_look"), object_prefix="lbl_plot")
        self._store: UiStateStore | None = None
        self._lines: list[BulkLine] = []
        self._steps: list[LblStep] = []
        self._y_label = "Step mean (nm)"
        self._labels = ("", "")  # the quantities the axes show, as the last redraw named them (the Plot menu keeps its options per quantity)
        self._drawing = False
        self._note = ""
        self._drawn: list[tuple[BulkLine, list[LblPoint]]] = []
        self._points_of: dict[tuple, list[LblPoint]] = {}  # each drawn line's points by its numbers (`_line_points`)
        self._last_entries: list[LegendEntry] = []  # the lines drawn now: the Line order table's rows
        self._state: DrawnState | None = None  # what was drawn last, for a change that only re-orders (None: draw everything again)
        self.look.attach_line_order(line_order, PLOT_LBL, "LbL series", lambda: rows_of(self._last_entries))  # the Manual draw order's list is the session's

        self._plot = pg.PlotWidget(parent=self, viewBox=GuideViewBox(), axisItems={"bottom": BrokenAxisItem("bottom")})  # the bottom axis counts from the Plot menu's zero
        self._plot.showGrid(x=True, y=True, alpha=0.15)
        self._styler = AxisStyler(self._plot.getPlotItem())  # the Plot menu's tick spacing, grid and display range
        self._items = WindowItems(self._plot.getPlotItem())  # the lines' items, kept between redraws
        self.axes = AxisControls(self, plot_axes, PLOT_LBL, lambda: self._labels, lambda: self._visible_range(), object_prefix="lbl_axes", zero_steps=self._zero_step_choices)
        self.guides = GuideControls(self, self.axes.module, PLOT_LBL, lambda: self._labels, object_prefix="lbl_guides", view_middle=lambda: self._guide_lines.view_middle())
        self._guide_lines = GuideLines(self._plot.getPlotItem())  # drawn again after every redraw
        self._guide_lines.label_moved.connect(self.guides.move_label)
        self._guide_lines.moved.connect(self.guides.move_guide)  # dragged with the mouse: the table keeps it
        self._guide_gestures = GuideGestures(self._plot.getPlotItem(), self._guide_lines, self.guides, lambda text: self.status.setText(text))  # right-click: add a guide here, a guide's menu
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self._lines_pick = lines_pick_menu(self)
        bar.addWidget(self._lines_pick)
        bar.addWidget(_separator(self))
        self._shift_pick = PickMenu(self, name_on_face=False)  # as the Sensorgram's Plot tab picks: the chosen picture is the button
        for key in (SHIFT_ACCUMULATED, SHIFT_CYCLE):
            self._shift_pick.add_choice(key, SHIFT_LABELS[key], SHIFT_TIPS[key], SHIFT_PICTURES[key])
        self._shift_pick.finish()
        self._shift_pick.setToolTip("Which shift is plotted.")
        bar.addWidget(self._shift_pick)
        bar.addWidget(_separator(self))
        for menu in (self.look.lines_menu, self.uncertainty.menu, self.look.legend_menu, self.axes.menu, self.guides.menu):
            bar.addWidget(menu)
        bar.addWidget(_separator(self))
        self.fitting = LblFitControls(self, fits.settings() if fits is not None else None, fits.summary if fits is not None else None)
        bar.addWidget(self.fitting.menu)
        bar.addStretch(1)
        self.export_button = PlotExportButton("lbl_series", lambda: self._plot.getPlotItem(), self.export_data, self)
        bar.addWidget(self.export_button)
        outer.addLayout(bar)
        self._legend = make_legend(self._plot.getPlotItem())
        self._cursor = StepCursor(self._plot.getPlotItem(), CURSOR_KEY, self)  # the cycle the legend's "Value at step" order reads (jumps from cycle to cycle)
        self._cursor.moved.connect(self._look_changed)
        outer.addWidget(self._plot, 1)
        self.calculate_button = PlotAreaButton("Calculate groups", self._plot)  # in the plot area, not the row: the plot is empty exactly when it is needed
        self.calculate_button.setToolTip("The groups' step numbers are not calculated yet (or out of date): calculate them, as the ROI table's refresh button does.")
        self.status = QLabel("", self)
        self.status.setWordWrap(True)
        outer.addWidget(self.status)

        self._lines_pick.currentIndexChanged.connect(lambda _i: self.lines_mode_changed.emit(self.lines_mode()))
        self._shift_pick.currentIndexChanged.connect(lambda _i: self.redraw() if self.isVisible() else None)
        self.calculate_button.clicked.connect(lambda _checked=False: self.calculate_requested.emit())
        self.look.settings_changed.connect(self._look_changed)
        self.uncertainty.settings_changed.connect(self._look_changed)
        self.axes.axes_changed.connect(self._axes_changed)
        self.fitting.curves_changed.connect(self._curves_changed)
        if fits is not None:
            fits.fits_changed.connect(self._fits_changed)
        self.refresh_theme()

    # -- what it shows ------------------------------------------------------------------------------------------------------------

    def lines_mode(self) -> str:
        return self._lines_pick.currentData() or LINES_SENSORGRAM

    def set_lines_mode(self, mode: str) -> None:
        """Press the Lines button of `mode` and report it, as a click does (a restore calls `restore_ui_state`, which does not)."""
        index = self._lines_pick.findData(mode)
        if index >= 0:
            self._lines_pick.setCurrentIndex(index)  # reports, as a pick does (a restore does not)

    def shift_mode(self) -> str:
        return self._shift_pick.currentData() or SHIFT_ACCUMULATED

    def set_shift_mode(self, mode: str) -> None:
        """Press the Shift button of `mode` (the plot is redrawn when shown)."""
        index = self._shift_pick.findData(mode)
        if index >= 0:
            self._shift_pick.setCurrentIndex(index)

    def _visible_range(self) -> tuple[tuple[float, float], tuple[float, float]]:
        (x_low, x_high), (y_low, y_high) = self._plot.getPlotItem().getViewBox().viewRange()
        return (float(x_low), float(x_high)), (float(y_low), float(y_high))

    def _axes_changed(self) -> None:
        """The Plot menu's options changed (or an axis shows another quantity): ticks and grid at once; a range is shown by drawing the plot again."""
        new = self.axes.axes()
        old = self._styler.axes()
        only_guides, redraw_needed = old.only_guides_differ(new), old.needs_redraw(new)
        self._styler.set_axes(new)
        if only_guides:  # a guide was added, edited or removed: the lines are put right without drawing the plot again
            self._guide_lines.set_guides(new.y.guides, new.y.guide_decimals)
            return
        if not redraw_needed:  # a new step value, the minor step, the grid: the styler applied it at once; only a range or a step set / cleared needs the items drawn again
            if old.x.zero != new.x.zero:
                self._set_cycle_ticks()  # the one-tick-per-cycle labels count from the zero
            return
        if not self._drawing and self.isVisible():
            self.redraw()

    def _look_changed(self, *_args: object) -> None:
        """A look option changed, or the cursor moved. When that only re-orders (`DrawnState.can_reorder`: the legend's order, the Draw order, the legend's corner, the cursor) the lines stay and
        the legend rows and the stacking are put in the new order (~30 ms instead of ~80-120); anything else, or nothing drawn yet, draws the plot again."""
        if not self.isVisible():
            return
        state, view, unc = self._state, self.look.settings(), self.uncertainty.settings()
        if state is None or not state.can_reorder(view, unc):
            self.redraw()
            return
        self._legend.clear()
        style_legend(self._legend, view)
        self._state = state.reordered(view, self._cursor.x())
        self._apply_order(self._state.entries, view, state.groups)

    # -- fitted curves -------------------------------------------------------------------------------------------------------------

    def _sync_fit_wanted(self) -> None:
        """The fits run for this window while it is shown with the Fitted curves on (`LblFitModule.set_active(..., "plot")`)."""
        if self._fits is not None:
            self._fits.set_active(self.isVisible() and self.fitting.curves_shown(), "plot")

    def _curves_changed(self) -> None:
        self._sync_fit_wanted()
        if self.isVisible():
            self.redraw()

    def _fits_changed(self) -> None:
        """New fits (or none, after an option change): the summary at once; the curves drawn again when they are shown."""
        self.fitting.refresh_note()
        if self.isVisible() and self.fitting.curves_shown():
            self.redraw()

    def _fit_of(self, line: BulkLine) -> LblFit | None:
        if self._fits is None or line.roi_id is None:
            return None
        found = self._fits.roi_fit(line.roi_id)
        return found[0] if found is not None and found[0].ok else None

    def _draw_fit(self, line: BulkLine, fit: LblFit, mode: str, view: SensorgramViewSettings) -> bool:
        """The fitted curve of a ROI line over its window, dashed in the line's colour: B + A(1 - exp(-n/τ)) less the line's cycle-0 mean (Accumulated), or the model's
        change from one cycle to the next, f(x) - f(x - 1) (Per cycle). False when it cannot be placed (no cycle-0 mean for the Accumulated view)."""
        start = fit.origin_cycle if mode == SHIFT_ACCUMULATED else fit.origin_cycle + 1
        if fit.end_cycle < fit.origin_cycle + 1:  # no cycle after the origin: nothing to draw
            return False
        x = np.linspace(start, fit.end_cycle, max(2, 20 * (fit.end_cycle - start) + 1))
        if mode == SHIFT_ACCUMULATED:
            base = float(line.numbers.mean[0]) if len(line.numbers.mean) else math.nan
            if not math.isfinite(base):
                return False
            y = fit.curve(x) - base
        else:
            y = fit.curve(x) - fit.curve(x - 1.0)
        self._items.curve(x, y, pg.mkPen(line.color, width=max(1.0, view.line_width), style=Qt.PenStyle.DashLine))
        return True

    def set_steps(self, steps: Sequence[LblStep]) -> None:
        self._steps = list(steps)
        self._state = None

    def set_lines(self, lines: Sequence[BulkLine], *, y_label: str, note: str = "", need_calculation: bool = False) -> None:
        """New lines (or none, with `note` saying why); redraws when shown."""
        self._lines, self._y_label, self._note = list(lines), y_label, note
        self._state = None
        self.calculate_button.set_centered(not self._lines)
        self.calculate_button.setVisible(need_calculation)
        if self.isVisible():
            self.redraw()

    def _set_cycle_ticks(self) -> None:
        """One tick per cycle, labelled with the cycle's number counted from the Plot menu's zero (the cycle itself when there is none). A tick step of the Plot menu replaces these
        (pyqtgraph would draw them over it); then the axis counts from the zero by itself."""
        axis = self._plot.getPlotItem().getAxis("bottom")
        if self._styler.ticks_are_pinned("x") or not 0 < len(self._steps) <= MAX_TICKED_CYCLES:
            axis.setTicks(None)
            return
        zero = self._styler.axes().x.zero or 0.0
        axis.setTicks([[(k, f"{round(k - zero, 9) + 0.0:g}") for k in range(len(self._steps))]])

    def _zero_step_choices(self) -> list[tuple[str, float]]:
        """The cycles as (label, x) for the Plot menu's "Zero at" list: the x of a cycle is its number."""
        return [(f"{k} · {step.name}" if step.name else str(k), float(k)) for k, step in enumerate(self._steps)]

    def _unit(self) -> str:
        return self._y_label.split("(")[-1].rstrip(")") if "(" in self._y_label else ""

    def redraw(self) -> None:
        self._draws += 1
        self._state = None
        item = self._plot.getPlotItem()
        self._styler.release_unpinned()
        self._items.begin()
        self._cursor.readd()  # in the plot (nothing when it is there already)
        self._legend.clear()
        self._drawn = []
        view, unc = self.look.settings(), self.uncertainty.settings()
        style_legend(self._legend, view)
        self._cursor.set_steps([float(k) for k in range(len(self._steps))])
        entries: list[LegendEntry] = []
        groups: dict[int, list] = {}  # entry index -> the plot items of that line (for the draw order)
        mode = self.shift_mode()
        unit = self._unit()
        item.setLabel("bottom", "Cycle (bilayers; 0 = the start step)")
        item.setLabel("left", _SHIFT_NAME[mode] + (f" ({unit})" if unit else ""))
        self._drawing, self._labels = True, (item.getAxis("bottom").labelText, item.getAxis("left").labelText)
        self.axes.labels_changed()
        self.guides.labels_changed()
        self._drawing = False
        self._set_cycle_ticks()
        notes = [self._note] if self._note else []
        if len(self._steps) < 2:
            notes.append("Set the start step and the steps per cycle in the LbL pop-up: the series needs at least two cycles inside the plan.")
        refs = tuple(s.ref for s in self._steps)
        curves = self.fitting.curves_shown() and self._fits is not None
        roi_lines = fitted = 0
        known, self._points_of = self._points_of, {}
        for line in self._lines:
            points = self._line_points(line.numbers, refs, unc.kind, known)
            self._drawn.append((line, points))
            suffix = "" if line.current else " (out of date)"
            line_items = self._items.start_line()
            entry = self._draw_line(line, points, mode, view, unc, suffix, index=len(entries))
            if entry is not None:
                if curves and line.roi_id is not None:
                    roi_lines += 1
                    fit = self._fit_of(line)
                    fitted += bool(fit is not None and self._draw_fit(line, fit, mode, view))
                entries.append(entry)
                groups[entry.index] = list(line_items)  # the curve with its line: the draw order stacks them together
        self._items.end()
        if curves:
            notes.append(self._curves_note(roi_lines, fitted))
        self._apply_order(entries, view, groups)
        self._state = DrawnState(view, unc, entries, groups)
        self.status.setText(" ".join(notes))
        self._guide_lines.set_guides(self.axes.axes().y.guides, self.axes.axes().y.guide_decimals)
        self._styler.pin_ranges(autoscale_first=True)  # the Plot menu's display range replaces the autoscale

    def _line_points(self, numbers: RowNumbers, refs: tuple, spread: str, known: dict[tuple, list[LblPoint]]) -> list[LblPoint]:
        """`lbl_points` of one line, taken from the last redraw when the line's step numbers, the steps and the spread are the same (`known`), so a look change or a new
        Sensorgram draw with the same numbers does no arithmetic again (136 lines x 41 cycles: ~50 ms of a ~200 ms redraw). The key is the numbers themselves, not their object
        (the Sensorgram hands new objects at every draw): the points are those `lbl_points` gives for them, to the last bit."""
        if not refs:
            return []
        key = (refs, spread, numbers.refs, *(_bytes_of(np.asarray(a)) for a in (numbers.n, numbers.mean, numbers.sd)))
        points = known.get(key)
        if points is None:
            points = lbl_points(numbers, refs, spread)
        self._points_of[key] = points  # only this redraw's lines are kept
        return points

    def _curves_note(self, roi_lines: int, fitted: int) -> str:
        """What the status line says about the fitted curves: how many ROI lines have one, and why the others do not."""
        if not self._lines:
            return ""
        if not roi_lines:
            return "Fitted curves are drawn for ROI lines only (a group's S0 is the mean of its ROIs' own fits): show individual ROIs on the Sensorgram."
        if fitted == roi_lines:
            return f"Fitted curves (dashed): {fitted} ROI line{'s' if fitted != 1 else ''}."
        summary = self._fits.summary() if self._fits is not None else None
        why = "fitting..." if summary is not None and summary.running else "no fit: the ROI table's step numbers are not calculated, or the ROI's series is too short (its S0 cell says why)"
        return f"Fitted curves (dashed): {fitted} of {roi_lines} ROI lines; the others {why}."

    def _apply_order(self, entries: list[LegendEntry], view: SensorgramViewSettings, groups: dict[int, list]) -> None:
        """The legend rows in the order the Legend menu asks for, which line lies over which (the Draw order), and the step cursor (drawn only while the order reads the value at a step)."""
        order = view.legend_order()
        step = self._cursor.x()
        fill_legend(self._legend, entries, view, step_known=step is not None)
        stack_lines(groups, entries, view, self.look.manual_order(), step_known=step is not None)
        self._last_entries = entries
        self.look.lines_changed()  # an open Line order table follows the lines
        self._cursor.show(bool(view.show_cursor and order.needs_step() and step is not None))
        note = ""
        if order.needs_step():
            note = f"Order by the value at cycle {step:g}. Drag the cursor to change it." if step is not None else "No cycles yet: there is no step to read a value at."
        self.look.set_order_note(note)

    def _draw_line(
        self, line: BulkLine, points: list[LblPoint], mode: str, view: SensorgramViewSettings, unc: UncertaintyLook, suffix: str, *, index: int
    ) -> LegendEntry | None:
        """One line: the points joined, with the uncertainty of the shift as bars or a band. Cycle 0 has no per-cycle value (it has no cycle before it) and is left out of that view."""
        xs, ys, errs, tips = [], [], [], []
        kind = unc.kind.upper()
        for p in points:
            value, u = (p.accumulated, p.accumulated_u) if mode == SHIFT_ACCUMULATED else (p.cycle_shift, p.cycle_shift_u)
            if not math.isfinite(value):
                continue
            step = self._steps[p.cycle]
            xs.append(float(p.cycle))
            ys.append(value)
            errs.append(u if math.isfinite(u) else 0.0)
            tips.append(f"cycle {p.cycle} (step {step.order}, {step.name}): {value:.3f}" + (f" ± {u:.3f} ({kind})" if math.isfinite(u) else ""))
        if not xs:
            return None
        x, y, e = np.array(xs), np.array(ys), np.array(errs)
        spline = view.line_style == LINE_SPLINE
        entry = LegendEntry(
            index, line.short_label or line.label, legend_name(line.label, line.short_label, view) + suffix, line.color, view.line_width,
            mean=mean_of(ys), at_cursor=cursor_value_at(xs, ys, self._cursor.x()), key=line.short_label or line.label, rough=roughness(ys),
            value_at=lambda x, xs=xs, ys=ys: cursor_value_at(xs, ys, x),
        )
        if view.show_lines:
            line_x, line_y = smooth_run(x, y) if spline else (x, y)
            self._items.curve(line_x, line_y, pg.mkPen(line.color, width=view.line_width))
        if unc.show:
            if unc.style == UNCERTAINTY_BAND:
                self._items.band(x, y - e, y + e, line.color, spline=spline)
            else:
                self._items.error_bars(x, y, height=2 * e, pen=pg.mkPen(line.color, width=1.0))
        if view.show_points:
            self._items.points(x, y, size=view.point_size, pen=pg.mkPen(line.color, width=1.6), brush=pg.mkBrush(line.color), tips=tips)
        return entry

    # -- export ---------------------------------------------------------------------------------------------------------------------

    def export_data(self) -> ExportData | None:
        if not self._drawn or not any(points for _line, points in self._drawn):
            raise ValueError("Nothing to export: no line has LbL steps.")
        rows = []
        for line, points in self._drawn:
            for p in points:
                step = self._steps[p.cycle]
                rows.append((line.label, p.cycle, step.order, step.name, p.mean, p.sem, p.sd, p.n, p.accumulated, p.accumulated_u, p.cycle_shift, p.cycle_shift_u))
        tables = {
            "lbl_points": Table(
                ("line", "cycle", "step", "solution", "mean", "sem", "sd", "n", "accumulated_shift", "accumulated_u", "cycle_shift", "cycle_shift_u"), tuple(rows),
            ),
        }
        info = {"y": self._y_label, "lines": self.lines_mode(), "shift_shown": self.shift_mode(), "uncertainty": self.uncertainty.settings().kind, "cycles": len(self._steps)}
        if self.fitting.curves_shown() and self._fits is not None:
            fit_rows = []
            for line, _points in self._drawn:
                fit = self._fit_of(line)
                if fit is not None:
                    fit_rows.append((line.label, line.roi_id, fit.s0, fit.s0_u, fit.a, fit.a_u, fit.tau, fit.tau_u, fit.offset, fit.chi2_red, fit.origin_cycle, fit.end_cycle,
                                     fit.n_points, "; ".join(fit.flags)))
            tables["lbl_fits"] = Table(
                ("line", "roi_id", "s0", "s0_u", "a", "a_u", "tau", "tau_u", "offset", "chi2_red", "origin_cycle", "end_cycle", "n_points", "flags"), tuple(fit_rows),
            )
            info["lbl_fit"] = self._fits.record()  # the options, the steps and what the numbers are
        return ExportData(tables, info)

    # -- window -------------------------------------------------------------------------------------------------------------------

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        self._plot.setBackground(theme.toolbar_bg)
        item = self._plot.getPlotItem()
        for name in ("bottom", "left"):
            axis = item.getAxis(name)
            axis.setPen(pg.mkPen(theme.text_muted))
            axis.setTextPen(pg.mkPen(theme.text_muted))
        self.export_button.refresh_theme()
        self._guide_lines.refresh_theme()
        self.guides.refresh_theme()
        self._cursor.refresh_theme()
        self.look.refresh_theme()
        self.uncertainty.refresh_theme()
        self._lines_pick.refresh_theme()
        self._shift_pick.refresh_theme()
        self.fitting.refresh_theme()
        if self.isVisible():
            self.redraw()

    def restore_ui_state(self, store: UiStateStore) -> None:
        self._store = store
        self.look.restore_ui_state(store)
        self.uncertainty.restore_ui_state(store)
        self._cursor.restore_ui_state(store)
        self.fitting.restore_ui_state(store)
        restore_pick(store, LINES_KEY, self._lines_pick)
        restore_pick(store, SHIFT_KEY, self._shift_pick)
        geometry = store.get(GEOMETRY_KEY)
        if isinstance(geometry, str) and geometry:
            try:
                self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))
            except (ValueError, UnicodeError):  # a damaged value: the default size and place
                pass

    def _remember_geometry(self) -> None:
        if self._store is not None:
            self._store.set(GEOMETRY_KEY, bytes(self.saveGeometry().toBase64()).decode("ascii"))

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._sync_fit_wanted()  # the plot itself is drawn after the window is on screen (`_draw_on_screen`)

    def _draw_on_screen(self) -> None:
        """On screen with its last picture: the owner hands new lines (`on_screen`, which draws); without an owner, or when it drew nothing, draw here."""
        before = self._draws
        self.on_screen.emit()
        if self._draws == before:
            self.redraw()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        super().hideEvent(event)
        self._sync_fit_wanted()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._remember_geometry()
        super().closeEvent(event)
        self.closed.emit()
