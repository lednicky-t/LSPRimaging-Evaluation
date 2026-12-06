"""What the position window's plots share (2026-12-05): the units of their axes, the x / y colours and the hit test of an axis label.

A position result is always cube numbers and pixels. `PlotUnits` only says how the window shows them: the app's own Cube / Time and px / µm choices.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QPointF

from lspr_ui import get_active_theme

X_COLOR, Y_COLOR = "#38bdf8", "#f472b6"
R_COLOR = "#a3e635"  # the total shift r = sqrt(x^2 + y^2) (2026-12-06): neither x nor y, nor the gold of limits and marks
X_AXIS_TIP = "Double-click the label to switch between cube number and time (for the whole app)."
Y_AXIS_TIP = "Double-click the label to switch between pixels and micrometers (for the whole app)."
LIMIT_LABEL_OPTS = {"position": 0.98, "anchors": [(1, 1), (1, 1)]}  # a limit line's label: right-aligned just above it, ends inside the plot (2026-12-06)
_LABEL_HIT_MARGIN = 4.0  # pixels around an axis label that still count as a double-click on it


@dataclass(frozen=True)
class PlotUnits:
    cube_seconds: Mapping[int, float] | None = None  # cube -> its start time; None: the x axis is the cube number
    um_per_px: tuple[float, float] | None = None  # (x, y) calibration; None: lengths in pixels

    @property
    def x_label(self) -> str:
        return "Cube (#)" if self.cube_seconds is None else "Time (s)"

    @property
    def length_unit(self) -> str:
        return "px" if self.um_per_px is None else "µm"

    @property
    def xy_scale(self) -> tuple[float, float]:
        """What an x and a y length in pixels are multiplied by."""
        return (1.0, 1.0) if self.um_per_px is None else self.um_per_px

    @property
    def length_scale(self) -> float:
        """For a distance that has no direction: the mean of the two."""
        return float(np.mean(self.xy_scale))

    def x_of(self, cubes: np.ndarray) -> np.ndarray:
        """Where each cube stands on the x axis; NaN for a cube without a time while the axis is in time."""
        if self.cube_seconds is None:
            return np.asarray(cubes, dtype=float)
        return np.array([self.cube_seconds.get(int(c), np.nan) for c in cubes], dtype=float)

    def span(self, first_cube: int, last_cube: int) -> tuple[float, float] | None:
        """The stretch of the x axis the cubes ``first_cube`` .. ``last_cube`` cover, as the plan bar places a step: from the first one's start to
        the start of the cube after the last. In cube numbers a cube starts at its number; in time the usual cube length is taken where there is no
        cube after. None for a cube without a time."""
        if self.cube_seconds is None:
            return float(first_cube), float(last_cube + 1)
        start, end = self.cube_seconds.get(first_cube), self.cube_seconds.get(last_cube)
        if start is None or end is None:
            return None
        after = self.cube_seconds.get(last_cube + 1)
        if after is None:
            known = np.diff(np.sort(np.array(list(self.cube_seconds.values()), dtype=float)))
            after = end + (float(np.median(known)) if known.size else 1.0)
        return float(start), float(after)


def style_axes(plot: pg.PlotWidget) -> None:
    """The look and the tool tips of a position plot's two axes, in the active theme."""
    theme = get_active_theme()
    plot.setBackground(theme.toolbar_bg)
    for name, tip in (("left", Y_AXIS_TIP), ("bottom", X_AXIS_TIP)):
        axis = plot.getPlotItem().getAxis(name)
        axis.enableAutoSIPrefix(False)
        axis.setToolTip(tip)
        axis.setPen(pg.mkPen(theme.text_dim))
        axis.setTextPen(pg.mkPen(theme.text_dim))


def on_axis_label(plot: pg.PlotWidget, name: str, scene_pos: QPointF) -> bool:
    label = plot.getPlotItem().getAxis(name).label
    if not label.isVisible():
        return False
    return label.sceneBoundingRect().adjusted(-_LABEL_HIT_MARGIN, -_LABEL_HIT_MARGIN, _LABEL_HIT_MARGIN, _LABEL_HIT_MARGIN).contains(scene_pos)
