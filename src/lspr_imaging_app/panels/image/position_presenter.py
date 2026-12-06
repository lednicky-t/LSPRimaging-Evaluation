"""``PositionPresenter``: connects the position module, the Corrections tab's "Position" button and the position window (2026-11-07; rebuilt 2026-12-05).

The module (`selection/position_check_module.py`) measures; the group (`position_group.py`) has the button and its right-click menu; the window
(`panels/position_window.py`) shows a result and goes to its frames. This object carries what one tells the others and owns the `PanelTask` that puts
a long measurement in the status bar. The app builds one (`app_rewrite._wire_position_check`).

**A click on Position** starts a quick check at the wavelength of the image on screen; the right-click menu has the quick and the full check and
**Show position results**. While it runs the button is a Stop. When it ends, one sentence goes to the status bar; the window opens on its own only when
there is something over the limits, and otherwise stays as it is. The window's axis units are the app's (Cube / Time, px / µm): this object reads them
for the window and carries its double-clicks on an axis label back to them. The plan bar on the window's plots is the Sensorgram's (``plan_bar_on``),
drawn again when its settings, the experiment steps or their refractive indices change.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np

from PyQt6.QtCore import QObject

from ...analysis.step_diagnostics import WARN
from ...image_tools.geometry.module import GeometryModule
from ...selection.cube_display_module import MODE_CUBE, MODE_TIME, CubeDisplayModule
from ...selection.experiment_plan_module import ExperimentPlanModule
from ...selection.position_check_module import PositionCheckModule
from ...selection.module import SelectionModule
from ..position_plan_bar import StepStrip
from ..position_plot_units import PlotUnits
from ..position_window import PositionWindow
from ..panel_task import PanelTask
from .position_group import PositionGroup

TASK_ID = "checks.position"


class PositionPresenter(QObject):
    def __init__(
        self, module: PositionCheckModule, tab: PositionGroup, window: PositionWindow, selection: SelectionModule,
        cubes: Callable[[], tuple[int, ...]], cube_seconds: Callable[[int], float | None], cube_display: CubeDisplayModule,
        geometry: GeometryModule, plan: ExperimentPlanModule, plan_bar_on: Callable, parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._module = module
        self._tab = tab
        self._window = window
        self._selection = selection
        self._cubes = cubes
        self._cube_seconds = cube_seconds
        self._cube_display = cube_display
        self._geometry = geometry
        self._plan_bar_on = plan_bar_on  # (cubes, x of each) -> (bars, settings): `SensorgramPanel.plan_bar_on`
        self.task = PanelTask(TASK_ID, "Position check", self)
        tab.position_requested.connect(self._run)
        tab.position_stop_requested.connect(module.cancel)
        tab.position_show_requested.connect(self.open)
        window.run_requested.connect(self._run)
        window.cancel_requested.connect(module.cancel)
        window.x_unit_toggle_requested.connect(self._toggle_x_unit)
        window.y_unit_toggle_requested.connect(self._toggle_y_unit)
        cube_display.mode_changed.connect(self.refresh)
        geometry.cosmetic_changed.connect(self.refresh)
        plan.steps_changed.connect(lambda _reason: self.refresh())
        plan.ri_changed.connect(self.refresh)
        window.frame_requested.connect(self._go_to)
        selection.cube_changed.connect(window.set_current_cube)
        module.state_changed.connect(self.refresh)
        module.notice.connect(tab.announce)
        module.started.connect(self.task.begin)
        module.progress.connect(self.task.update)
        module.progress.connect(window.set_progress)
        module.finished.connect(self.task.end)
        module.finished.connect(self._on_finished)
        self.refresh()

    def window(self) -> PositionWindow:
        return self._window

    def cancel(self) -> None:
        """Stop the measurement (the status bar's Cancel)."""
        self._module.cancel()

    def open(self) -> None:
        """Show the window, with the session's saved result if nothing is in memory yet."""
        if self._module.view() is None:
            self._module.load_saved()
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()
        self.refresh()

    def _run(self) -> None:
        self._module.run()

    def _go_to(self, cube: int, wavelength: object) -> None:
        if cube not in self._cubes():
            return
        self._selection.set_cube(cube)
        if wavelength is not None:
            self._selection.set_wavelength(float(wavelength))

    def _on_finished(self, outcome: str, message: str) -> None:
        if outcome == "failed":
            self._tab.announce(f"Position check failed: {message}")
        elif outcome == "cancelled":
            self._tab.announce("Position check: stopped.")
        else:
            report = self._module.report()
            if report is None:
                return
            self._tab.announce(report.summary)
            if any(finding.level == WARN for finding in report.findings):  # something moves: worth a window
                self.open()

    def refresh(self) -> None:
        self._tab.set_position_running(self._module.is_running())
        if not self._window.isVisible():
            return
        reference = self._module.reference_cube()
        self._window.set_reference(None if reference is None else reference[0], "" if reference is None else reference[1])
        units = self._plot_units()
        self._window.set_units(units)
        self._window.set_step_strip(self._step_strip(units))
        self._window.set_state(
            view=self._module.view(), running=self._module.is_running(), stale=self._module.stale_reason(), failure=self._module.failure(),
        )
        self._window.set_current_cube(self._selection.current_cube())

    # -- the plot's units: the app's own Cube / Time and px / um choices -------------------------------------------------------

    def _in_um(self) -> bool:
        return self._geometry.settings().display_units == "um" and self._geometry.can_display_micrometers()

    def _plot_units(self) -> PlotUnits:
        seconds = None
        if self._cube_display.effective_mode() == MODE_TIME:
            found = ((cube, self._cube_seconds(cube)) for cube in self._cubes())
            seconds = {cube: s for cube, s in found if s is not None}
        settings = self._geometry.settings()
        um = (float(settings.microns_per_pixel_x), float(settings.microns_per_pixel_y)) if self._in_um() else None
        return PlotUnits(seconds, um)

    def _step_strip(self, units: PlotUnits) -> StepStrip:
        cubes = np.array(self._cubes(), dtype=int)
        return StepStrip(*self._plan_bar_on(cubes, units.x_of(cubes)))

    def _toggle_x_unit(self) -> None:
        if self._cube_display.effective_mode() == MODE_TIME:
            self._cube_display.set_mode(MODE_CUBE)
        elif self._cube_display.time_available():
            self._cube_display.set_mode(MODE_TIME)
        else:
            self._tab.announce("This dataset has no frame times: the axis stays in cube numbers.")

    def _toggle_y_unit(self) -> None:
        if self._geometry.can_display_micrometers():
            self._geometry.set_display_units("px" if self._in_um() else "um")
        else:
            self._tab.announce("Micrometers need a calibration (Image tools > Measure).")
