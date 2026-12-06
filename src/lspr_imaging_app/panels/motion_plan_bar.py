"""The Sensorgram's plan bar on the plots of the image-motion window (2026-12-06): which solution ran when, looking as it does on the Sensorgram.

`StepStrip` is what the Sensorgram hands over (`SensorgramPanel.plan_bar_on`: its steps on this window's x axis, and its display settings, so shown /
hidden, top / bottom, height, opacity, text and RI follow it). `PlotStepBar` draws one copy in one plot with the Sensorgram's own item, **locked**:
steps are selected and edited on the Sensorgram, so here a click on the bar is a click in the plot (it goes to that cube). Hovering a step gives its
text. Display only: nothing here changes a number.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QObject, QPointF
from PyQt6.QtGui import QFontMetricsF

from lspr_ui import get_active_theme

from ..plan.bar_model import ALIGN_DATA, POSITION_TOP, PlanBarSettings, PlanBarStep, label_headroom_px, reserved_range, section_levels_per_step
from .sensorgram.plan_bar import PlanBarItem


@dataclass(frozen=True)
class StepStrip:
    steps: tuple[PlanBarStep, ...] = ()
    settings: PlanBarSettings = PlanBarSettings()


class PlotStepBar(QObject):
    def __init__(self, plot: pg.PlotWidget) -> None:
        super().__init__(plot)
        self._view_box = plot.getPlotItem().vb
        self.item = PlanBarItem()
        self.item.set_locked(True)
        self._view_box.addItem(self.item, ignoreBounds=True)
        plot.scene().sigMouseMoved.connect(self._on_mouse_moved)
        self.refresh_theme()

    def show(self, strip: StepStrip, lines: Sequence[tuple[np.ndarray, np.ndarray]]) -> None:
        """Draw ``strip``. ``lines``: (x, y) of what this plot draws, which the Data text mode places the names by."""
        steps = strip.steps
        if strip.settings.text_align == ALIGN_DATA:
            levels = section_levels_per_step(lines, [(s.x_start, s.x_end) for s in steps])
            steps = tuple(replace(step, levels=found) for step, found in zip(steps, levels))
        self.item.set_plan(steps, strip.settings)

    def y_range(self, low: float, high: float) -> tuple[float, float]:
        """The y range that shows the data from ``low`` to ``high`` clear of the bar (and of its names in the Data text mode), as the Sensorgram ranges."""
        height = float(self._view_box.height())
        if not self.item.is_shown():
            return low, high
        settings = self.item.settings()
        text_height = QFontMetricsF(self.item.font()).height()
        top = bottom = 0.0
        if not settings.is_full:  # a full-height bar sits behind the data and needs no room
            fraction = settings.height_fraction if height <= 0.0 else min(settings.strip_height_px(height, text_height) / height, 0.8)
            top, bottom = (fraction, 0.0) if settings.position == POSITION_TOP else (0.0, fraction)
        if settings.text_align == ALIGN_DATA and height > 0.0:
            above, below = label_headroom_px(settings, text_height)
            top, bottom = top + above / height, bottom + below / height
        return reserved_range(low, high, top, bottom)

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        self.item.set_theme(theme.text_primary, theme.toolbar_bg, theme.accent_blue)

    def _on_mouse_moved(self, scene_pos: QPointF) -> None:
        step = None
        if self.item.is_shown() and self._view_box.sceneBoundingRect().contains(scene_pos):
            step = self.item.step_at_local(self.item.mapFromScene(scene_pos))
        self.item.setToolTip("" if step is None else step.tooltip)
