# Dragging a plan step: why it was slow, and Move mode (2026-11-29)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Engineering priority served: 5 (performance of the GUI thread) for the hold; 6 (convenience) for Move mode. No stored number, file format or science changes.

## Why dragging a step edge was slow (measured, from the app log)

Log `logs/lspri-20261129-215948-22516.jsonl`: 137 `ExperimentPlanModule.move_edge` calls, **median 563 ms each, 61.5 s of GUI-thread time in total**; 47 of the 90 `gui.stall` records have `PlanBarActions._dragged` in their stack.

Cause: every mouse move of a drag commits the plan (`ExperimentPlanModule._commit` -> `steps_changed("boundary")`), and `StepTableModule._on_plan_changed` answers with `columns_changed` and `numbers_changed`. The ROI / Groups table (`StepColumnControls`) then rebuilt its step columns and re-formatted every step cell: `roi_table.rebuild` records show `model_decimals_ms` 115 - 754 ms (`RoiTreeModel._refresh_decimals`, ~42 000 cell lookups for 160 ROIs x 241 step columns) plus `_repaint_steps` (`dataChanged` for every row). The table already waited during a ROI drag (`HiddenPanelGate.set_held`, 2026-11-19) but not during a plan drag.

Fix (2026-11-29, uncommitted):
- `PlanBarActions.drag_running(bool)` is emitted at the start / end of an edge drag and of a Move drag; `app_rewrite` connects it to `RoiTablePanel.set_edit_running` (the same hold the ROI drag uses). One catch-up when the button is let go.
- `StepColumnControls._on_columns_changed` did not look at `host.deferred()` at all (a hidden table rebuilt its columns too). It now remembers `_columns_pending` and `apply_pending_columns()` sets the columns once, from `RoiTablePanel.refresh_now`, before the rows (which then reuse the decimals).

Not changed, still per mouse move (cheap, timer-coalesced, worker): the Sensorgram's own redraw (smoothing inside steps, step statistics), `signal_map`, the S_bulk / LbL plots (only while shown). **Re-measure** with the same log commands after the next drag: `python -m lspr_imaging_app.applog grep FILE --text move_edge` and `--event gui.stall`.

Open: the slow *hover* cursor was not visible in the log (no stall at hover time). Possible small contributors, unmeasured: pyqtgraph drops mouse-move events closer than 10 ms (`mouseRateLimit`, so the last move before a stop can be missed), and `PlanBarItem.shape()` is rebuilt for every hover test.

## Move mode

Right-click a step > **Move step** (icon `step_move`, `arrows-move`) arms it; the pointer over a selected step is the four-way arrow; the next left-drag that starts on a selected step slides every selected step along time. One undo step per drag. Ends after that drag, when the selection changes, or with "Cancel move".

- `plan/edits.move_steps` (pure): the same shift for all moved steps, chosen so the earliest start lands on a cube start of the plot; ends are never snapped on their own (measured ends are rarely on a cube start; snapping them would change the length). Stops at steps that do not move and at the plotted time.
- `ExperimentPlanModule.begin_move / move_steps / end_move`: each move is measured from the steps as they were at the press, so snapping does not drift.
- `PlanBarItem.set_move_armed`, signals `move_started / move_dragged / move_finished`; `SensorgramPlot.plan_move_*`; `PlanBarActions.arm_move / _move_*`; gesture row `mouse.sensorgram.plan_move` in `shortcuts.py`.
- Tests: `tests/unit/test_lspri_plan.py` (`MoveStepsTest`), `tests/integration/test_lspri_plan_bar_gestures.py`, `test_lspri_step_table.py` (table waits, catches up once), `test_lspri_roi_edit_hold.py` (wiring).

## Undo of a drag was slow too (2026-11-30, from the first log after the hold)

Log `logs/lspri-20261130-002400-43352.jsonl` (run with the hold): dragging is faster (`ExperimentPlanModule.move_edge` p50 82 ms, was 563), but **undo stalled the window for 3.0, 6.4 and 3.9 s**: `UndoManager.undo -> _BatchCommand.undo -> FunctionCommand.undo -> ExperimentPlanModule._set_state -> steps_changed -> table repaint`. A drag is one batch holding one command per mouse move, and each command restores a whole snapshot, so undo replayed all of them (28 - 109 moves) and each redrew the table.

Fix: `FunctionCommand(merge_key=...)` (`undo/manager.py`): inside a batch, consecutive commands with the same non-None key merge into one (first `undo_fn`, last `redo_fn`). Only for snapshot commands; `ExperimentPlanModule._commit` opts in (`merge_key=self`); every other command (ROI, mask, ...) is unchanged. Tests: `UndoMergeTest` in `test_lspri_rewrite_edit_menu.py`, two drag-undo tests in `test_lspri_plan_module.py`. Expected: one undo = one `steps_changed` (a single table repaint, roughly 0.1 - 0.7 s per the log's `roi_table.rebuild`), not measured in the app yet.

Still open, from the same log: `sensorgram.steps_refresh` 62 ms per mouse move (122 calls, 7.6 s) is now the biggest per-move cost of a drag; the table's own catch-up after a drag or undo is one pass of `roi_table.rebuild` (p50 118 ms).
