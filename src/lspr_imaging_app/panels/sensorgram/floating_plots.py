"""The floating S_bulk and LbL plots: opened from the Sensorgram's S_bulk / LbL pop-ups, showing the Sensorgram's drawn lines or every
group (the ROI table's group rows). Child windows of the main window, so they close with the app; updated only while shown.

Moved from `app_rewrite.py` on 2026-12-17 (`docs/app_rewrite_audit_2026-12-17.md`), where the two were near copies: what they share
(the group lines, Calculate, opening and closing) is written once here. S_bulk: `bulk_plot.py`; LbL: `lbl_plot.py`.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from PyQt6.QtWidgets import QWidget

from ...analysis.step_table import GroupMembers
from ...plan.refractive_index import solution_of
from ...roi import RoiToolbox
from ...selection.experiment_plan_module import ExperimentPlanModule
from ...selection.lbl_fit_module import LblFitModule
from ...selection.plot_axes_module import PlotAxesModule
from ...selection.plot_line_order_module import PlotLineOrderModule
from ...selection.step_table_module import StepTableModule
from ..ui_state import UiStateStore
from .bulk_plot import BulkLine, BulkPlotWindow, PlotStep, lines_from_series
from .lbl_plot import LblPlotWindow, LblStep
from .panel import SensorgramPanel
from .plot_look import LINES_SENSORGRAM


def _groups(roi_toolbox: RoiToolbox) -> list:
    """Every group that has members, with its member ROI ids in a fixed order."""
    return [(g, tuple(sorted(int(r) for r in g.area_roi_ids))) for g in roi_toolbox.groups() if g.area_roi_ids]


def _show_lines(plot, series, step_keys, y_label: str, roi_toolbox: RoiToolbox, step_table: StepTableModule) -> None:
    """The plot's lines: the Sensorgram's drawn lines, or one line per group from the step table's numbers."""
    if plot.lines_mode() == LINES_SENSORGRAM:
        lines = lines_from_series(series, step_keys)
        note = "" if lines else ("The Sensorgram is calculating the step numbers of its lines..." if series else "Nothing is drawn on the Sensorgram.")
        plot.set_lines(lines, y_label=y_label, note=note)
        return
    lines, missing = [], 0
    for group, members in _groups(roi_toolbox):
        found = step_table.group_numbers(group.group_id, members)
        if found is None:
            missing += 1
            continue
        lines.append(BulkLine(group.name, group.sample_color_hex, found[0], found[1]))
    note = f"{missing} group{'s' if missing != 1 else ''} not calculated yet." if missing else ("" if lines else "There are no ROI groups.")
    plot.set_lines(lines, y_label=y_label, note=note, need_calculation=bool(missing) or any(not line.current for line in lines))


def _wire_window(
    plot,
    controls,
    show_numbers: Callable[[bool], None],
    update: Callable[..., None],
    ui_state: UiStateStore,
    export_context_args: tuple,
    roi_toolbox: RoiToolbox,
    step_table: StepTableModule,
) -> None:
    """What both plots do alike: remembered controls, export context, Calculate (every group), and opening / closing from the pop-up's
    switch. `show_numbers` tells the Sensorgram whether its drawn lines must carry their step numbers for this plot."""
    plot.restore_ui_state(ui_state)
    plot.export_button.set_context(*export_context_args)

    def calculate() -> None:
        step_table.recalculate([], [GroupMembers(group.group_id, members) for group, members in _groups(roi_toolbox)])

    def toggled(on: bool) -> None:
        show_numbers(on)
        if on:
            plot.show()  # comes up with its last picture; the new lines follow once it is on screen (`on_screen`)
            plot.raise_()
        else:
            plot.close()

    def closed() -> None:
        controls.set_plot_shown(False)
        show_numbers(False)

    controls.plot_toggled.connect(toggled)
    plot.closed.connect(closed)
    plot.on_screen.connect(update)  # opened and painted: draw it now with the current lines (`draw_after_shown.py`)
    plot.calculate_requested.connect(calculate)
    plot.lines_mode_changed.connect(update)


def wire_bulk_plot(
    window: QWidget,
    sensorgram_panel: SensorgramPanel,
    ui_state: UiStateStore,
    export_context_args: tuple,
    *,
    roi_toolbox: RoiToolbox,
    experiment_plan: ExperimentPlanModule,
    step_table: StepTableModule,
    line_order: PlotLineOrderModule,
    plot_axes: PlotAxesModule,
) -> BulkPlotWindow:
    """The floating S_bulk plot: the steps with their refractive index, and the lines' numbers at each."""
    plot = BulkPlotWindow(window, line_order=line_order, plot_axes=plot_axes)
    overlays, controls, plan = sensorgram_panel.bulk_overlays(), sensorgram_panel.bulk_controls(), experiment_plan

    def update(*_args: object) -> None:
        if not plot.isVisible():
            return
        in_set = {step.ref for step in plan.bulk_steps()}
        steps = []
        for step in plan.steps():
            found = plan.ri_of_step(step)
            if found is not None:
                steps.append(PlotStep(step.ref, step.order, solution_of(step.label), found.ri, math.nan if found.std is None else found.std, step.ref in in_set))
        ri_table = plan.ri_table()
        plot.set_steps(steps, None if ri_table is None else ri_table.wavelength_nm)
        plot.set_weighting(controls.weighting())
        series, step_keys, y_label = overlays.bulk_inputs()
        if ri_table is None:
            plot.set_lines([], y_label=y_label, note="No refractive indices (File > Import > Refractive Indices, or type them in the Dataset Manager's table).")
            return
        _show_lines(plot, series, step_keys, y_label, roi_toolbox, step_table)

    _wire_window(plot, controls, overlays.set_numbers_for_plot, update, ui_state, export_context_args, roi_toolbox, step_table)
    for signal in (overlays.bulk_inputs_changed, plan.ri_changed, plan.steps_changed, controls.weighting_changed, step_table.numbers_changed,
                   roi_toolbox.cosmetic_changed):
        signal.connect(update)
    return plot


def wire_lbl_plot(
    window: QWidget,
    sensorgram_panel: SensorgramPanel,
    ui_state: UiStateStore,
    export_context_args: tuple,
    *,
    roi_toolbox: RoiToolbox,
    experiment_plan: ExperimentPlanModule,
    step_table: StepTableModule,
    line_order: PlotLineOrderModule,
    plot_axes: PlotAxesModule,
    fits: LblFitModule | None = None,
) -> LblPlotWindow:
    """The floating LbL plot: the shift of the lines at each cycle of the LbL series; `fits`: the per-ROI LbL fits (its Fitting menu and the fitted curves)."""
    plot = LblPlotWindow(window, line_order=line_order, plot_axes=plot_axes, fits=fits)
    overlays, controls, plan = sensorgram_panel.bulk_overlays(), sensorgram_panel.lbl_controls(), experiment_plan

    def update(*_args: object) -> None:
        if not plot.isVisible():
            return
        plot.set_steps([LblStep(step.ref, step.order, solution_of(step.label)) for step in plan.lbl_steps()])
        series, step_keys, y_label = overlays.bulk_inputs()
        _show_lines(plot, series, step_keys, y_label, roi_toolbox, step_table)

    _wire_window(plot, controls, overlays.set_numbers_for_lbl_plot, update, ui_state, export_context_args, roi_toolbox, step_table)
    for signal in (overlays.bulk_inputs_changed, step_table.numbers_changed, roi_toolbox.cosmetic_changed, plan.steps_changed):
        signal.connect(update)
    return plot
