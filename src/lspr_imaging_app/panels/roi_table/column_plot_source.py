"""What the column plot reads from the ROI / Groups table (2026-12-03), and the table toolbar's button that opens it. A helper object of `RoiTablePanel`
(the panel is at its size budget).

The table keeps no rows up to date while its dock is hidden or a ROI is dragged. `read` makes it catch up first when something changed meanwhile, so the plot never draws an
old table next to new numbers; during a drag it gives nothing (the plot waits, as the table does).
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import QToolButton, QWidget

from ..icon_button_style import style_general_icon_button
from ..visibility_gate import HiddenPanelGate
from .column_keys import ColumnKey
from .model import RoiTreeModel
from .step_controls import StepColumnControls
from .view import RoiTreeView

BUTTON_TIP = (
    "Plot the selected columns: a window with points / lines or a histogram of the columns selected in this table (click their headers; Ctrl or Shift for several). "
    "It follows the column and ROI selection."
)


class ColumnPlotSource(QObject):
    changed = pyqtSignal()
    """The rows, their order, the numbers or the selected columns may have changed."""

    def __init__(
        self, parent: QWidget, model: RoiTreeModel, tree: RoiTreeView, gate: HiddenPanelGate, step_controls: StepColumnControls, catch_up: Callable[[], None]
    ) -> None:
        super().__init__(parent)
        self.model = model
        self._tree = tree
        self._gate = gate
        self._step_controls = step_controls
        self._catch_up = catch_up  # the panel's rebuild-now
        self._stale = True  # nothing was built, or something changed that the table has not taken in
        self._reading = False
        self.button = QToolButton(parent)
        self.button.setObjectName("roi_table_column_plot")
        self.button.setProperty("icon_name", "chart-histogram")  # the panel's theme loop draws it, like its other buttons
        self.button.setCheckable(True)
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button.setToolTip(BUTTON_TIP)
        style_general_icon_button(self.button)
        for signal in (model.modelReset, model.dataChanged, model.layoutChanged, tree.column_selection.changed, tree.column_selection.shown_changed):
            signal.connect(self._emit)

    def _emit(self, *_args: object) -> None:
        if not self._reading:  # what `read` itself brings up to date is being read now
            self.changed.emit()

    def mark_stale(self) -> None:
        """The panel was asked to refresh (it may be waiting: hidden, dragged, or its short delay)."""
        self._stale = True
        self._emit()

    def mark_fresh(self) -> None:
        """The panel rebuilt."""
        self._stale = False

    def numbers_changed(self) -> None:
        """The step numbers changed. A table that is hidden does not re-sort by them until it catches up."""
        if not self._gate.visible:
            self._stale = True
        self._emit()

    def read(self) -> tuple[RoiTreeModel, tuple[ColumnKey, ...]] | None:
        """The table brought up to date and the selected columns, left to right; None while a ROI (or a plan boundary) is being dragged."""
        if self._gate.held:
            return None
        self._reading = True
        try:
            self._step_controls.apply_pending_columns()
            if self._stale:
                self._catch_up()
        finally:
            self._reading = False
        return self.model, self._tree.column_selection.selected_keys()
