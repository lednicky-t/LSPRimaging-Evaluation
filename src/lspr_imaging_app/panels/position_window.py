"""The position window (2026-12-05; reworked 2026-12-06): where each frame sat during a run against the reference cube.

Layout, top to bottom::

    [run] / [stop]                                                                     [Per cube | Per step]
    plot         Per cube: x, y and the total shift r = sqrt(x^2 + y^2) of every cube against the reference, frames the correction cannot fix (blurred, poorly matched) marked, the drift
                 limit as two dashed lines. Per step: range and jitter of each experiment step (`position_step_view.py`). Every plot carries the
                 Sensorgram's plan bar, looking as set there (`position_plan_bar.py`)
    [Copy] [Save report...]                                                                              [Close]

2026-12-06 (maintainer): one check (every frame; the quick check is retired), the views named Per cube / Per step (both show the position), no
status lines between the buttons and the plot, no problems table (the offsets are to be corrected, so pointing at each event is not needed). The
state (running with its progress, out of date with the reason, failed with the reason, no result yet) is in the **window title**; the result's
summary is on the status bar (`position_presenter.py`) and in the report. Clicking in a plot goes to the nearest cube.

The reference cube is not chosen here: the module takes the reference frame's cube; the run button's tool tip says which. **Axes:** a double-click
on the x axis label switches cube number / time, on a y axis label pixels / micrometers, both for the whole app (as on the Sensorgram). The report
(Copy, Save) stays in cube numbers and pixels. The window holds no state of the check: `image/position_presenter.py` tells it what to show and
hears its signals. Size and view are remembered.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QGuiApplication, QHideEvent, QShowEvent
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QPushButton,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from lspr_ui import get_active_theme, load_tabler_icon

from ..analysis.check_report import to_csv, to_json, to_text
from ..analysis.position_summary import DRIFT_LIMIT_PX
from ..selection.position_check_module import PositionView
from .icon_button_style import style_general_icon_button
from .position_plan_bar import PlotStepBar, StepStrip
from .position_plot_units import LIMIT_LABEL_OPTS, R_COLOR, X_COLOR, Y_COLOR, PlotUnits, on_axis_label, style_axes
from .position_step_view import PositionStepView
from .ribbon_icon_size import ICON_SIZE
from .sensorgram.group_menu import segment_stylesheet, segmented_buttons
from .ui_state import UiStateStore

logger = logging.getLogger(__name__)

DEFAULT_SIZE = (760, 640)
MIN_SIZE = (520, 420)
RUN_TIP = "Run the position check: measure every frame against the same wavelength of the reference cube."
STOP_TIP = "Stop the position check."
TITLE = "Position check"
EMPTY_TEXT = "no result yet"
REFERENCE_TIP = "Every frame is compared with the same wavelength of cube {cube} ({why}): the reference frame's cube, else the first cube."
_RUN_COLOR, _STOP_COLOR = "#38bdf8", "#ef4444"  # as the Corrections tab's Position button
VIEW_SHIFT, VIEW_STEPS = "shift", "steps"  # stored values of the remembered view; shown as "Per cube" / "Per step"
_VIEW_LABELS = {VIEW_SHIFT: "Per cube", VIEW_STEPS: "Per step"}
_VIEW_TIPS = {
    VIEW_SHIFT: "The position of every cube against the reference cube (x, y and the total shift r = √(x² + y²)), with the drift limit.",
    VIEW_STEPS: "The position condensed per experiment step: its range and its jitter, with their limits.",
}

PathChooser = Callable[[QWidget, str], "Path | None"]


def _ask_save_path(parent: QWidget, default_name: str) -> Path | None:
    chosen, _filter = QFileDialog.getSaveFileName(
        parent, "Save the report", default_name, "JSON report (*.json);;Table of numbers (*.csv);;Text (*.txt)"
    )
    return Path(chosen) if chosen else None


class PositionWindow(QDialog):
    run_requested = pyqtSignal()
    cancel_requested = pyqtSignal()
    x_unit_toggle_requested = pyqtSignal()  # a double-click on the x axis label
    y_unit_toggle_requested = pyqtSignal()  # a double-click on the y axis label
    frame_requested = pyqtSignal(int, object)  # cube, wavelength (None: keep the one on screen)
    _saved = pyqtSignal(str, str)  # (path, error text or "") - from the writing thread

    def __init__(self, *, size_key: str, view_key: str, ui_state: UiStateStore | None = None, choose_path: PathChooser = _ask_save_path,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        self.setModal(False)
        self._store, self._size_key, self._view_key = ui_state, size_key, view_key
        self._choose_path = choose_path
        self._view: PositionView | None = None
        self._running = False
        self._stale = ""
        self._failure: str | None = None
        self._progress = ""
        self._note = ""  # a one-off message (a saved report, a save that failed) shown in the title until the next change
        self._status = ""
        self._reference_line = ""
        self._units = PlotUnits()
        self._strip = StepStrip()
        self._made_room: tuple[float, ...] = ()  # the shift plot's y range as `_make_room` set it (another one: the user's zoom)
        self._cube_on_screen: int | None = None

        self.run_button, self.stop_button = QToolButton(self), QToolButton(self)
        self.run_button.setToolTip(RUN_TIP)
        self.stop_button.setToolTip(STOP_TIP)
        self.stop_button.hide()
        view_row, _view_group, self.view_buttons = segmented_buttons(self, (VIEW_SHIFT, VIEW_STEPS), _VIEW_LABELS, _VIEW_TIPS, "position_view")

        self.plot = pg.PlotWidget(self)
        self._apply_axis_labels()
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.legend = self.plot.addLegend(offset=(10, 10))
        self.curve_x = self.plot.plot(name="x (right +)", pen=pg.mkPen(X_COLOR, width=0), connect="finite")
        self.curve_y = self.plot.plot(name="y (down +)", pen=pg.mkPen(Y_COLOR, width=0), connect="finite")
        self.curve_r = self.plot.plot(name="r = √(x² + y²)", pen=pg.mkPen(R_COLOR, width=0), connect="finite")  # how far, whatever the direction
        self.marks = pg.ScatterPlotItem(size=8, symbol="o", pen=pg.mkPen(None))
        self.plot.addItem(self.marks)
        self.cursor = pg.InfiniteLine(angle=90, movable=False)
        self.cursor.hide()
        self.plot.addItem(self.cursor, ignoreBounds=True)
        # The drift limit on both sides of the reference cube (the shift is 0 there): one line pair for x and y, at the mean of the two calibrations in
        # micrometers, as the Per step plots' limit lines. The verdict itself is made in pixels, on how far the image corners moved (`position_summary`).
        self.limit_lines = [pg.InfiniteLine(angle=0, movable=False, label="", labelOpts=dict(LIMIT_LABEL_OPTS)) for _ in range(2)]
        for line in self.limit_lines:
            line.hide()
            self.plot.addItem(line, ignoreBounds=True)  # a line is no data: the next curve is what keeps the limits inside the plot's own range
        self.limit_span = self.plot.plot([], [], pen=pg.mkPen((0, 0, 0, 0)))  # invisible: only its two points count when the plot ranges itself
        self.step_bar = PlotStepBar(self.plot)
        self.plot.getPlotItem().vb.sigResized.connect(self._make_room)
        self.plot.getPlotItem().autoBtn.clicked.connect(self._make_room)  # pyqtgraph's "A" ranges to the data alone

        self.step_view = PositionStepView(self)
        self.plot_stack = QStackedWidget(self)
        self.plot_stack.addWidget(self.plot)
        self.plot_stack.addWidget(self.step_view)
        self.copy_button = QPushButton("Copy", self)
        self.copy_button.setToolTip("Copy the report (findings and the numbers per step) to the clipboard as text.")
        self.save_button = QPushButton("Save report…", self)
        self.close_button = QPushButton("Close", self)

        top = QHBoxLayout()
        top.setSpacing(4)
        for button in (self.run_button, self.stop_button):
            top.addWidget(button)
        top.addStretch(1)
        top.addWidget(view_row)
        for button in (self.copy_button, self.save_button, self.close_button):
            button.setAutoDefault(False)
        bottom = QHBoxLayout()
        bottom.addWidget(self.copy_button)
        bottom.addWidget(self.save_button)
        bottom.addStretch(1)
        bottom.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)
        layout.addLayout(top)
        layout.addWidget(self.plot_stack, 1)
        layout.addLayout(bottom)

        self._copied_timer = QTimer(self)
        self._copied_timer.setSingleShot(True)
        self._copied_timer.timeout.connect(lambda: self.copy_button.setText("Copy"))
        self.run_button.clicked.connect(lambda _checked=False: self.run_requested.emit())
        self.stop_button.clicked.connect(lambda _checked=False: self.cancel_requested.emit())
        self.plot.scene().sigMouseClicked.connect(self._on_plot_clicked)
        for step_plot in self.step_view.plots.values():
            step_plot.scene().sigMouseClicked.connect(lambda click, plot=step_plot: self._on_plot_clicked(click, plot))
        for key, button in self.view_buttons.items():
            button.clicked.connect(lambda _checked=False, view=key: self.show_view(view))
        self.copy_button.clicked.connect(self._copy)
        self.save_button.clicked.connect(self._save)
        self.close_button.clicked.connect(self.close)
        self._saved.connect(self._on_saved)
        self.resize(*self._saved_size())
        saved_view = self._store.get(self._view_key) if self._store is not None else None
        self._apply_view(saved_view if saved_view in (VIEW_SHIFT, VIEW_STEPS) else VIEW_SHIFT)  # restoring is not a change to save
        self.refresh_theme()
        self.set_state(view=None, running=False, stale="", failure=None)

    # -- what to show ---------------------------------------------------------------------------------------------------------

    def set_reference(self, cube: int | None, why: str) -> None:
        """The cube the next check compares with, and why that one (None: no dataset)."""
        self._reference_line = "" if cube is None else REFERENCE_TIP.format(cube=cube, why=why)
        self.run_button.setToolTip(f"{RUN_TIP}\n\n{self._reference_line}" if self._reference_line else RUN_TIP)
        self._render_status()

    def set_units(self, units: PlotUnits) -> None:
        """Show the plot's axes in ``units``; an axis whose unit changed shows its whole range again."""
        before, self._units = self._units, units
        if units == before:
            return
        self._apply_axis_labels()
        self._draw()
        view_box = self.plot.getPlotItem().vb
        if (units.cube_seconds is None) != (before.cube_seconds is None):
            view_box.enableAutoRange(axis=pg.ViewBox.XAxis)
        if units.um_per_px != before.um_per_px:
            self._range_shift()

    def set_step_strip(self, strip: StepStrip) -> None:
        """The Sensorgram's plan bar on this window's x axis (set after `set_units`)."""
        if strip == self._strip:
            return
        self._strip = strip
        self._draw_step_bar()
        self.step_view.set_step_strip(strip)
        self._make_room()

    def show_view(self, view: str) -> None:
        """The position of every cube (Per cube), or range and jitter per step (Per step); remembered."""
        self._apply_view(view)
        if self._store is not None:
            self._store.set(self._view_key, view)

    def _apply_view(self, view: str) -> None:
        self.view_buttons[view].setChecked(True)
        self.plot_stack.setCurrentWidget(self.step_view if view == VIEW_STEPS else self.plot)

    def set_state(self, *, view: PositionView | None, running: bool, stale: str, failure: str | None) -> None:
        """Show ``view`` (None: no result). ``stale``: why it no longer fits (empty: it does)."""
        changed = view is not self._view
        new_data = changed and (view is None or self._view is None or view.series is not self._view.series)  # not only another grouping into steps
        self._view, self._running, self._stale, self._failure = view, running, stale, failure
        if not running:
            self._progress = ""
        self._note = ""
        self.run_button.setVisible(not running)
        self.stop_button.setVisible(running)
        self.copy_button.setEnabled(view is not None)
        self.save_button.setEnabled(view is not None)
        if changed:
            self._draw()
        if new_data:
            self._range_shift()
        self._render_status()

    def set_progress(self, fraction: float, message: str) -> None:
        self._progress = f"{message} ({round(100 * fraction)} %)" if fraction >= 0 else message
        self._render_status()

    def set_current_cube(self, cube: int) -> None:
        """Mark the cube of the image on screen in the plot."""
        self._cube_on_screen = int(cube)
        self._place_cursor()

    def view(self) -> PositionView | None:
        return self._view

    def status_text(self) -> str:
        """The state the title shows after "Position check" (empty for a current result)."""
        return self._status

    # -- drawing --------------------------------------------------------------------------------------------------------------

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        for button, icon, colour in (
            (self.run_button, "player-play", _RUN_COLOR), (self.stop_button, "player-stop", _STOP_COLOR),
        ):
            style_general_icon_button(button)
            button.setIcon(load_tabler_icon(icon, color=colour, size=ICON_SIZE * 2, stroke_width=2.1))
        for button in self.view_buttons.values():
            button.setStyleSheet(segment_stylesheet())
        style_axes(self.plot)
        self.step_bar.refresh_theme()
        self.step_view.refresh_theme()
        self.cursor.setPen(pg.mkPen(theme.text_dim, style=Qt.PenStyle.DashLine))
        self._draw()
        self._render_status()

    def _apply_axis_labels(self) -> None:
        self.plot.setLabel("bottom", self._units.x_label)
        self.plot.setLabel("left", f"Position x, y, r ({self._units.length_unit})")

    def _place_cursor(self) -> None:
        x = np.nan if self._cube_on_screen is None else float(self._units.x_of(np.array([self._cube_on_screen]))[0])
        if np.isfinite(x):
            self.cursor.setPos(x)
        shown = self._view is not None and bool(np.isfinite(x))
        self.cursor.setVisible(shown)
        self.step_view.set_cursor(x if shown else None)

    def _draw(self) -> None:
        view = self._view
        if view is None:
            self.curve_x.setData([], [])
            self.curve_y.setData([], [])
            self.curve_r.setData([], [])
            self.marks.setData([], [])
        else:
            series = view.series
            at_x = self._units.x_of(series.cubes)
            shift = series.shift_px * np.array(self._units.xy_scale)
            self.curve_x.setData(at_x, shift[:, 0], connect="finite")
            self.curve_y.setData(at_x, shift[:, 1], connect="finite")
            self.curve_r.setData(at_x, np.hypot(shift[:, 0], shift[:, 1]), connect="finite")  # of the lengths shown (µm: each axis scaled first)
            marked = np.array([bool(f) for f in series.flagged], dtype=bool) & np.isfinite(at_x)  # what a shift correction cannot fix
            at_y = np.where(np.isfinite(shift[:, 1]), shift[:, 1], 0.0)  # a cube that could not be measured: on the zero line
            self.marks.setData(at_x[marked], at_y[marked], brush=pg.mkBrush(get_active_theme().accent_gold))
        self._draw_limit_lines()
        self._draw_step_bar()
        self.step_view.set_data(() if view is None else view.steps, self._units, np.empty(0) if view is None else view.series.cubes)
        self._place_cursor()

    def _limit(self) -> float:
        """The drift limit in the unit of the plot."""
        return DRIFT_LIMIT_PX * self._units.length_scale

    def _draw_limit_lines(self) -> None:
        theme = get_active_theme()
        value = self._limit()
        for line, sign in zip(self.limit_lines, (1.0, -1.0)):
            line.setPen(pg.mkPen(theme.accent_gold, width=1.5, style=Qt.PenStyle.DashLine))
            line.setPos(sign * value)
            line.label.setColor(theme.accent_gold)
            line.label.setText(f"drift limit {sign * value:+.3g} {self._units.length_unit}")  # unit always: the axis may be in µm
            line.setVisible(self._view is not None)
        x = self.curve_x.xData
        x = np.empty(0) if x is None else np.asarray(x, dtype=float)
        x = x[np.isfinite(x)]
        if self._view is None or not x.size:
            self.limit_span.setData([], [])
        else:
            self.limit_span.setData([x[0], x[0]], [-value, value])

    def _draw_step_bar(self) -> None:
        """The plan bar of the shift plot; without a result there is no plot to put it on."""
        if self._view is None:
            self.step_bar.show(StepStrip(settings=self._strip.settings), ())
            return
        x = self.curve_x.xData
        self.step_bar.show(self._strip, [(x, self.curve_x.yData), (x, self.curve_y.yData)])

    def _range_shift(self) -> None:
        """The shift plot's whole y range, clear of the plan bar. Ends the user's own zoom: only for a new result or another unit."""
        self.plot.getPlotItem().vb.enableAutoRange(axis=pg.ViewBox.YAxis)
        self._make_room()

    def _make_room(self, *_args: object) -> None:
        """While the shift plot ranges itself: widen its y range so that the bar hides no point. A y range the user zoomed to is left alone."""
        view_box = self.plot.getPlotItem().vb
        if not (view_box.autoRangeEnabled()[1] or self._made_room == tuple(view_box.viewRange()[1])):
            return
        values = np.concatenate([np.empty(0)] + [np.asarray(c.yData, dtype=float) for c in (self.curve_x, self.curve_y) if c.yData is not None])
        values = values[np.isfinite(values)]
        if self._view is None or not self.step_bar.item.is_shown() or not values.size:
            if self._made_room:
                self._made_room = ()
                view_box.enableAutoRange(axis=pg.ViewBox.YAxis)
            return
        limit = self._limit()
        low, high = min(float(values.min()), -limit), max(float(values.max()), limit)  # the limit lines stay in view
        pad = 0.04 * (high - low) or 0.5
        view_box.setYRange(*self.step_bar.y_range(low - pad, high + pad), padding=0)
        self._made_room = tuple(view_box.viewRange()[1])

    def _render_status(self) -> None:
        """The state goes into the window title (no status lines in the window, maintainer 2026-12-06)."""
        view = self._view
        if self._running:
            status = self._progress or "running…"
        elif self._failure is not None:
            status = f"failed: {self._failure}"
        elif view is None:
            status = EMPTY_TEXT
        elif self._stale:
            status = f"out of date ({self._stale}), run it again"
        else:
            status = ""
        if self._note:
            status = f"{status}; {self._note}" if status else self._note
        self._status = status
        self.setWindowTitle(f"{TITLE} - {status}" if status else TITLE)

    # -- going to a frame -------------------------------------------------------------------------------------------------------

    def _on_plot_clicked(self, click, plot: pg.PlotWidget | None = None) -> None:
        """A click in a plot (the shift plot unless one of the per-step plots is given)."""
        if click.button() != Qt.MouseButton.LeftButton:
            return
        plot = self.plot if plot is None else plot
        at = click.scenePos()
        if click.double():
            if on_axis_label(plot, "left", at):
                self.y_unit_toggle_requested.emit()
                return
            if on_axis_label(plot, "bottom", at):
                self.x_unit_toggle_requested.emit()
                return
        view_box = plot.getPlotItem().vb
        if view_box.sceneBoundingRect().contains(at):  # a click on an axis is not a click on a cube
            self.go_to_nearest(view_box.mapSceneToView(at).x())

    def go_to_nearest(self, at_x: float) -> None:
        """Show the cube nearest to ``at_x`` (in the units of the x axis)."""
        if self._view is None:
            return
        distance = np.abs(self._units.x_of(self._view.series.cubes) - at_x)
        if np.isfinite(distance).any():
            self.frame_requested.emit(int(self._view.series.cubes[int(np.nanargmin(distance))]), None)

    # -- copy and save ------------------------------------------------------------------------------------------------------------

    def _copy(self) -> None:
        if self._view is None:
            return
        QGuiApplication.clipboard().setText(to_text(self._view.report))
        self.copy_button.setText("Copied")
        self._copied_timer.start(1500)

    def _save(self) -> None:
        if self._view is None:
            return
        report = self._view.report
        path = self._choose_path(self, "position_check.json")
        if path is None:
            return
        suffix = path.suffix.lower()
        text = to_csv(report) if suffix == ".csv" else to_text(report) if suffix == ".txt" else to_json(report)
        if suffix == ".csv" and not text:
            self._note = "no table per step to save as CSV: choose .json or .txt"
            self._render_status()
            return
        self.save_button.setEnabled(False)

        def write() -> None:
            try:
                path.write_text(text, encoding="utf-8", newline="\n")
                self._saved.emit(str(path), "")
            except OSError as exc:
                logger.warning("Could not save the report to %s: %s", path, exc)
                self._saved.emit(str(path), str(exc))

        threading.Thread(target=write, name="position-report-save", daemon=True).start()  # a file write never blocks the window

    def _on_saved(self, path: str, error: str) -> None:
        self.save_button.setEnabled(self._view is not None)
        self._note = f"could not save the report: {error}" if error else f"saved {path}"
        self._render_status()

    # -- remembered state -----------------------------------------------------------------------------------------------------------

    def _saved_size(self) -> tuple[int, int]:
        saved = self._store.get(self._size_key) if self._store is not None else None
        if isinstance(saved, list) and len(saved) == 2 and all(type(v) is int for v in saved) and saved[0] >= MIN_SIZE[0] and saved[1] >= MIN_SIZE[1]:
            return saved[0], saved[1]
        return DEFAULT_SIZE

    def showEvent(self, event: QShowEvent) -> None:
        self.refresh_theme()  # the theme may have changed since it was last shown
        super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        if self._store is not None:
            self._store.set(self._size_key, [self.width(), self.height()])
        super().hideEvent(event)
