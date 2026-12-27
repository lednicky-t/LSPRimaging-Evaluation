# Window not responding: GUI-thread stalls on the LbL session (2026-12-26)

> **Status: open.** Fix 1 (decimals pass) and the plot-window legend built 2026-12-26 (unseen in the app); the selection restore built 2026-12-27 (own row selection: in
> the app 12-18 s -> 29 ms); opening the groups 3 s -> 0.6 s built 2026-12-27 (offscreen; in-app unmeasured); the 450 ms paints are open, see the last two sections.

Data: LbL OME-Zarr `images_1144x865_1973x27_c88FZ_u16.ome.zarr`, session `2026-12-23_163051` (3,754 ROIs, 136 groups, 1,996 Sensorgram lines, 240 plan steps, 243 step columns; **all 3,754 ROIs selected, selection locked**).
Logs: `apps/LSPRi/eva/logs/lspri-20261225-{190701,212005,215141}-*.jsonl`. Every finding below repeats in all three runs. The `gui.stall` records come from the
GUI-stall watchdog (`applog/gui_stall.py`): what the GUI thread was doing while it did not answer.

## What blocks the window (run 21:51, start-up done at 94 s)

| # | When | Stall | Where (stack) | Cause |
|---|------|-------|---------------|-------|
| 1 | after "statistics" are computed (step table done, 151 s) | **32 s** (42 s later in the same run, 5 s in others) | `StepTableModule._with_excess` -> `ExperimentPlanModule.step_by_ref` -> `EffectiveStep.ref` -> `plan.state.measured_ref` | `RoiTreeModel._refresh_decimals` asks for **every** step cell (1,710 rows + 136 groups x 243 columns = ~450,000 cells). Each cell calls `step_by_ref`, a linear search over 240 steps that builds a new ref tuple per step: ~100 million tuple builds. Also `row.stamp == stamp` compares settings dataclasses per cell (`analysis.settings.__eq__`). |
| 2 | ROI table rebuild after the session loads (26 s) and again at 94 s | **18 s + 15 s** | `RoiTablePanel._apply_selection_to_view` -> `selectionModel().select(...)` (`select_ms` 11,500-17,500) | Re-applying the selection of 3,754 ROIs. Qt keeps one selection range per run of rows *under one parent*, so 136 groups give at least ~270 ranges; Qt's work on them calls our Python `parent()` / `index()` / `flags()` hundreds of thousands of times. |
| 3 | every repaint of the ROI table, all session long | **~450 ms each** (median 476 ms, max 1.9 s; was ~170 ms before the grid move) | `RoiTreeView.drawRow` -> Qt `isSelected` -> `RoiTreeModel.parent`; `_draw_locked_selection_frame` | Qt answers "is this cell selected?" by testing every range, and each test calls `parent()` in Python twice. ~270 ranges x ~750 visible cells = ~400,000 Python calls per paint. During start-up the table repaints about every 0.5 s, so the window is blocked ~90 % of that time. |
| 4 | Sensorgram's first draw (79 s) | **9 s** | `_Legend.add_entries` (legend of 1,996 lines); `prepare` 3.3 s, `steps_refresh` 1.5 s | A pyqtgraph legend row per line; the layout grows with every row (quadratic). 1,996 rows cannot be shown anyway. |
| 5 | opening the LbL plot window (run 21:20) | **18 s, 61 s** | `LblPlotWindow.redraw` / `_draw_line` / `fill_legend` | Same legend cost plus one draw per line for 1,996 lines. |
| 6 | out-of-date check result | 1-2 s | `RoiStaleness.cubes` | Smaller; look at after the above. |

Not a stall: loading the scan, pairing and computing traces run on worker threads (`scan-results-*`, `sensorgram-compute`, `step-table-compute`).

## Proposed fixes (engineering priority: 6, GUI responsiveness; none changes a computed or stored number)

1. **Plan step lookup by dictionary.** `ExperimentPlanModule.step_by_ref` uses a `{ref: step}` index built once per applied plan (next to `applied()`'s cache). Also take the per-cell "is this row current" test out of the loop (once per row per stamp). Expect #1 to drop from ~30 s to roughly 1-3 s. Then decide whether the decimals pass (~450,000 cells on the GUI thread) should move into the step-table worker, which already has the numbers.
2. **Selection without per-range cost (#2, #3).** Options, to decide:
   - (a) The table paints "selected" from our own set of selected ROI ids (`SelectionModule`, O(1) per row) and Qt's selection model holds only the current row. Removes both costs at their root; touches how every table gesture (click, Shift, Ctrl, rubber band) reaches `SelectionModule`. Larger change.
   - (b) Keep Qt's selection; skip re-applying it when it is unchanged, and cache `isSelected` answers per paint in our own drawing code. Cheaper, but Qt's own `drawRow` still pays per range, so #3 stays at roughly half.
3. **Legend cap (#4, #5).** Above N lines (for example 50) the legend shows one row "1,996 lines" instead of one row each. A visible behaviour change: needs the maintainer's yes and a number.
4. Find what repaints the ROI table every ~0.5 s during start-up (worth doing even after 2).

## Measured and built (2026-12-26)

Benchmarks are scratch scripts with the real classes at the session's size (1,710 ROI rows, 240 steps, 243 columns; 3,754 ROIs in 136 groups for the table).

**Fix 1, built.** The decimals pass went from **51 s to 0.24 s** (no RI table, as this session) with **identical values**: every spread equal bit for bit to the cell-by-cell
path, same decimals, in SD and SEM modes; pinned by `test_lspri_step_table.py` (unit `RowSpreadsTest`, integration `test_the_spreads_for_the_table_decimals_are_the_spreads_of_its_cells`).
What changed:
- `ExperimentPlanModule._step_lookup`: steps by `ref`, their RI and the S_bulk steps, made once per applied plan and RI table (`step_by_ref`, `ri_of_step`, `bulk_steps`).
- `RowNumbers._positions` / `has` / `spreads`: a step's position by dictionary, and a row's SDs / SEMs as one array.
- `StepTableModule._stamp` (one present stamp object) and `_is_current` (each row-stamp / present-stamp pair compared once).
- `RoiTreeModel._table_decimals` asks `StepCells.spreads` for every cell at once outside the excess modes (the excess modes still go cell by cell: with an RI table and
  S_bulk set ~135 µs a cell, a minute for this table; open). The comparison and S0 columns are read cell by cell: ~1.2 ms per row with an RI table.

**Legend.** The Sensorgram's 9 s legend is the user's **Show** setting (`sensorgram/legend_mode = show`), which names every line on purpose: left as it is. The LbL and S_bulk windows
ignored Auto's limit (their Auto named all 1,996 lines, against the Legend menu's own tip): they now follow the Sensorgram's rule (`plot.legend_names_lines`, `plot.fit_legend`).
The LbL window's 61 s stall is mostly drawing 1,996 lines (`LblPlotWindow._draw_line`), not the legend: open.

**Selection restore (finding 2): probably accessibility, not the selection's size.** Offscreen the same restore (3,754 ROIs, 137 ranges) takes **71 ms**; in the app 12-18 s. Qt's
`QTreeView::selectionChanged` lists every selected *cell* (`QItemSelection::indexes()`: ~940,000 here, each through the Python `index` / `parent` / `flags`) to tell a screen reader,
but only while Windows accessibility is active (any UI Automation client), never offscreen. The stall samples (`index` / `parent` / `flags` under `select`) fit. PyQt6 has no
`QAccessible`, so this is inferred, not shown. A small fix: `RoiTreeView.selectionChanged` repaints the changed region itself instead of calling Qt's (a screen reader then hears no
"selection added"). The maintainer chose the longer fix instead (2a): the table keeps its own selection and Qt's holds none. Plan:
`roi_table_own_selection_plan_2026-12-26.md`. **Built 2026-12-27**: the rebuild's `select_ms` offscreen 76 -> 9 ms, a selection change 488 -> 9 ms (numbers in the plan's
step 7). Whether the in-app 12-18 s are gone is shown only by the next real start-up's `roi_table.rebuild` record.

**Paints (finding 3): not the selection.** Offscreen one paint is 125 ms with nothing selected, 145-173 ms with all 3,754 selected and locked: ordinary drawing (~560 cells
through the delegate). The app's 450 ms has another cause not reproduced offscreen (candidates: frozen columns scrolled sideways, display scaling, accessibility). Next: a
sampling profile of the running app (`py-spy` without `--native`). The repaint about every 0.5 s during start-up is not found either.

## In-app start-up after the own selection (2026-12-27)

Log `apps/LSPRi/eva/logs/lspri-20261227-102103-14908.jsonl` (start-up done at 47 s). The selection restore is gone: the rebuild's `select_ms` is **29 ms** (was 12-18 s).
The GUI-thread stalls left, longest first:

| Stall | When | Where | Status |
|-------|------|-------|--------|
| 3.5 s | 11-14.7 s | `RoiTablePanel._expand_all` -> Qt `expandAll` -> `RoiTreeModel.index` (rebuild `view_ms` 2,934) | **built**, below |
| 4.1 s | 6.6-10.8 s | session restore (plan, step columns, export tab); 4 samples in different places, no single owner | open: **not the restore itself**, see the next section |
| 0.9 s, twice | 51 s, 107 s | `RoiStaleness.cubes` | open (finding 6) |
| 0.5-0.8 s, several | | `sensorgram.draw` (`prepare` 0.46 s, plan bars 0.2 s) | open |

Not on the GUI thread but long: scan pairing 30 s, out-of-date check 32 s, step table 27 s, dataset file statistics 29 s.

**Opening the groups (built 2026-12-27).** Qt works out each row's height by asking the model for an index of every *shown* column from the first one on screen to
the last; `layout_pass` already made the delegate answer for one step column only, but Qt still called the Python `index()` ~990,000 times (3,754 rows x ~250 columns,
~3 µs each). Qt skips a hidden column before it asks, so `RoiTreeView.step_columns_set_aside` hides the shown step columns but the first one on screen around `expandAll`
and shows the same ones again. Offscreen at this session's size (3,754 ROIs, 136 groups, 243 step columns):

| Table | Before | After | `index()` calls |
|-------|--------|-------|-----------------|
| at the left edge | 2,982-3,380 ms | 590-630 ms | 988,453 -> 42,940 |
| scrolled halfway sideways | ~1,470 ms | ~660 ms | 509,860 -> 47,341 |

Same picture (pixel hash), row heights, sideways scroll, column widths and shown / hidden state, and fit-to-content mode as before. The trial caught two things a picture
does not show, both handled: (1) the sideways scroll was clamped to the narrowed table (the scroll goes to the left edge before the columns are hidden and is put back
after `updateGeometries`); (2) a column shown again comes back as a `sectionResized`, which the step controls took as the user's drag: fit-to-content switched off and a
manual width was saved (the panel ignores those while `is_laying_out()`). Pinned by `test_lspri_roi_table_performance.py` `LayoutPassTest` (fails with either fix taken
out). The ~0.6 s left: Qt's own layout 0.24 s, ~35,000 delegate `sizeHint` calls for the fixed columns 0.4 s.

## The "session-restore" stall is not the restore (2026-12-27)

Four more start-ups (logs `lspri-20261227-12{2305,2536,3149,3605}-*.jsonl`): the stall right after the dataset opens lasted 4.95, 1.2, 1.27 and 1.2 s (4.1 s in the
morning run). What was found:

- **The restore's own work is small.** New DEBUG records `session.restore_started` and `session.restore_applied` (`app_wiring/session.py`, one stage per module
  and per step) on the 12:36 run: **81 ms** before the load (lock file 12 ms, the plan 29 ms) and **153 ms** after it (the plan 68 ms, ROIs 23 ms, ROI selection
  14 ms). The 1.2 s stall (7.0-8.2 s) lies *between* the two, while `session-load` reads the session on its thread.
- **The session file is not it:** `session.json` is 3.9 MB, `json.loads` 54 ms.
- **The GUI thread cannot run Python then, nor can the stall watchdog.** The watchdog samples every 100 ms when it gets the interpreter lock: in the 3.5 s
  `expandAll` stall (Python on the GUI thread, the lock handed over every 5 ms) it took 29 samples; in the restore-time stalls 4 samples in 4.1 s, 4 in 4.95 s,
  4 in 1.27 s, 4 in 1.2 s. Something holds the interpreter lock for long stretches. Candidates running then: `Thread-2` (dataset), `export-shape-probe`,
  `scan-results` (reads `scan.h5` through h5py, which keeps the lock while it reads), `session-load`, the Sensorgram pool start, and garbage collection
  (215 collections in those 5 s, 429 ms, the longest 141 ms; `gc.freeze` then froze 1,023,087 objects). Not shown which.
- **py-spy cannot time this app on Windows.** Attached to the one process it fell 35-47 s behind (about 50 threads); with `--subprocesses` it leaves a hole when
  the worker pool starts; `--gil` mode's chrometrace merges samples across gaps (2.1 s of lock time for 1.2 s of work in a test) and its time stamps were off by
  ~10 s. Its stacks within a stretch are still right: the GUI thread's own share during a 1.2 s run was Qt work (`dataset_info_bar.refresh` making labels
  visible re-lays the window, 0.5 s; style-sheet refreshes; setting the step columns), plus `session_index.json` and the session lock file read on the GUI thread.

Next: let the watchdog name the other threads too (`sys._current_frames()` gives every thread's stack at each sample; the `gui.stall` record would carry the
commonest place of each busy thread), so the next stall says who held the lock.

**The watchdog now names the other threads (built 2026-12-27).** Each `gui.stall` record carries `threads` (the busiest other threads, each with its
commonest place; waiting threads left out) and `watch_gap_ms` (the watching thread's longest wait between two looks: ~100 ms = it ran freely). First run
(`lspri-20261227-124855-3140.jsonl`): the restore-time stall of 1,205 ms had **`watch_gap_ms` 671**: something held the interpreter lock ~0.7 s in one
go. Working then: `scan-results-load` in h5py reading the scan header (`scan_store._header_of:280`, x2) and `scan-file-line` in `Path.exists` (x3). Read
alone, that header (`state/cell_hash` 59 MB + `state/recipe_id` 30 MB, uncompressed, one chunk per cube) takes 79 + 46 ms and lets a 10 ms ticker thread
run (longest wait 11 ms; the file was probably in the disk cache): so not proven. The other stalls of that run had `watch_gap_ms` ~100: the GUI thread's own
work (table rebuild, Sensorgram plan bars, staleness, decimals). Next start-ups will show whether the 0.7 s hold repeats with the same threads.
