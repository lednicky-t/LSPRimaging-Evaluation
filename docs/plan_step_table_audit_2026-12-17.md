# Plan bar and step statistics table audit (2026-12-17)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

The second audit outside the ribbon tabs (order: session save/load, slider ribbon, **plan/step table**, plot windows, ROI table, ...). The audit itself changed no code; the fixes are in "Built" at the end.

**Scope.** The Sensorgram's experiment-step bar and the mean ± SD table drawn next to it, and the plan editing behind them:

- The table: `plan/stats_table.py` (what is written), `panels/sensorgram/stats_table.py` (`StepStatsItem`), `stats_group.py` (Stats menu),
  `step_overlays.py` `show_stats_table`, `plot.py` (room, legend, `step_guides`), `analysis/step_stats.py` (`assign_cubes`, `line_step_values`),
  `scan_trace.build_series`, `export_tables.step_stats_table`.
- The bar and its gestures: `plan_bar.py`, `plan_actions.py`, `plan_text_editor.py`, `plan/bar_model.py`, `step_overlays.py` (refresh, Edit and Batch edit groups).
- The plan: `selection/experiment_plan_module.py`, `plan/edits.py`, `plan/batch_edit.py`, `plan/clock.py`.

**Not covered:** the ROI table's step columns (`StepTableModule`: goes with the ROI table audit); the Evaluation, S_bulk and LbL pop-ups; the RI table; the
Dataset Manager's plan page (a summary, no table).

**Checked and fine:**

- Step order is the same everywhere: `apply_edits` sorts by (start, end), `assign_cubes` sorts stably by start, the bar's `index` is the position in `steps()`.
- Cube membership: a cube counts for a step only when wholly inside `[start, end)`; a straddling cube counts for neither and is not smoothed with either.
  `data_end` is one ms after the last frame, so the last cube does count in a step that runs to the end.
- The numbers are those of the line as drawn (smoothing, baseline, spike removal), SD with ddof = 1, "no SD" for one cube; one decimal rule for the whole table;
  a shortened SD never reads "± 0.0"; the font size is never shrunk to fit.
- Every structural or boundary change asks for a redraw when the numbers, the smoothing pieces or the Range baseline anchors depend on the steps; a note or colour change does not.
- A drag is one undo step (batch; an empty batch leaves no step); `merge_key=self` merges only inside a batch (no time window), so separate edits stay separate undo steps.
- Edge moves are clamped to the neighbours and snapped to the plotted cubes; batch shrink / offset refuse rather than cut down; preview and Apply use the same `plan_batch`.
- The right-click menu calls `deleteLater()`, offers only what can be done now, and has icons from `menu_icons`.
- Breaks: the bar and the table take the map; the room on the left (`_apply_room`) correctly uses drawn x.
- A hidden legend keeps its rows, so the table still lines up.

## Bugs

**B1. With x-axis breaks, the exported step start / end are in drawn x, not data x.** `StepStatsItem.table()` returns the table after `_drawn()` (columns moved
through `BreakMap.forward`). `SensorgramPanel._export_data` hands that table to `step_stats_table`, which writes `column.x_start` / `x_end` as `step_start` /
`step_end`. The Sensorgram lines in the same export are in data x, so the two tables in one file disagree, and the step positions are wrong
whenever a break is shown. This breaks the rule "everything the plot reports goes back through `inverse`".
Fix: `table()` returns the data table (`_data_table`); a separate `drawn_table()` serves `_apply_room` (the only user that needs drawn x). Test: export with a break.

**B2. The numbers are matched to the steps by position, not by step.** Each line's `step_values` are arrays indexed by the step's position at the time of the
computation. After an edit that changes which steps exist, or their order, the table is drawn from the old arrays until the redraw comes back:

| Edit | What shows until the redraw |
|---|---|
| Remove or unify a step | every column after it shows the numbers of the step to its right; the tooltip, "Add guide from step" and Save data use them too |
| Add or split a step | the table disappears (too few numbers), the plot re-ranges, then re-ranges again when the numbers arrive |
| Move mode / batch offset that re-orders steps | numbers swapped between the steps that changed places |

The S_bulk and LbL plots read the same arrays (`lines_from_series` checks only the count), so a re-order feeds their fit with another step's means for that time.
It is short (fits are cached), but nothing marks those numbers as belonging to other steps, and a Save data made in that moment writes them.
Fix (long-run): `LineStepValues` carries the identity of the steps it was computed for (`ref` plus start and end, from `membership.steps`); the table, the
guides, S_bulk and LbL look values up by step. A step with no matching value shows nothing (or dimmed old numbers: **D1**).

**B3. The note editor writes to whatever step is at its old position.** `StepTextEditor` remembers the step's *index* when it opens and commits on Enter or focus
loss. Nothing closes it when the plan changes: `SensorgramPlot.close_plan_text_editor` exists but is never called. Example: double-click step 3 to edit its note,
click the ribbon's Remove (tool buttons do not take focus, so the editor stays open; step 3 is selected, so it is removed), then press Enter: the typed note
goes to the former step 4. The same happens after an undo, a session load or another dataset while the editor is open.
Fix: the editor keeps the step's `ref`; `PlanBarActions._text_committed` resolves it with `step_by_ref` and says so if the step is gone. `StepOverlays._on_plan_changed`
closes the editor without saving for reasons dataset / restored / structure.

## Small

**S1. Save data silently leaves out the step table when it is not drawn because the legend cannot hold the lines.** The numbers exist (they are computed with
the lines). Fix: write a note in the export record ("step_stats not written: the table is not drawn, ..."), or decide to write it anyway (**D2**).

**P1. Steps refresh per drag move (already open).** `StepOverlays.refresh` rebuilds every bar, the Data-mode levels of every line and the Evaluation pop-up
on every mouse move of a drag: 62 ms per move with 241 steps (`plan_drag_table_hold_and_move_mode_2026-11-29.md`); its docstring still says "Cheap: a few steps".
Proposal: measure first (log `sensorgram.steps_refresh` during a drag); then rebuild only the moved steps while a drag runs and do the full refresh on release.
Correct the docstring either way.

## Decisions for the maintainer

- **D1 (with B2).** While new numbers are on their way, a step whose numbers belong to another plan shows (a) nothing, or (b) its last numbers dimmed (as the ROI
  table does with out-of-date step columns)? (b) keeps the old result on screen (GUI rule), but only where the step itself is unchanged; a moved boundary
  makes its old numbers out of date either way.
- **D2 (S1).** When the table is not drawn because of the legend: note in the export record only, or write the table anyway?
- **D3.** The step hover text and the drag readout show data x, not x minus the x zero ("not done on purpose", `plot_axes_2026-11-27.md`). With a zero set,
  the hover says "120.0 s to 300.0 s" over an axis that reads 0 to 180. Keep, or print them from the zero like the axis?

## Maintainer's decisions (2026-12-17)

D1: (b) dimmed old numbers. D2: note only. D3: an option for both ways, default as before.

## Built (2026-12-17)

- **B1.** `StepStatsItem.table()` returns the table in data x; `drawn_table()` (drawn x) is used only by `SensorgramPlot._apply_room`. Save data writes data x.
- **B2 / D1.** `EffectiveStep.extent_key` = (ref, start, end). `LineStepValues` carries the `step_keys` of its columns (`line_step_values`) and `at(key)` returns a
  `StepValue` (mean, sd, n, `current`): exact key = current, same ref with other bounds = the step's old numbers (not current), else None. `PlanBarStep.key` and
  `StatsColumn.key` carry the key. Every reader looks up by it:
  - the table (`step_overlays.stats_line_by_step`): `StatsLine.current`; a not-current cell is drawn in its line's colour at `OLD_ALPHA` 0.4 and its tooltip says
    "Out of date (dimmed) ..."; a new step has no cell, so the table no longer vanishes and the plot no longer re-ranges twice after Add;
  - Save data: new `up_to_date` column;
  - "Add guide from step": current numbers only (a guide is saved in the session);
  - the legend's "Value at step" order: by key (old numbers allowed, display only);
  - S_bulk and LbL (`bulk_plot.lines_from_series(series, step_keys)`; `StepOverlays.bulk_inputs` hands keys): current numbers only, NaN otherwise (a fit takes them).
  While the lines' numbers are being computed the table is hidden and the Stats toggle says so.
- **B3.** `PlanBarActions` keeps the edited step's `ref`; `_text_committed` writes to `step_by_ref` (says so if the step is gone). On `steps_changed` the editor closes
  without saving when its step is gone (status tip) or the dataset / session replaced the steps. `SensorgramPlot.plan_text_editor_open()` added.
- **S1 / D2.** `StepOverlays.stats_table_note()`; Save data's record gets `step_stats_note` when the table is on but not drawn.
- **D3.** Steps menu row "Times from x zero" (checkbox, remembered as `sensorgram/plan_times_from_zero`, default off), `PlanBarSettings.times_from_zero`. On: the step
  tooltip (`bar_model._tooltip`) and the drag readout (`boundary_readout`, via `PlanAxisContext.x_zero`) print x minus the Plot menu's zero (`SensorgramPlot.x_zero`);
  the bars are rebuilt when the axis options change (`StepOverlays.x_zero_changed`). Nothing drawn moves.
- Not built: P1 (measure first).
- Tests: `test_lspri_step_stats.py` (lookup), `test_lspri_sensorgram_step_stats.py` (B1, B2 table, guides, S1), `test_lspri_bulk_plot.py` (by step), `test_lspri_plan_bar_gestures.py`
  (B3 x2, readout), `test_lspri_plan_bar_model.py` (tooltip zero, key), `test_lspri_plan_bar.py` (checkbox remembered), `test_lspri_export_tables.py`, `test_lspri_legend_order_plots.py`.
- Unseen by eye: the dimmed cells, the new Steps menu row, the status tips.
