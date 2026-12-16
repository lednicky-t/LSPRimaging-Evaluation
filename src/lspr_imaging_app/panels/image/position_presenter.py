"""``PositionPresenter``: connects the position module, the Corrections tab's "Position" button and the position window (2026-11-07; rebuilt 2026-12-05).

The module (`selection/position_check_module.py`) measures; the group (`position_group.py`) has the button and its right-click menu; the window
(`panels/position_window.py`) shows a result and goes to its frames. This object carries what one tells the others and owns the `PanelTask` that puts
a long measurement in the status bar. The app builds one (`app_rewrite._wire_position_check`).

**A click on Position** (or the window's Run) starts a check at the group's density, one frame in every N; the right-click menu has the density, with
the line under it worked out here (`density_info`: frames, time between measured frames, estimated run time), the Run and **Show position results**. While it runs the button is a Stop. When it ends, one sentence goes to the status bar; the window opens on its own only when
there is something over the limits, and otherwise stays as it is. The window's axis units are the app's (Cube / Time, px / µm): this object reads them
for the window and carries its double-clicks on an axis label back to them. The plan bar on the window's plots is the Sensorgram's (``plan_bar_on``),
drawn again when its settings, the experiment steps or their refractive indices change.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np

from PyQt6.QtCore import QObject

from ...analysis.step_diagnostics import WARN
from ...image_tools.corrections.module import CorrectionsModule
from ...image_tools.geometry.module import GeometryModule
from ...selection.cube_display_module import MODE_CUBE, MODE_TIME, CubeDisplayModule
from ...selection.experiment_plan_module import ExperimentPlanModule
from ...selection.position_check_module import PositionCheckModule
from ...selection.module import SelectionModule
from ...undo import undo_manager
from ..position_plan_bar import StepStrip
from ..position_plot_units import PlotUnits
from ..position_window import PositionWindow
from ..panel_task import PanelTask
from ...selection.position_effect_module import PositionEffectModule
from .position_effect_presenter import PositionEffectPresenter
from .position_group import PositionGroup

TASK_ID = "checks.position"


def _duration(seconds: float) -> str:
    """A short human duration: "0.8 s", "42 s", "6 min", "1 h 20 min"."""
    if seconds < 10:
        return f"{seconds:.1f} s"
    if seconds < 90:
        return f"{seconds:.0f} s"
    minutes = round(seconds / 60)
    if minutes < 90:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min"


class PositionPresenter(QObject):
    def __init__(
        self, module: PositionCheckModule, tab: PositionGroup, window: PositionWindow, selection: SelectionModule,
        cubes: Callable[[], tuple[int, ...]], cube_seconds: Callable[[int], float | None], cube_display: CubeDisplayModule,
        geometry: GeometryModule, plan: ExperimentPlanModule, plan_bar_on: Callable, parent: QObject | None = None,
        corrections: CorrectionsModule | None = None, effect: PositionEffectModule | None = None,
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
        self._corrections = corrections  # None: no position correction (tests that build the check alone)
        # Estimate effect (right-click Position): its own task in the status bar; None in tests that build the check alone
        self.effect = None if effect is None else PositionEffectPresenter(effect, tab, window.parentWidget(), self)
        if effect is not None:
            effect.finished.connect(lambda *_args: self._refresh_apply())
        self.task = PanelTask(TASK_ID, "Position check", self)
        tab.apply_toggled.connect(self._apply_toggled)
        tab.grid_changed.connect(self._grid_changed)
        if corrections is not None:
            corrections.transform_changed.connect(lambda _reason: self._refresh_apply())
        tab.position_requested.connect(self._run)
        tab.position_stop_requested.connect(module.cancel)
        tab.position_show_requested.connect(self.open)
        tab.set_density_info_source(self.density_info)
        window.run_requested.connect(self._run)
        window.cancel_requested.connect(module.cancel)
        window.x_unit_toggle_requested.connect(self._toggle_x_unit)
        window.y_unit_toggle_requested.connect(self._toggle_y_unit)
        cube_display.mode_changed.connect(self.refresh)
        geometry.display_changed.connect(self.refresh)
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
        self._module.run(self._tab.density())

    def density_info(self, every: int) -> tuple[int, str]:
        """(the largest N the dataset allows, one line on what one frame in every ``every`` measures) for the group's density pop-up."""
        maximum = self._module.max_every()
        sampling = self._module.sampling(every)
        if sampling.total == 0:
            return maximum, "Open a dataset to see what this measures."
        parts = [f"{len(sampling.frames):,} of {sampling.total:,} frames"]
        if sampling.gap_s is not None:
            parts.append(f"one every {_duration(sampling.gap_s)}")
        else:
            parts.append("no frame times: the gap is not known")
        parts.append(f"about {_duration(self._module.estimate_seconds(sampling))}")
        held = " (the most this dataset allows: every cube keeps one)" if every > maximum else ""
        return maximum, ", ".join(parts) + held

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
            if self._corrections is not None and self._corrections.position_enabled():
                self._apply_table(announce_failure=True)  # the correction follows the newest check (the moved cubes go out of date)
            if any(finding.level == WARN for finding in report.findings):  # something moves: worth a window
                self.open()

    # -- the position correction (the wand) -------------------------------------------------------------------------------------

    def _base_cube(self) -> int | None:
        """The cube the chromatic correction was fitted on (not moved by the position correction); None without a fitted chromatic correction."""
        chromatic = self._corrections.chromatic()
        return int(chromatic.settings().reference_spectral_cube_index) if chromatic.has_fitted_models else None

    def _apply_table(self, announce_failure: bool) -> bool:
        table, why = self._module.correction_table(self._base_cube(), self._tab.grid())
        if table is None:
            if announce_failure:
                self._tab.announce(f"Position correction: {why}")
            return False
        self._corrections.set_position_table(table)
        return True

    def _apply_toggled(self, on: bool) -> None:
        if self._corrections is None:
            return
        with undo_manager.step("Position correction on/off"):  # the table and the switch: one undo step (audit 2026-12-16 B8)
            if on and not self._apply_table(announce_failure=True):
                self._refresh_apply()  # the wand goes back off
                return
            self._corrections.set_position_enabled(on)
        if on:
            table = self._corrections.position_table()
            self._tab.announce(
                f"Position correction on: up to {table.largest_shift_px():.2f} px. The moved cubes are out of date; Update rescans them."
            )

    def _grid_changed(self, step_px: float) -> None:
        """Another correction grid: an applied correction is rebuilt on it (undoable; the cubes whose rounded position changes go out of date)."""
        if self._corrections is None or not self._corrections.position_active():
            return
        if self._apply_table(announce_failure=True):
            table = self._corrections.position_table()
            self._tab.announce(
                f"Position correction on a {step_px:g} px grid: {table.distinct_matrices()} different positions. The cubes whose position changed are "
                "out of date; Update rescans them."
            )

    def _refresh_apply(self) -> None:
        if self._corrections is None:
            self._tab.set_apply_state(False, False, "")
            return
        applied = self._corrections.position_active()
        table = self._corrections.position_table()
        stale = self._module.stale_reason() if self._module.view() is not None else ""
        available = self._module.view() is not None and not stale
        self._tab.set_effect_available(available and self.effect is not None)
        if applied:
            tip = (f"Position correction applied (click to switch it off): one shift per cube, up to {table.largest_shift_px():.2f} px, "
                   f"{table.distinct_matrices()} different positions on a {table.q_px:g} px grid, measured {table.measured_at_utc or 'earlier'}.")
            if stale:
                tip += f" The position check is out of date ({stale}): run it again; the applied correction is the one of the older check."
        elif self._module.view() is None:
            tip = ""
        elif stale:
            tip = f"Position correction (off). The position check is out of date ({stale}): run it again to apply the correction."
        else:
            tip = ("Position correction (off): click to move each cube's ROIs with its measured position. Switching it on marks the moved cubes "
                   "out of date (Update rescans them). Whether it helps your data: right-click Position, Estimate effect.")
        report = None if self.effect is None else self.effect.report()
        if report is not None and tip:
            tip += f" Last estimate: {report.verdict()}"
        self._tab.set_apply_state(applied, available, tip)

    def refresh(self) -> None:
        self._tab.set_position_running(self._module.is_running())
        self._refresh_apply()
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
