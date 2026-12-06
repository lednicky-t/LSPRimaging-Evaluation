"""The image-motion window (2026-12-05): shows when the image moved during a run, which frames are disturbed, and goes to them.

Layout, top to bottom::

    [quick] [full] / [stop]   status text (running / out of date / failed, else what the result was made from)   [Shift | Per step] [Quick | Full]
    plot         Shift: x and y of every cube against the reference, flagged cubes marked. Per step: range and jitter (`motion_step_view.py`).
                 Every plot carries the Sensorgram's plan bar, looking as set there (`motion_plan_bar.py`)
    problems     what went wrong, where, how far (`motion_problems.py`)      <- a click shows that frame in the image
    [Copy] [Save report...]                                                                              [Close]

States: *no result* (an explanation), *running* (progress in the status line, the two check buttons become one Stop, the previous result stays),
*current*, *out of date* (kept, with the reason), *failed* (the reason; the previous result stays). Clicking in the plot goes to the nearest cube.

The reference cube is not chosen here (maintainer, 2026-12-05): the module takes it from the app; the check buttons' tool tips and the status text say
which. **Axes:** a double-click on the x axis label switches cube number / time, on a y axis label pixels / micrometers, both for the whole app
(as on the Sensorgram); the problems table follows. The status sentences and the report (Copy, Save) stay in cube numbers and pixels.
The window holds no state of the check: `image/motion_presenter.py` tells it what to show and hears its signals. Size and view are remembered.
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
    QLabel,
    QPushButton,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from lspr_ui import get_active_theme, load_tabler_icon

from ..analysis.check_report import to_csv, to_json, to_text
from ..analysis.motion_store import FULL, QUICK
from ..selection.image_motion_module import MotionView
from .icon_button_style import style_general_icon_button
from .motion_plan_bar import PlotStepBar, StepStrip
from .motion_plot_units import X_COLOR, Y_COLOR, PlotUnits, on_axis_label, style_axes
from .motion_problems import MotionProblems
from .motion_step_view import MotionStepView
from .ribbon_icon_size import ICON_SIZE
from .sensorgram.group_menu import segment_stylesheet, segmented_buttons
from .ui_state import UiStateStore

logger = logging.getLogger(__name__)

DEFAULT_SIZE = (760, 640)
MIN_SIZE = (520, 420)
QUICK_TIP = "Quick check: measure one wavelength (the one of the image on screen) in every cube: drift and jumps between cubes."
FULL_TIP = "Full check: measure every wavelength of every cube: also finds a single frame disturbed in the middle of a cube. Takes much longer."
STOP_TIP = "Stop the motion measurement."
EMPTY_TEXT = "No motion result yet. Quick check reads one wavelength of every cube; Full check reads every frame."
REFERENCE_TIP = (
    "Every frame is compared with the same wavelength of cube {cube} ({why}). The app picks it: the cube of the chromatic correction, "
    "else of the stored reference frame, else the first cube."
)
_RUN_COLOR, _STOP_COLOR = "#38bdf8", "#ef4444"  # as the Analysis tab's Motion button
_DEPTH_LABELS = {QUICK: "Quick", FULL: "Full"}
_DEPTH_TIPS = {QUICK: "Show the result of the quick check.", FULL: "Show the result of the full check."}
VIEW_SHIFT, VIEW_STEPS = "shift", "steps"
_VIEW_LABELS = {VIEW_SHIFT: "Shift", VIEW_STEPS: "Per step"}
_VIEW_TIPS = {
    VIEW_SHIFT: "Shift of every cube against the reference.",
    VIEW_STEPS: "Range and jitter of the position inside each experiment step, with their limits.",
}

PathChooser = Callable[[QWidget, str], "Path | None"]


def _ask_save_path(parent: QWidget, default_name: str) -> Path | None:
    chosen, _filter = QFileDialog.getSaveFileName(
        parent, "Save the report", default_name, "JSON report (*.json);;Table of numbers (*.csv);;Text (*.txt)"
    )
    return Path(chosen) if chosen else None


class MotionWindow(QDialog):
    run_requested = pyqtSignal(str)  # QUICK or FULL
    cancel_requested = pyqtSignal()
    depth_chosen = pyqtSignal(str)
    x_unit_toggle_requested = pyqtSignal()  # a double-click on the x axis label
    y_unit_toggle_requested = pyqtSignal()  # a double-click on the y axis label
    frame_requested = pyqtSignal(int, object)  # cube, wavelength (None: keep the one on screen)
    _saved = pyqtSignal(str, str)  # (path, error text or "") - from the writing thread

    def __init__(self, *, size_key: str, view_key: str, ui_state: UiStateStore | None = None, choose_path: PathChooser = _ask_save_path,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Image motion")
        self.setModal(False)
        self._store, self._size_key, self._view_key = ui_state, size_key, view_key
        self._choose_path = choose_path
        self._view: MotionView | None = None
        self._running = False
        self._stale = ""
        self._failure: str | None = None
        self._progress = ""
        self._reference_line = ""
        self._units = PlotUnits()
        self._strip = StepStrip()
        self._made_room: tuple[float, ...] = ()  # the shift plot's y range as `_make_room` set it (another one: the user's zoom)
        self._cube_on_screen: int | None = None

        self.quick_button, self.full_button, self.stop_button = QToolButton(self), QToolButton(self), QToolButton(self)
        self.quick_button.setToolTip(QUICK_TIP)
        self.full_button.setToolTip(FULL_TIP)
        self.stop_button.setToolTip(STOP_TIP)
        self.stop_button.hide()
        depth_row, _depth_group, depth_buttons = segmented_buttons(self, (QUICK, FULL), _DEPTH_LABELS, _DEPTH_TIPS, "motion_depth")
        self.show_quick, self.show_full = depth_buttons[QUICK], depth_buttons[FULL]
        view_row, _view_group, self.view_buttons = segmented_buttons(self, (VIEW_SHIFT, VIEW_STEPS), _VIEW_LABELS, _VIEW_TIPS, "motion_view")
        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)

        self.plot = pg.PlotWidget(self)
        self._apply_axis_labels()
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.legend = self.plot.addLegend(offset=(10, 10))
        self.curve_x = self.plot.plot(name="x (right +)", pen=pg.mkPen(X_COLOR, width=0), connect="finite")
        self.curve_y = self.plot.plot(name="y (down +)", pen=pg.mkPen(Y_COLOR, width=0), connect="finite")
        self.marks = pg.ScatterPlotItem(size=8, symbol="o", pen=pg.mkPen(None))
        self.plot.addItem(self.marks)
        self.cursor = pg.InfiniteLine(angle=90, movable=False)
        self.cursor.hide()
        self.plot.addItem(self.cursor, ignoreBounds=True)
        self.step_bar = PlotStepBar(self.plot)
        self.plot.getPlotItem().vb.sigResized.connect(self._make_room)
        self.plot.getPlotItem().autoBtn.clicked.connect(self._make_room)  # pyqtgraph's "A" ranges to the data alone

        self.step_view = MotionStepView(self)
        self.plot_stack = QStackedWidget(self)
        self.plot_stack.addWidget(self.plot)
        self.plot_stack.addWidget(self.step_view)
        self.problems = MotionProblems(self)
        self.copy_button = QPushButton("Copy", self)
        self.copy_button.setToolTip("Copy the report (findings and the numbers per step) to the clipboard as text.")
        self.save_button = QPushButton("Save report…", self)
        self.close_button = QPushButton("Close", self)

        top = QHBoxLayout()
        top.setSpacing(4)
        for button in (self.quick_button, self.full_button, self.stop_button):
            top.addWidget(button)
        top.addWidget(self.status_label, 1)
        top.addWidget(view_row)
        top.addSpacing(8)
        top.addWidget(depth_row)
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
        layout.addWidget(self.plot_stack, 3)
        layout.addWidget(self.problems, 1)
        layout.addLayout(bottom)

        self._copied_timer = QTimer(self)
        self._copied_timer.setSingleShot(True)
        self._copied_timer.timeout.connect(lambda: self.copy_button.setText("Copy"))
        self.quick_button.clicked.connect(lambda _checked=False: self.run_requested.emit(QUICK))
        self.full_button.clicked.connect(lambda _checked=False: self.run_requested.emit(FULL))
        self.stop_button.clicked.connect(lambda _checked=False: self.cancel_requested.emit())
        self.show_quick.clicked.connect(lambda _checked=False: self.depth_chosen.emit(QUICK))
        self.show_full.clicked.connect(lambda _checked=False: self.depth_chosen.emit(FULL))
        self.problems.frame_requested.connect(self.frame_requested)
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
        self.set_state(view=None, running=False, stale="", failure=None, depths=())

    # -- what to show ---------------------------------------------------------------------------------------------------------

    def set_reference(self, cube: int | None, why: str) -> None:
        """The cube the next check compares with, and why that one (None: no dataset)."""
        self._reference_line = "" if cube is None else REFERENCE_TIP.format(cube=cube, why=why)
        for button, tip in ((self.quick_button, QUICK_TIP), (self.full_button, FULL_TIP)):
            button.setToolTip(f"{tip}\n\n{self._reference_line}" if self._reference_line else tip)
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
        """The shift of every cube, or range and jitter per step; remembered."""
        self._apply_view(view)
        if self._store is not None:
            self._store.set(self._view_key, view)

    def _apply_view(self, view: str) -> None:
        self.view_buttons[view].setChecked(True)
        self.plot_stack.setCurrentWidget(self.step_view if view == VIEW_STEPS else self.plot)

    def set_state(self, *, view: MotionView | None, running: bool, stale: str, failure: str | None, depths: tuple[str, ...]) -> None:
        """Show ``view`` (None: no result). ``stale``: why it no longer fits (empty: it does). ``depths``: the checks there is a result of."""
        changed = view is not self._view
        new_data = changed and (view is None or self._view is None or view.series is not self._view.series)  # not only another grouping into steps
        self._view, self._running, self._stale, self._failure = view, running, stale, failure
        if not running:
            self._progress = ""
        self.quick_button.setVisible(not running)
        self.full_button.setVisible(not running)
        self.stop_button.setVisible(running)
        for button, depth in ((self.show_quick, QUICK), (self.show_full, FULL)):
            button.setVisible(len(depths) > 1)
            button.setChecked(view is not None and view.result.depth == depth)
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

    def view(self) -> MotionView | None:
        return self._view

    def status_text(self) -> str:
        return self.status_label.text()

    # -- drawing --------------------------------------------------------------------------------------------------------------

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        for button, icon, colour in (
            (self.quick_button, "arrows-move", _RUN_COLOR), (self.full_button, "stack-3", _RUN_COLOR), (self.stop_button, "player-stop", _STOP_COLOR),
        ):
            style_general_icon_button(button)
            button.setIcon(load_tabler_icon(icon, color=colour, size=ICON_SIZE * 2, stroke_width=2.1))
        for button in (self.show_quick, self.show_full):
            button.setStyleSheet(segment_stylesheet())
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
        self.plot.setLabel("left", f"Shift ({self._units.length_unit})")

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
            self.marks.setData([], [])
        else:
            series = view.series
            at_x = self._units.x_of(series.cubes)
            shift = series.shift_px * np.array(self._units.xy_scale)
            self.curve_x.setData(at_x, shift[:, 0], connect="finite")
            self.curve_y.setData(at_x, shift[:, 1], connect="finite")
            concerned = {c for e in view.events for c in range(e.first_cube, e.last_cube + 1)}
            marked = np.array([bool(f) or int(c) in concerned for c, f in zip(series.cubes, series.flagged)], dtype=bool)
            marked &= np.isfinite(at_x)
            at_y = np.where(np.isfinite(shift[:, 1]), shift[:, 1], 0.0)  # a cube that could not be measured: on the zero line
            self.marks.setData(at_x[marked], at_y[marked], brush=pg.mkBrush(get_active_theme().accent_gold))
        self._draw_step_bar()
        self.step_view.set_data(() if view is None else view.steps, self._units, np.empty(0) if view is None else view.series.cubes)
        self.problems.set_view(view, self._units)
        self._place_cursor()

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
        low, high = float(values.min()), float(values.max())
        pad = 0.04 * (high - low) or 0.5
        view_box.setYRange(*self.step_bar.y_range(low - pad, high + pad), padding=0)
        self._made_room = tuple(view_box.viewRange()[1])

    def _render_status(self) -> None:
        theme = get_active_theme()
        view = self._view
        if self._running:
            text, colour = self._progress or "Running…", theme.accent_blue
        elif self._failure is not None:
            text, colour = f"The motion check failed: {self._failure}", theme.accent_red
        elif view is None:
            text, colour = f"{EMPTY_TEXT}\n{self._reference_line}".rstrip(), theme.text_dim
        elif self._stale:
            text, colour = f"Out of date: {self._stale}. Run the check again.", theme.accent_gold
        else:
            text, colour = f"{view.report.summary}\n{view.report.subtitle}", theme.text_dim
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {colour};")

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
        path = self._choose_path(self, "image_motion.json")
        if path is None:
            return
        suffix = path.suffix.lower()
        text = to_csv(report) if suffix == ".csv" else to_text(report) if suffix == ".txt" else to_json(report)
        if suffix == ".csv" and not text:
            self.status_label.setText("There is no table per step to save as CSV: choose .json or .txt.")
            return
        self.save_button.setEnabled(False)

        def write() -> None:
            try:
                path.write_text(text, encoding="utf-8", newline="\n")
                self._saved.emit(str(path), "")
            except OSError as exc:
                logger.warning("Could not save the report to %s: %s", path, exc)
                self._saved.emit(str(path), str(exc))

        threading.Thread(target=write, name="motion-report-save", daemon=True).start()  # a file write never blocks the window

    def _on_saved(self, path: str, error: str) -> None:
        self.save_button.setEnabled(self._view is not None)
        self.status_label.setText(f"Could not save the report: {error}" if error else f"Saved {path}")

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
