"""The image-motion window (2026-12-05): shows when the image moved during a run, which frames are disturbed, and goes to them.

Layout, top to bottom::

    Reference cube [ 12 ]  (the cube of the chromatic correction)        [Quick check] [Full check]  [Quick | Full result]
    status line  (running / out of date / failed, else what the result was made from)
    plot         shift x and y of every cube against the reference (px); flagged cubes marked
    events       What | Cubes | Wavelength | Size (px)      <- a click shows that frame in the image
    > Motion per experiment step   (folded; the table)
    [Copy] [Save report...]                                                                              [Close]

States: *no result* (an explanation), *running* (progress in the status line, the two check buttons become one Stop, the previous result stays),
*current*, *out of date* (kept, with the reason), *failed* (the reason; the previous result stays). Clicking in the plot goes to the nearest cube.
The window holds no state of the check: `image/motion_presenter.py` tells it what to show and hears its signals. Size and fold are remembered.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QGuiApplication, QHideEvent, QShowEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from lspr_ui import get_active_theme

from ..analysis.check_report import format_cell, to_csv, to_json, to_text
from ..analysis.motion_store import FULL, QUICK
from ..selection.image_motion_module import MotionView
from .ui_state import UiStateStore

logger = logging.getLogger(__name__)

DEFAULT_SIZE = (760, 640)
MIN_SIZE = (520, 420)
_X_COLOR, _Y_COLOR = "#38bdf8", "#f472b6"
_EVENT_HEADERS = ("What", "Cubes", "Wavelength", "Size (px)")
QUICK_TIP = "Measure one wavelength (the one of the image on screen) in every cube: drift and jumps between cubes."
FULL_TIP = "Measure every wavelength of every cube: also finds a single frame disturbed in the middle of a cube. Takes much longer."
EMPTY_TEXT = "No motion result yet. Quick check reads one wavelength of every cube; Full check reads every frame."
REFERENCE_TIP = "Every frame is compared with the same wavelength of this cube. Normally the cube the ROIs and the chromatic correction were set on."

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
    reference_chosen = pyqtSignal(int)
    frame_requested = pyqtSignal(int, object)  # cube, wavelength (None: keep the one on screen)
    _saved = pyqtSignal(str, str)  # (path, error text or "") - from the writing thread

    def __init__(self, *, size_key: str, table_key: str, ui_state: UiStateStore | None = None, choose_path: PathChooser = _ask_save_path,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Image motion")
        self.setModal(False)
        self._store, self._size_key, self._table_key = ui_state, size_key, table_key
        self._choose_path = choose_path
        self._view: MotionView | None = None
        self._running = False
        self._stale = ""
        self._failure: str | None = None
        self._progress = ""

        self.reference_box = QSpinBox(self)
        self.reference_box.setToolTip(REFERENCE_TIP)
        self.reference_box.setKeyboardTracking(False)
        self.reference_note = QLabel("", self)
        self.quick_button = QPushButton("Quick check", self)
        self.quick_button.setToolTip(QUICK_TIP)
        self.full_button = QPushButton("Full check", self)
        self.full_button.setToolTip(FULL_TIP)
        self.stop_button = QPushButton("Stop", self)
        self.stop_button.hide()
        self.show_quick = QPushButton("Quick result", self)
        self.show_full = QPushButton("Full result", self)
        for button in (self.show_quick, self.show_full):
            button.setCheckable(True)
        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)

        self.plot = pg.PlotWidget(self)
        self.plot.setLabel("left", "Shift", units="px")
        self.plot.setLabel("bottom", "Cube")
        self.plot.getPlotItem().getAxis("left").enableAutoSIPrefix(False)
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.legend = self.plot.addLegend(offset=(10, 10))
        self.curve_x = self.plot.plot(name="x (right +)", pen=pg.mkPen(_X_COLOR, width=0), connect="finite")
        self.curve_y = self.plot.plot(name="y (down +)", pen=pg.mkPen(_Y_COLOR, width=0), connect="finite")
        self.marks = pg.ScatterPlotItem(size=8, symbol="o", pen=pg.mkPen(None))
        self.plot.addItem(self.marks)
        self.cursor = pg.InfiniteLine(angle=90, movable=False)
        self.cursor.hide()
        self.plot.addItem(self.cursor, ignoreBounds=True)

        self.events = QTableWidget(self)
        self.events.setColumnCount(len(_EVENT_HEADERS))
        self.events.setHorizontalHeaderLabels(list(_EVENT_HEADERS))
        self.events.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.events.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.events.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.events.verticalHeader().setVisible(False)
        self.events.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.events.horizontalHeader().setStretchLastSection(True)
        self.events.setToolTip("Click an event to show its frame in the image.")
        self.table_button = QToolButton(self)
        self.table_button.setCheckable(True)
        self.table_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.table_button.setAutoRaise(True)
        self.table = QTableWidget(self)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.copy_button = QPushButton("Copy", self)
        self.copy_button.setToolTip("Copy the report (findings and the table per step) to the clipboard as text.")
        self.save_button = QPushButton("Save report…", self)
        self.close_button = QPushButton("Close", self)

        top = QHBoxLayout()
        top.addWidget(QLabel("Reference cube", self))
        top.addWidget(self.reference_box)
        top.addWidget(self.reference_note, 1)
        for button in (self.quick_button, self.full_button, self.stop_button, self.show_quick, self.show_full):
            button.setAutoDefault(False)
            top.addWidget(button)
        bottom = QHBoxLayout()
        bottom.addWidget(self.copy_button)
        bottom.addWidget(self.save_button)
        bottom.addStretch(1)
        bottom.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)
        layout.addLayout(top)
        layout.addWidget(self.status_label)
        layout.addWidget(self.plot, 3)
        layout.addWidget(self.events, 2)
        layout.addWidget(self.table_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.table, 1)
        layout.addLayout(bottom)

        self._copied_timer = QTimer(self)
        self._copied_timer.setSingleShot(True)
        self._copied_timer.timeout.connect(lambda: self.copy_button.setText("Copy"))
        self.quick_button.clicked.connect(lambda _checked=False: self.run_requested.emit(QUICK))
        self.full_button.clicked.connect(lambda _checked=False: self.run_requested.emit(FULL))
        self.stop_button.clicked.connect(lambda _checked=False: self.cancel_requested.emit())
        self.show_quick.clicked.connect(lambda _checked=False: self.depth_chosen.emit(QUICK))
        self.show_full.clicked.connect(lambda _checked=False: self.depth_chosen.emit(FULL))
        self.reference_box.valueChanged.connect(self.reference_chosen)
        self.events.cellClicked.connect(self._on_event_clicked)
        self.plot.scene().sigMouseClicked.connect(self._on_plot_clicked)
        self.table_button.toggled.connect(self._on_fold_toggled)
        self.copy_button.clicked.connect(self._copy)
        self.save_button.clicked.connect(self._save)
        self.close_button.clicked.connect(self.close)
        self._saved.connect(self._on_saved)
        self.resize(*self._saved_size())
        self.table_button.setChecked(self._store is not None and self._store.get(self._table_key) is True)
        self.refresh_theme()
        self.set_state(view=None, running=False, stale="", failure=None, depths=())

    # -- what to show ---------------------------------------------------------------------------------------------------------

    def set_reference(self, cube: int | None, why: str, cubes: tuple[int, ...]) -> None:
        self.reference_box.blockSignals(True)
        self.reference_box.setEnabled(cube is not None)
        if cube is not None and cubes:
            self.reference_box.setRange(min(cubes), max(cubes))
            self.reference_box.setValue(cube)
        self.reference_box.blockSignals(False)
        self.reference_note.setText(f"({why})" if why else "")

    def set_state(self, *, view: MotionView | None, running: bool, stale: str, failure: str | None, depths: tuple[str, ...]) -> None:
        """Show ``view`` (None: no result). ``stale``: why it no longer fits (empty: it does). ``depths``: the checks there is a result of."""
        changed = view is not self._view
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
        self._render_status()

    def set_progress(self, fraction: float, message: str) -> None:
        self._progress = f"{message} ({round(100 * fraction)} %)" if fraction >= 0 else message
        self._render_status()

    def set_current_cube(self, cube: int) -> None:
        """Mark the cube of the image on screen in the plot."""
        self.cursor.setPos(float(cube))
        self.cursor.setVisible(self._view is not None)

    def view(self) -> MotionView | None:
        return self._view

    def status_text(self) -> str:
        return self.status_label.text()

    # -- drawing --------------------------------------------------------------------------------------------------------------

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        self.plot.setBackground(theme.toolbar_bg)
        for name in ("left", "bottom"):
            axis = self.plot.getPlotItem().getAxis(name)
            axis.setPen(pg.mkPen(theme.text_dim))
            axis.setTextPen(pg.mkPen(theme.text_dim))
        self.cursor.setPen(pg.mkPen(theme.text_dim, style=Qt.PenStyle.DashLine))
        self._draw()
        self._render_status()

    def _draw(self) -> None:
        view = self._view
        if view is None:
            self.curve_x.setData([], [])
            self.curve_y.setData([], [])
            self.marks.setData([], [])
            self.cursor.hide()
        else:
            series = view.series
            cubes = series.cubes.astype(float)
            self.curve_x.setData(cubes, series.shift_px[:, 0])
            self.curve_y.setData(cubes, series.shift_px[:, 1])
            concerned = {c for e in view.events for c in range(e.first_cube, e.last_cube + 1)}
            marked = np.array([bool(f) or int(c) in concerned for c, f in zip(series.cubes, series.flagged)], dtype=bool)
            at_y = np.where(np.isfinite(series.shift_px[:, 1]), series.shift_px[:, 1], 0.0)  # a cube that could not be measured: on the zero line
            self.marks.setData(cubes[marked], at_y[marked], brush=pg.mkBrush(get_active_theme().accent_gold))
        self._fill_events()
        self._fill_table()

    def _fill_events(self) -> None:
        events = () if self._view is None else self._view.events
        self.events.setRowCount(len(events))
        for row, event in enumerate(events):
            cubes = str(event.first_cube) if event.first_cube == event.last_cube else f"{event.first_cube}-{event.last_cube}"
            wavelength = "" if event.wavelength_nm is None else f"{event.wavelength_nm:g} nm" if event.wavelengths == 1 else f"{event.wavelengths} wavelengths"
            size = "" if math.isnan(event.size_px) else f"{event.size_px:.2f}"
            for column, text in enumerate((event.kind.capitalize(), cubes, wavelength, size)):
                item = QTableWidgetItem(text)
                item.setToolTip(event.text)
                self.events.setItem(row, column, item)

    def _fill_table(self) -> None:
        table = None if self._view is None else self._view.report.table
        self.table_button.setVisible(table is not None)
        self.table.clear()
        if table is None:
            self.table.setRowCount(0)
            self.table.setColumnCount(0)
        else:
            self.table_button.setText(table.title)
            self.table.setColumnCount(len(table.headers))
            self.table.setHorizontalHeaderLabels(list(table.headers))
            self.table.setRowCount(len(table.rows))
            for r, row in enumerate(table.rows):
                for c, cell in enumerate(row):
                    self.table.setItem(r, c, QTableWidgetItem(format_cell(cell)))
        self._apply_fold()

    def _render_status(self) -> None:
        theme = get_active_theme()
        view = self._view
        if self._running:
            text, colour = self._progress or "Running…", theme.accent_blue
        elif self._failure is not None:
            text, colour = f"The motion check failed: {self._failure}", theme.accent_red
        elif view is None:
            text, colour = EMPTY_TEXT, theme.text_dim
        elif self._stale:
            text, colour = f"Out of date: {self._stale}. Run the check again.", theme.accent_gold
        else:
            text, colour = f"{view.report.summary}\n{view.report.subtitle}", theme.text_dim
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {colour};")

    def _apply_fold(self) -> None:
        unfolded = self.table_button.isChecked()
        self.table_button.setArrowType(Qt.ArrowType.DownArrow if unfolded else Qt.ArrowType.RightArrow)
        self.table.setVisible(unfolded and self._view is not None and self._view.report.table is not None)

    def _on_fold_toggled(self, unfolded: bool) -> None:
        self._apply_fold()
        if self._store is not None:
            self._store.set(self._table_key, bool(unfolded))

    # -- going to a frame -------------------------------------------------------------------------------------------------------

    def _on_event_clicked(self, row: int, _column: int = 0) -> None:
        if self._view is not None and 0 <= row < len(self._view.events):
            event = self._view.events[row]
            self.frame_requested.emit(event.first_cube, event.wavelength_nm)

    def _on_plot_clicked(self, click) -> None:
        if self._view is None or click.button() != Qt.MouseButton.LeftButton:
            return
        at = self.plot.getPlotItem().vb.mapSceneToView(click.scenePos()).x()
        self.go_to_nearest(at)

    def go_to_nearest(self, cube_at: float) -> None:
        if self._view is not None and self._view.series.cubes.size:
            cubes = self._view.series.cubes
            self.frame_requested.emit(int(cubes[int(np.argmin(np.abs(cubes - cube_at)))]), None)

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
