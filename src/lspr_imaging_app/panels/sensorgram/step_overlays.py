"""``StepOverlays``: everything the Sensorgram panel does with the experiment steps (split out of ``panel.py``).

The steps come from ``ExperimentPlanModule`` (the dataset's measured steps with the user's edits). This object owns what hangs on them:

- the **bar of steps** on the plot and its "Steps" menu on the View tab (`PlanBarControls`), and the bar's gestures (`PlanBarActions`, which edits the module);
  the bar's structure tools in the right-click menu (remove, add, unify, the roles) are offered only while that tab is the active one (`set_structure_tools`);
- the group "Edit" (`PlanEditControls`): add (at the cursor, in front of / behind the selected step) / remove / merge / split / restore buttons, the same commands as that
  menu plus add at the cursor and split at the cursor (through `PlanBarActions`); their
  enabled state follows the selection and the plan (`_update_edit_tools`);
- the group "Batch edit" (`BatchEditControls`): two pop-ups that shrink or offset the selected steps (all when none is selected). While one is open the new edges are previewed on the
  bar (`_on_batch_preview`, `PlanBarItem.set_preview`); the tick applies one undo step (`_on_batch_apply`); rules in `plan/batch_edit.py`;
- the group "Evaluation" (`EvaluationControls`): one icon whose pop-up holds a picker per baseline / signal step of each evaluation pair (B1, S1, B2, S2 ...), which write the plan
  module's roles; taking the last pair out clears its roles in the module;
- the **table of mean +/- SD per step** and its "Stats" menu on the View tab (`StatsTableControls`);
- the two inputs the steps add to a Sensorgram request: the **pieces to smooth on their own** ("smooth inside steps") and **which cubes belong to which step** (`step_inputs`).

It converts the steps to the plot's x axis (``plan/axis_map.py``) and hands them to the plot, and it asks the panel for a redraw when a change of the steps changes what the curves are
made of (a moved, reset or restored boundary while either input is wanted; never for a note or a colour). It reads what is drawn and computes nothing on the GUI thread; the per-step
numbers of lines drawn without them (a window opened, the table switched on) are added off it from the lines as drawn (`step_numbers.StepNumbers`), not by computing the curves
again. It knows nothing of the job, the cache or the baseline: the panel gives it four callbacks (`drawn`, `x_axis`, `schedule_redraw`, `defer`) and one to tell it when steps
exist (`on_steps_available`).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Sequence

import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QWidget

from ...analysis.baseline_drift import uses_anchor_steps, window_step_regions
from ...applog import StageTimer
from ...analysis.display_scan import DisplayScan
from ...analysis.scan_trace import Series
from ...analysis.settings_module import AnalysisSettingsModule
from ...analysis.step_stats import StepMembership, membership_segments
from ...dataset import DatasetModule
from ...plan.bar_model import ALIGN_DATA, PlanBarSettings, PlanBarStep, build_bar_steps
from ...plan.batch_edit import BatchSpec, status_text
from ...plan.edits import EffectiveStep
from ...plan.refractive_index import solution_of
from ...selection.experiment_plan_module import (
    REASON_BOUNDARY,
    REASON_DATASET,
    REASON_RESET,
    REASON_RESTORED,
    REASON_STRUCTURE,
    ExperimentPlanModule,
)
from ...plan.stats_table import StatsLine, build_stats_table
from ...selection import CubeDisplayModule
from ...selection.cube_display_module import MODE_TIME
from ..ui_state import UiStateStore
from .batch_group import BatchEditControls
from .edit_group import PlanEditControls
from .plan_actions import PlanAxisContext, PlanBarActions
from .bulk_group import BulkControls
from .lbl_group import LblControls
from .evaluation_group import EvaluationControls
from .plan_group import PlanBarControls
from .plot import LEGEND_MAX_HEIGHT_FRACTION, MAX_LEGEND_ENTRIES, MAX_LEGEND_SERIES, SensorgramPlot
from .stats_group import StatsTableControls
from .step_numbers import StepNumbers

logger = logging.getLogger(__name__)

# a step edit that moves where a step starts or ends, or changes which steps exist (not its note, colour or role)
_STEP_TIME_CHANGES = (REASON_BOUNDARY, REASON_RESET, REASON_RESTORED, REASON_DATASET, REASON_STRUCTURE)

Drawn = tuple[DisplayScan, list[Series]]  # the scan and the lines last drawn


class StepOverlays(QObject):
    bulk_inputs_changed = pyqtSignal()  # after every refresh: the lines drawn, the steps or their RIs may have changed (the S_bulk plot reads `bulk_inputs`)
    def __init__(
        self,
        parent: QWidget,
        *,
        experiment_plan: ExperimentPlanModule | None,
        plot: SensorgramPlot,
        dataset: DatasetModule,
        settings: AnalysisSettingsModule,
        cube_display: CubeDisplayModule,
        drawn: Callable[[], Drawn | None],
        x_axis: Callable[[], tuple[str, np.ndarray]],
        schedule_redraw: Callable[[], None],
        defer: Callable[[], bool],
        on_steps_available: Callable[[bool], None],
        current_cube: Callable[[], int] | None = None,
        x_zero: Callable[[], float] | None = None,
    ) -> None:
        """`drawn`: the scan and lines last drawn, None before the first draw or after a clear. `x_axis`: (label, x per cube of the file). `schedule_redraw`: ask the panel for a
        new request. `defer`: True while the panel is hidden (the overlays then skip drawing; the panel catches up when shown). `on_steps_available`: told, at every refresh, whether the
        dataset has steps. `current_cube`: the cube the cursor stands on (without it no step can be added at the cursor). `x_zero`: the Plot menu's x zero (the Steps menu's
        "Times from the x zero" prints the hover times from it; None: 0). Without `experiment_plan` the two ribbon groups stay greyed out and nothing is drawn."""
        super().__init__(parent)
        self._plan = experiment_plan
        self._plot = plot
        self._dataset = dataset
        self._settings = settings
        self._cube_display = cube_display
        self._drawn = drawn
        self._x_axis = x_axis
        self._schedule_redraw = schedule_redraw
        self._defer = defer
        self._on_steps_available = on_steps_available
        self._current_cube = current_cube
        self._x_zero = x_zero
        self._stats_note = ""  # why the step table is not drawn now ("" = it is, or it is off): Save data says so (audit S1)
        self._request_used_steps = False  # the last request was made with pieces or numbers from the steps (`step_inputs`)
        self._edit_has_axis = False  # what the last full update of the Edit group found: traces drawn, so the plan has an axis
        self._edit_cursor_flags = (False, False)  # (the cursor is on the plot, it is inside a step) as the Edit group last showed them
        self._numbers_for_plot = False  # the S_bulk plot is open (`set_numbers_for_plot`)
        self._numbers_for_lbl = False  # the LbL plot is open (`set_numbers_for_lbl_plot`)
        # The per-step numbers of lines drawn without them, worked out off the GUI thread from the lines as drawn (a window opened, the table switched on)
        self._numbers = StepNumbers(self, drawn=drawn, membership=self._membership_of, wanted=self.stats_wanted, attached=self._on_numbers_attached)
        self.plan_controls = PlanBarControls(parent)
        self.plan_controls.set_available(False)  # until a dataset with steps is open
        self.stats_controls = StatsTableControls(parent)
        self.stats_controls.set_available(False)
        self.evaluation = EvaluationControls(parent)
        self.evaluation.role_chosen.connect(self._on_role_chosen)
        self.evaluation.pair_removed.connect(self._on_pair_removed)
        self.bulk = BulkControls(parent)  # the S_bulk set: add / remove the steps selected on the bar, clear
        self.lbl = LblControls(parent)  # the LbL series: start step + steps per cycle
        self.actions = None if experiment_plan is None else PlanBarActions(experiment_plan, plot, self.plan_context, self, cursor=self.cursor_unix_ms)
        self.edit_controls = PlanEditControls(parent)  # add / remove / merge steps: the right-click menu's commands on the steps selected on the bar
        self.batch_controls = BatchEditControls(parent)  # shrink / offset many steps with a live preview on the bar
        if self.actions is not None:
            self.edit_controls.add_requested.connect(self._on_add_requested)
            self.edit_controls.remove_requested.connect(self.actions.remove_selected)
            self.edit_controls.merge_requested.connect(self.actions.merge_selected)
            self.edit_controls.split_requested.connect(self.actions.split_at_cursor)
            self.edit_controls.restore_requested.connect(self.actions.restore_removed)
            self.batch_controls.preview_requested.connect(self._on_batch_preview)
            self.batch_controls.preview_cleared.connect(self._on_batch_preview_cleared)
            self.batch_controls.apply_requested.connect(self._on_batch_apply)
            plot.plan_bar().selection_changed.connect(lambda _indices: self._update_edit_tools())
            plot.plan_bar().selection_changed.connect(lambda _indices: self._show_bulk())
            self.bulk.add_requested.connect(lambda: self._plan.add_to_bulk(self.actions.selected_steps()))
            self.bulk.remove_requested.connect(lambda: self._plan.remove_from_bulk(self.actions.selected_steps()))
            self.bulk.clear_requested.connect(lambda: self._plan.clear_bulk())
            self.lbl.start_requested.connect(self._on_lbl_start)
            self.lbl.period_changed.connect(lambda period: self._plan.set_lbl_period(period))  # the user's edit of the box; does nothing while no series is set
            self.lbl.clear_requested.connect(lambda: self._plan.clear_lbl())
        self.set_structure_tools(False)  # until the Experimental plan tab is shown
        self.plan_controls.settings_changed.connect(self.refresh)
        self.stats_controls.settings_changed.connect(self._on_stats_settings_changed)
        if experiment_plan is not None:
            experiment_plan.steps_changed.connect(self._on_plan_changed)
            experiment_plan.ri_changed.connect(lambda: self._on_plan_changed("ri"))  # the bar's hover text names each step's RI: text only

    # -- the panel's wiring -------------------------------------------------------------------------------------------------

    def restore_ui_state(self, store: UiStateStore) -> None:
        self.plan_controls.restore_ui_state(store)
        self.stats_controls.restore_ui_state(store)
        self.evaluation.restore_ui_state(store)
        self.batch_controls.restore_ui_state(store)
        self.bulk.restore_ui_state(store)
        self.lbl.restore_ui_state(store)

    def refresh_theme(self) -> None:
        self.edit_controls.refresh_theme()
        self.batch_controls.refresh_theme()
        self.plan_controls.refresh_theme()
        self.stats_controls.refresh_theme()
        self.evaluation.refresh_theme()
        self.bulk.refresh_theme()
        self.lbl.refresh_theme()

    def set_structure_tools(self, active: bool) -> None:
        """The right-click menu offers remove / add / unify steps and the baseline / signal roles only while the Experimental plan tab is the active one."""
        if self.actions is not None:
            self.actions.set_structure_tools(active)

    def _on_add_requested(self, where: str) -> None:
        """An Add button of the Edit group: "to_cursor" / "cursor" put a new step up to / from the cursor, "before" / "after" next to the selected step."""
        if self.actions is None:
            return
        if where in ("to_cursor", "cursor"):
            self.actions.add_at_cursor("start" if where == "to_cursor" else "end")
        else:
            self.actions.add_at_selection(where)

    def cursor_unix_ms(self) -> float | None:
        """The time of the cube cursor (the dashed line the cube slider moves) on the plot, or None when the cursor is not on it: nothing drawn, the cube is not one of the plotted
        cubes, or it has no timing."""
        drawn = self._drawn()
        if drawn is None or self._current_cube is None or self._plan is None:
            return None
        stored, _series = drawn
        cube = int(self._current_cube())
        if cube not in stored.cube_indices:
            return None
        start = self._plan.cube_start(cube)
        return None if start is None else float(start)

    def _on_role_chosen(self, role: str, ref: object, pair: int) -> None:
        """The user picked a step for a pair's baseline or signal in the Evaluation pop-up (or none): the plan module keeps it."""
        if self._plan is None:
            return
        step = self._plan.step_by_ref(ref) if ref is not None else None
        self._plan.set_role(role, None if step is None else step.order - 1, pair)

    def _on_pair_removed(self, pair: int) -> None:
        """The user took the last pair out of the Evaluation pop-up: its roles are cleared in the plan (one undo step)."""
        if self._plan is not None:
            self._plan.clear_pair(pair)

    # -- what the steps add to a request ------------------------------------------------------------------------------------

    def smoothing_follows_steps(self) -> bool:
        """Smoothing is done step by step: the switch is on, something is smoothed, and the dataset has experiment steps. Otherwise the whole trace is smoothed."""
        stats = self._settings.statistics_settings()
        return self._plan is not None and stats.smooth_within_steps and stats.smoothing_method != "none" and self._plan.has_steps()

    def stats_wanted(self) -> bool:
        """The step statistics table is on (or the S_bulk plot is open) and the dataset has experiment steps: the lines then carry their mean +/- SD per step."""
        return (self.stats_controls.settings().visible or self._numbers_for_plot or self._numbers_for_lbl) and self._plan is not None and self._plan.has_steps()

    def set_numbers_for_plot(self, on: bool) -> None:
        """The S_bulk plot is open: the lines must carry their per-step numbers even with the step table off. When they do not yet, they are worked out for the lines
        drawn, off the GUI thread (`StepNumbers`); the curves are not computed again."""
        self._numbers_for_plot = bool(on)
        self._numbers.ensure()

    def set_numbers_for_lbl_plot(self, on: bool) -> None:
        """The same for the LbL plot: either plot being open is enough."""
        self._numbers_for_lbl = bool(on)
        self._numbers.ensure()

    def _membership_of(self, stored: DisplayScan) -> StepMembership | None:
        """Which cubes of `stored` belong to which step now, as a request takes it (`step_inputs`); None without steps."""
        if self._plan is None or not self._plan.has_steps():
            return None
        return self._plan.membership(stored.cube_indices)

    def _on_numbers_attached(self) -> None:
        """The lines drawn have their per-step numbers now: the table and the S_bulk / LbL windows show them. While the panel is hidden only the windows are told (the
        panel's table catches up when it is shown)."""
        if self._defer():
            self.bulk_inputs_changed.emit()
        else:
            self.refresh()

    def _on_lbl_start(self, period: int) -> None:
        """The Use button: the one step selected on the bar becomes cycle 0."""
        selected = self.actions.selected_steps()
        if len(selected) == 1:
            self._plan.set_lbl(selected[0], period)

    def bulk_inputs(self) -> tuple[list, tuple, str]:
        """(lines drawn, the plan's steps in order as `EffectiveStep.extent_key`s, the y-axis label) for the S_bulk and LbL plots. A line's numbers are looked up by
        these keys (`bulk_plot.lines_from_series`), so a line computed before an edit of the steps never gives one step another step's numbers."""
        drawn = self._drawn()
        steps = () if self._plan is None else tuple(step.extent_key for step in self._plan.steps())
        return ([] if drawn is None else list(drawn[1])), steps, self._plot._axis_labels[1]

    def step_inputs(self, stored: DisplayScan) -> tuple[np.ndarray | None, StepMembership | None]:
        """What the request needs from the experiment steps: (the pieces to smooth on their own, one label per cube; which cubes belong to which step, for the numbers of the
        table). Each is None when not wanted (switch off, nothing smoothed, table off, no steps). One look at the steps and at the cube times serves both. Cheap (a few steps x the
        cubes), so it is made on every redraw and a dragged boundary is picked up."""
        pieces, numbers = self.smoothing_follows_steps(), self.stats_wanted()
        self._request_used_steps = pieces or numbers
        if not (pieces or numbers):
            return None, None
        membership = self._plan.membership(stored.cube_indices)
        return (membership_segments(membership) if pieces else None), (membership if numbers else None)

    def anchor_steps_marked(self) -> bool:
        """The Range baseline has plan steps marked as its anchors."""
        return uses_anchor_steps(self._settings.statistics_settings())

    def baseline_step_regions(self, stored: DisplayScan) -> tuple[np.ndarray, ...] | None:
        """The Range baseline's marked anchor steps as cube regions for the request (`baseline_drift.window_step_regions`): None when none is marked
        (the window's mean), () when the dataset has no steps to place them on. Cheap, made on every redraw, so a moved boundary is picked up."""
        if not self.anchor_steps_marked():
            return None
        if self._plan is None or not self._plan.has_steps():
            return ()
        membership = self._plan.membership(stored.cube_indices)
        return window_step_regions(membership, self._settings.statistics_settings())

    def anchor_step_indices(self) -> frozenset[int]:
        """The positions (in `ExperimentPlanModule.steps()`, the bar's `index`) of the steps marked as Range baseline anchors."""
        if self._plan is None or not self.anchor_steps_marked():
            return frozenset()
        refs = set(self._settings.statistics_settings().baseline_anchor_steps)
        return frozenset(i for i, step in enumerate(self._plan.steps()) if tuple(step.ref) in refs)

    # -- reacting to changes ------------------------------------------------------------------------------------------------

    def _on_plan_changed(self, reason: str = "") -> None:
        """The experiment steps changed (a dataset opened, a session restored, an edit). Another dataset or session means other steps, and a step added, removed or unified
        renumbers the rest (the selection is by index): nothing stays selected."""
        if reason in ("dataset", "restored", REASON_STRUCTURE):
            self._plot.plan_bar().clear_selection()
        if not self._defer():
            self.refresh()
        # also when the last step just went (an undo of a plan's first step): the lines must not stay smoothed in pieces of a step that is gone
        emptied = self._request_used_steps and not self._plan.has_steps()
        if reason in _STEP_TIME_CHANGES and (emptied or self.smoothing_follows_steps() or self.stats_wanted() or self.anchor_steps_marked()):
            # the pieces smoothed on their own, the cubes of each step's numbers and the Range baseline's anchor steps are the steps: another boundary,
            # other values (the fits are cached)
            self._schedule_redraw()

    def _on_stats_settings_changed(self) -> None:
        """The table was switched on or off, moved to the other edge or resized: only drawing. Switching it on while the lines drawn do not carry their numbers yet shows
        "being computed" until `StepNumbers` (started from `refresh`) has added them."""
        self.refresh()

    # -- the steps on the plot ----------------------------------------------------------------------------------------------

    def _plan_axis(self):
        """(time <-> x map, plotted cubes) for the traces being drawn, or None when nothing is drawn or the cubes have no timing."""
        drawn = self._drawn()
        if self._plan is None or drawn is None or drawn[0] is None:  # drawn[0]: lines without a scan behind them have no cube times
            return None
        stored, _series = drawn
        _label, x = self._x_axis()
        cubes = [int(c) for c in stored.cube_indices]
        axis = self._plan.axis_map(cubes, [float(v) for v in x])
        return None if axis is None else (axis, cubes)

    def plan_context(self) -> PlanAxisContext | None:
        """What a gesture on the plan bar needs: the axis, where a boundary may land, and the unit. None while nothing is drawn."""
        found = self._plan_axis()
        if found is None:
            return None
        axis, cubes = found
        return PlanAxisContext(axis, self._plan.snap_grid_unix_ms(cubes), self._cube_display.effective_mode() == MODE_TIME, self.printed_x_zero())

    def printed_x_zero(self) -> float:
        """What the step hover text and the drag readout count x from: the Plot menu's x zero while the Steps menu's "Times from the x zero" is on, else 0 (the data's own x)."""
        if self._x_zero is None or not self.plan_controls.settings().times_from_zero:
            return 0.0
        return float(self._x_zero())

    def x_zero_changed(self) -> None:
        """The Plot menu's x zero (or another axis option) changed: the steps' hover texts are made again when they print x from the zero."""
        if self.plan_controls.settings().times_from_zero and not self._defer():
            self.refresh()

    def _ri_text(self, step: EffectiveStep) -> str | None:
        """The hover line naming the step's refractive index (None without an imported RI table)."""
        if self._plan is None or self._plan.ri_table() is None:
            return None
        found = self._plan.ri_of_step(step)
        if found is None:
            return f"Refractive index: none for {solution_of(step.label)!r} in the table."
        spread = "" if found.std is None else f" ± {found.std:.6f}"
        measured = "" if found.measured_on is None else f", measured {found.measured_on:%d.%m.%Y}"
        edited = self._plan.ri_edited_values_used_by([step])
        mark = "" if not edited else (f" Edited by you (imported: {edited[0][1]})." if edited[0][1] else " Added by you (not in the imported file).")
        return f"Refractive index ({found.name}): {found.ri:.5f}{spread}{measured}.{mark}"

    def _ri_value(self, step: EffectiveStep) -> float | None:
        """The refractive index written after the step's text (None without an imported table, or when the step's solution is not in it)."""
        if self._plan is None or self._plan.ri_table() is None:
            return None
        found = self._plan.ri_of_step(step)
        return None if found is None else found.ri

    def bars_on(self, cubes: Sequence[int], x: Sequence[float]) -> tuple[tuple[PlanBarStep, ...], PlanBarSettings]:
        """The plan bar as set here, on another plot's x axis (the position window): `x` is where each of `cubes` stands on it, in the
        app's current cube / time unit. Same texts, colours, hover text and settings as on the Sensorgram; without the data levels of the Data text mode
        (`section_levels_per_step`: the other plot knows its own data). No steps, or no timing: no bars. Nothing needs to be drawn here for it."""
        settings = self.plan_controls.settings()
        if self._plan is None or not self._plan.has_steps():
            return (), settings
        axis = self._plan.axis_map([int(c) for c in cubes], [float(v) for v in x])
        return (() if axis is None else tuple(self._build_bars(self._plan.steps(), axis, (), settings))), settings

    def _build_bars(self, steps, axis, lines, settings: PlanBarSettings) -> list[PlanBarStep]:
        return build_bar_steps(
            steps, axis, lines, text_mode=settings.text_mode, separators=settings.separators,
            time_mode=self._cube_display.effective_mode() == MODE_TIME, ri_text=self._ri_text,
            ri_value=self._ri_value, show_ri=settings.show_ri, x_zero=self.printed_x_zero(),
            data_levels=settings.text_align == ALIGN_DATA,  # a change of the alignment comes back through `refresh` (plan_controls.settings_changed)
        )

    def refresh(self) -> None:
        """Convert the experiment steps to the plot's x axis and hand them to the plot, or hand it none (no steps, no traces, no timing); then the table. Cheap: a few steps and
        the series already drawn; it does not compute anything. Lines drawn without the per-step numbers that are wanted get them off the GUI thread (`StepNumbers.ensure`,
        which comes back here): after a draw whose request was made before they were wanted, a window opened or the table switched on."""
        self._numbers.ensure()
        stages = StageTimer()  # `sensorgram.steps_refresh`: with 241 steps the first call took 11 s (2026-11-25 log), later ones 0.3 s; not "cheap" at that size
        settings = self.plan_controls.settings()
        steps = () if self._plan is None else self._plan.steps()
        self.plan_controls.set_available(bool(steps))
        self._on_steps_available(bool(steps))
        stages.mark("controls")
        found = self._plan_axis()  # also without steps: the first one can be added only on drawn traces
        stages.mark("plan_axis")
        if found is None or not steps:
            self._show_evaluation(steps, None)
            self._plot.set_plan((), settings)
            self.show_stats_table((), [], bool(steps))
            self._update_edit_tools(has_axis=found is not None)
            self.bulk_inputs_changed.emit()
            return
        axis, _cubes = found
        _stored, series = self._drawn()
        lines: list[tuple[np.ndarray, np.ndarray]] = []
        for s in series:  # everything drawn counts for the Data text mode: each line and the edges of its band
            lines.append((s.x, s.y))
            if s.band_low is not None and s.band_high is not None:
                lines.extend(((s.x, s.band_low), (s.x, s.band_high)))
        stages.mark("lines")
        bars = self._build_bars(steps, axis, lines, settings)
        stages.mark("build_bars")
        self._plot.set_plan(bars, settings)
        stages.mark("plot_set_plan")
        self._plot.plan_bar().set_baseline_anchors(self.anchor_step_indices())  # a small anchor in the lower left corner of each
        stages.mark("anchors")
        self._show_evaluation(steps, [bar.color for bar in bars])
        stages.mark("evaluation")
        self.show_stats_table(bars, series, True)
        stages.mark("stats_table")
        self._update_edit_tools(has_axis=True)
        stages.mark("edit_tools")
        self.bulk_inputs_changed.emit()
        stages.mark("bulk_inputs")
        stages.emit(logger, "sensorgram.steps_refresh", steps=len(steps), lines=len(series))

    def _update_edit_tools(self, has_axis: bool | None = None) -> None:
        """The Edit group: which of add / remove / merge / split / restore can act on the steps selected on the bar and the cursor now. `has_axis`: the traces drawn give the plan an
        axis (a new boundary snaps to their cubes); None asks. Cheap (a few steps), so it runs at every refresh and every change of the selection."""
        if self._plan is None or self.actions is None:
            self.edit_controls.set_state(False, 0, False, False, False)
            self.batch_controls.set_state(False, "")
            return
        if has_axis is None:
            has_axis = self._plan_axis() is not None
        self._edit_has_axis = has_axis
        self._edit_cursor_flags = on_plot, inside = self._cursor_flags(has_axis)
        self.edit_controls.set_state(
            self._plan.has_steps(), len(self.actions.selected_steps()), has_axis, self.actions.can_merge_selected(), self._plan.has_removed(),
            can_add_at_cursor=on_plot, can_split=inside,
        )
        self.batch_controls.set_time_available(not self._plan.by_cube())  # no image timestamps: no amount in seconds
        self.batch_controls.set_state(self._plan.has_steps(), self._batch_target_text(), has_axis=has_axis)

    # -- the ribbon's Batch edit group -------------------------------------------------------------------------------

    def _batch_targets(self) -> list[int]:
        """The steps a batch edit acts on: the ones selected on the bar, or every step when none is selected."""
        selected = self.actions.selected_steps()
        return selected if selected else list(range(len(self._plan.steps())))

    def _batch_target_text(self) -> str:
        selected, total = len(self.actions.selected_steps()), len(self._plan.steps())
        if selected:
            return f"{selected} selected step" + ("" if selected == 1 else "s")
        return f"All {total} step" + ("" if total == 1 else "s")

    def _on_batch_preview(self, spec: BatchSpec) -> None:
        """A Batch edit pop-up opened or one of its settings changed: work out what the edit would do and draw the new edges over the bar (nothing is changed). A few steps, so
        it runs on the GUI thread; the statistics and the curves are not recomputed until Apply."""
        bar = self._plot.plan_bar()
        self.batch_controls.set_target(spec.kind, self._batch_target_text())
        context = self.plan_context()
        if context is None:
            bar.set_preview(())
            self.batch_controls.set_status(spec.kind, "Needs traces on the plot: an edge lands on the plotted cubes.", problem=True, can_apply=False)
            return
        result = self._plan.plan_batch(spec, self._batch_targets(), context.grid_unix_ms)
        bar.set_preview([(context.axis.x_at(c.start_unix_ms), context.axis.x_at(c.end_unix_ms)) for c in result.changes])
        text = status_text(result, spec)
        if not bar.is_shown():
            text += " Turn the plan bar on (Steps menu, View tab) to see the preview."
        self.batch_controls.set_status(spec.kind, text, problem=not result.changes, can_apply=bool(result.changes))

    def _on_batch_preview_cleared(self) -> None:
        self._plot.plan_bar().set_preview(())

    def _on_batch_apply(self, spec: BatchSpec) -> None:
        """The tick: apply the edit as one undo step. The steps that were selected stay selected (an offset can change their order, and the bar's selection is by position)."""
        context = self.plan_context()
        if context is None:
            return
        steps = self._plan.steps()
        refs = [steps[i].ref for i in self.actions.selected_steps()]
        self._plot.plan_bar().set_preview(())  # the pop-up closing clears it as well; this does not wait for that
        self._plan.apply_batch(spec, self._batch_targets(), context.grid_unix_ms)
        if refs:
            moved = [found.order - 1 for found in (self._plan.step_by_ref(ref) for ref in refs) if found is not None]
            self._plot.plan_bar().select_many(moved)

    def _cursor_flags(self, has_axis: bool) -> tuple[bool, bool]:
        """(the cube cursor is on the plot, the cursor is strictly inside a step): what the Add at cursor and Split buttons need. A look-up of one cube and a pass over a few steps."""
        at = self.cursor_unix_ms() if has_axis else None
        if at is None or self._plan is None:
            return False, False
        return True, any(step.start_unix_ms < at < step.end_unix_ms for step in self._plan.steps())

    def cursor_moved(self) -> None:
        """The cube cursor moved (slider, a click on the plot, Play). Only whether it is on the plot and whether it is inside a step can change which Edit buttons are on, so the
        group is updated only when one of those changes: this runs at every slideshow step and must stay O(1) in the size of the dataset (a cube look-up and a few steps; the axis is
        not rebuilt)."""
        if self.actions is None:
            return
        if self._cursor_flags(self._edit_has_axis) != self._edit_cursor_flags:
            self._update_edit_tools(has_axis=self._edit_has_axis)

    def _show_evaluation(self, steps, colours: list[str] | None) -> None:
        """The Evaluation pop-up: the plan's steps (in the bar's colours when the bar is drawn) and the roles of every pair."""
        self.evaluation.set_steps(steps, colours, () if self._plan is None else self._plan.state().pairs)
        self._show_bulk()

    def _show_bulk(self) -> None:
        """The S_bulk pop-up: the steps of the set with their refractive indices, and what its buttons can do with the bar's selection. A few steps: cheap."""
        self._show_lbl()  # (the LbL pop-up follows the same triggers: a new plan, a new selection on the bar)
        if self._plan is None or self.actions is None:
            self.bulk.set_available(False)
            return
        rows = []
        for step in self._plan.bulk_steps():
            found = self._plan.ri_of_step(step)
            name = solution_of(step.label) or "(no note)"
            rows.append((f"{step.order} · {name}", "no RI" if found is None else f"{found.ri:.5f}"))
        selected = self.actions.selected_steps()
        steps = self._plan.steps()
        in_set = {step.ref for step in self._plan.bulk_steps()}
        self.bulk.set_state(rows, has_selection=bool(selected), selection_in_set=any(steps[i].ref in in_set for i in selected))
        self.bulk.set_available(bool(steps))

    def _show_lbl(self) -> None:
        """The LbL pop-up: the start step, the steps the series uses and whether exactly one step is selected on the bar (the Use button). A few steps: cheap."""
        if self._plan is None or self.actions is None:
            self.lbl.set_available(False)
            return
        series = self._plan.lbl_series()
        used = self._plan.lbl_steps()
        start_text, uses_text = None, ""
        if series is not None and used:
            start_text = f"{used[0].order} · {solution_of(used[0].label) or '(no note)'}"
            numbers = ", ".join(str(step.order) for step in used[:8]) + (" ..." if len(used) > 8 else "")
            uses_text = f"Uses steps {numbers} (cycles 0 to {len(used) - 1})."
        elif series is not None:
            uses_text = "The start step is not in the plan any more: pick another."
        self.lbl.set_state(start_text, uses_text, has_single_selection=len(self.actions.selected_steps()) == 1, period=None if series is None else series.period)
        self.lbl.set_available(bool(self._plan.steps()))

    def stats_table_note(self) -> str:
        """Why the step table is on but not drawn now ("" = it is drawn, or it is off): Save data writes it into its record (audit S1)."""
        return self._stats_note

    def show_stats_table(self, bars: Sequence[PlanBarStep], series: list[Series], has_steps: bool) -> None:
        """The table of mean +/- SD per step and line, from the numbers the lines carry (computed with them, in the worker), or none: no steps, nothing drawn, the numbers
        not computed yet (a redraw is on its way), or too many lines for a legend (the rows are the legend's rows). Cheap: it only reshapes numbers already there.

        The numbers are matched to the bars by step (`LineStepValues.at` with `PlanBarStep.key`), never by position: after an edit and before the redraw comes, a moved step
        keeps its old numbers, dimmed, and a new step has none (audit B2 / D1)."""
        stages = StageTimer()
        settings = self.stats_controls.settings()
        table, note = None, ""
        if series and bars and settings.visible and has_steps:
            if self._plot.legend_entry_count() != len(series):
                note = (
                    f"Not drawn now: the legend does not hold {len(series)} lines (it keeps at most {MAX_LEGEND_ENTRIES}, and more than {MAX_LEGEND_SERIES} only while it takes "
                    f"at most {round(100 * LEGEND_MAX_HEIGHT_FRACTION)} % of the plot height), and the rows are the legend's rows. Select fewer ROIs or groups, or make the panel taller."
                )
            elif all(s.step_values is not None for s in series):
                table = build_stats_table(bars, [stats_line_by_step(s, bars) for s in series])
            else:
                note = "Not drawn now: the numbers of the lines are being computed."
        stages.mark("build_table")
        self._stats_note = note if settings.visible and has_steps and series else ""
        self.stats_controls.set_available(has_steps, note)
        self._plot.set_stats_table(table, settings)
        stages.mark("plot_set_table")
        stages.emit(logger, "sensorgram.stats_table", steps=len(bars), lines=len(series), shown=table is not None)


def stats_line_by_step(series: Series, bars: Sequence[PlanBarStep]) -> StatsLine:
    """One row of the step table: the line's numbers at each bar, looked up by the bar's step (NaN with n = 0 where it has none; `current` False where they are a moved
    step's old numbers)."""
    found = [series.step_values.at(bar.key) for bar in bars]
    size = max((bar.index for bar in bars), default=-1) + 1
    mean, sd, n, current = [math.nan] * size, [math.nan] * size, [0] * size, [True] * size
    for bar, value in zip(bars, found):
        if value is not None:
            mean[bar.index], sd[bar.index], n[bar.index], current[bar.index] = value.mean, value.sd, value.n, value.current
    return StatsLine(series.label, series.color, tuple(mean), tuple(sd), tuple(n), series.step_values.between_rois, tuple(current))
