"""The column plot's wiring (2026-12-03): the table's toolbar button opens `ColumnPlotWindow`, and the window follows the column selection, the ROI selection and the numbers.

Changes are gathered for ~150 ms and then read once. A closed window does no work; during a ROI drag it waits for the drag's end (as the table does). A click in the plot is
a ROI selection through `SelectionModule`, the same one the table and the image make (and it is refused with their message while the selection is locked).
"""

from __future__ import annotations

from PyQt6.QtCore import QObject, QTimer
from PyQt6.QtWidgets import QWidget

from ...selection.module import SelectionModule
from ...selection.plot_axes_module import PlotAxesModule
from ...selection.plot_line_order_module import PlotLineOrderModule
from ...selection.step_table_module import StepTableModule
from ..ui_state import UiStateStore
from .column_plot_data import collect
from .column_plot_window import ColumnPlotWindow
from .panel import RoiTablePanel

REFRESH_COALESCE_MS = 150


class ColumnPlotLink(QObject):
    def __init__(self, window: ColumnPlotWindow, panel: RoiTablePanel, selection: SelectionModule, steps: StepTableModule | None) -> None:
        super().__init__(window)
        self.window = window
        self._source = panel.column_plot_source
        self._selection = selection
        self._steps = steps
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(REFRESH_COALESCE_MS)
        self._timer.timeout.connect(self.update_now)

        button = self._source.button
        button.toggled.connect(self._button_toggled)
        window.closed.connect(lambda: button.setChecked(False))
        window.shown.connect(self.update_now)
        window.rows_mode_changed.connect(self.update_now)
        window.rows_clicked.connect(self._select)
        window.calculate_requested.connect(self._calculate)
        self._source.changed.connect(self.schedule)
        selection.roi_selection_changed.connect(self.schedule)
        if steps is not None:
            steps.numbers_changed.connect(self._source.numbers_changed)
            steps.columns_changed.connect(self.schedule)
            steps.state_changed.connect(self.schedule)  # calculating, or the scan changed: what "out of date" and "Calculate" say

    def _button_toggled(self, on: bool) -> None:
        if on:
            self.window.show()
            self.window.raise_()
            self.window.activateWindow()
        else:
            self.window.close()

    def schedule(self, *_args: object) -> None:
        if self.window.isVisible():
            self._timer.start()

    def update_now(self) -> None:
        self._timer.stop()
        if not self.window.isVisible():
            return
        read = self._source.read()
        if read is None:  # a drag is running: look again; the table's own catch-up at its end reports too
            self._timer.start()
            return
        model, keys = read
        table = collect(model, self._steps, keys, self._selection.selected_roi_ids(), self.window.rows_mode())
        self.window.set_table(table, has_columns=bool(keys))

    def _select(self, roi_ids, toggle: bool) -> None:
        """A click on a point or bar: select its ROIs. With Ctrl: add them, or take them out when all of them are selected already."""
        clicked = {int(i) for i in roi_ids}
        if toggle:
            now = set(self._selection.selected_roi_ids())
            clicked = now - clicked if clicked <= now else now | clicked
        self._selection.set_roi_selection(clicked)

    def _calculate(self) -> None:
        table = self.window.table()
        if self._steps is not None and table.needs_calculation():
            self._steps.recalculate(table.needs_rois, table.needs_groups)


def wire_column_plot(
    parent: QWidget, panel: RoiTablePanel, selection: SelectionModule, steps: StepTableModule | None, line_order: PlotLineOrderModule | None,
    plot_axes: PlotAxesModule | None, ui_state: UiStateStore, export_context: tuple,
) -> ColumnPlotWindow:
    """Make the window (a child of `parent`, so it closes with the app), give it its remembered state and export folder, and link it to the table."""
    window = ColumnPlotWindow(parent, line_order=line_order, plot_axes=plot_axes)
    window.restore_ui_state(ui_state)
    window.set_export_context(*export_context)
    window.link = ColumnPlotLink(window, panel, selection, steps)
    return window
