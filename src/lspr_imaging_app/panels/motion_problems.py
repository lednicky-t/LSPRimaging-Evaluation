"""The "Problems found" table of the image-motion window (2026-12-05, in place of the terse events table): what went wrong, where, how far, in words.

Columns: Problem | Cubes (or Time) | Frames affected | Moved by. A click on a row asks for its first frame. With a result and nothing wrong, one
sentence says so instead of an empty table. The events and their limits are `analysis/motion_summary.py`'s; this only words them. Display only.
"""

from __future__ import annotations

import math

import numpy as np
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QAbstractItemView, QHeaderView, QLabel, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from ..analysis.motion_summary import BACK, BACK_WITHIN_CUBES, FRAME, JUMP, JUMP_PX, MotionEvent
from ..image_tools.motion import engine
from ..selection.image_motion_module import MotionView
from .motion_plot_units import PlotUnits

TITLE = "Problems found (click one to see the frame)"
NONE_TEXT = "No problems found: no jumps, no frame out of place, no blurred or poorly matching frames."
PROBLEMS = {  # kind -> (what the table says, what it means)
    JUMP: ("Image jumped and stayed", f"Moved more than {JUMP_PX} px from one cube to the next and did not return within {BACK_WITHIN_CUBES} cubes."),
    BACK: ("Image moved, then returned", f"Moved more than {JUMP_PX} px and came back within {BACK_WITHIN_CUBES} cubes."),
    FRAME: ("One frame out of place", f"One wavelength's frame is more than {JUMP_PX} px away from the rest of its cube."),
    engine.BLURRED: ("Frames less sharp", "Blurrier than usual for that wavelength: focus, or movement during the exposure."),
    engine.POOR_MATCH: ("Frames match the reference poorly", "The frame does not look like the reference frame even at the best shift."),
    engine.DISAGREE: ("Parts of the image moved differently", "The measuring patches do not agree: something changed in part of the image."),
    engine.NOT_MEASURED: ("Frames could not be measured", "Too few usable patches were found."),
}


def _frames(event: MotionEvent) -> str:
    if event.kind in (JUMP, BACK):
        return "whole cube" if event.first_cube == event.last_cube else "whole cubes"
    if event.wavelengths == 1 and event.wavelength_nm is not None:
        return f"{event.wavelength_nm:g} nm"
    return f"{event.wavelengths} wavelengths"


def _where(event: MotionEvent, units: PlotUnits) -> str:
    first, last = float(event.first_cube), float(event.last_cube)
    if units.cube_seconds is not None:
        first, last = units.x_of(np.array([event.first_cube, event.last_cube]))
    if not (math.isfinite(first) and math.isfinite(last)):
        return f"cube {event.first_cube}"  # no time for it: say which cube
    return f"{first:.0f}" if event.first_cube == event.last_cube else f"{first:.0f}-{last:.0f}"


class MotionProblems(QWidget):
    frame_requested = pyqtSignal(int, object)  # cube, wavelength (None: keep the one on screen)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._events: tuple[MotionEvent, ...] = ()
        self.title = QLabel(TITLE, self)
        self.title.setWordWrap(True)
        self.table = QTableWidget(self)
        self.table.setColumnCount(4)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.cellClicked.connect(self._on_clicked)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.title)
        layout.addWidget(self.table, 1)
        layout.addStretch(0)
        self.set_view(None, PlotUnits())

    def set_view(self, view: MotionView | None, units: PlotUnits) -> None:
        self._events = () if view is None else view.events
        self.title.setText(TITLE if self._events else "" if view is None else NONE_TEXT)
        self.table.setVisible(bool(self._events))
        # without a table the sentence takes one line and the plot gets the room
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding if self._events else QSizePolicy.Policy.Maximum)
        self.table.setHorizontalHeaderLabels(
            ["Problem", "Cubes" if units.cube_seconds is None else "Time (s)", "Frames affected", f"Moved by ({units.length_unit})"]
        )
        self.table.setRowCount(len(self._events))
        for row, event in enumerate(self._events):
            problem, meaning = PROBLEMS.get(event.kind, (event.kind.capitalize(), ""))
            moved = "–" if math.isnan(event.size_px) else f"{event.size_px * units.length_scale:.2f}"
            tip = f"{meaning}\n{event.text}" if meaning else event.text
            for column, text in enumerate((problem, _where(event, units), _frames(event), moved)):
                item = QTableWidgetItem(text)
                item.setToolTip(tip)
                self.table.setItem(row, column, item)

    def _on_clicked(self, row: int, _column: int = 0) -> None:
        if 0 <= row < len(self._events):
            event = self._events[row]
            self.frame_requested.emit(event.first_cube, event.wavelength_nm)
