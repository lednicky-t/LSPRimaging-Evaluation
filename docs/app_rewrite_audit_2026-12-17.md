# Audit of `app_rewrite.py` (the app's wiring), 2026-12-17

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Read-only audit of `src/lspr_imaging_app/app_rewrite.py` (2,548 lines, every line read). Nothing changed yet. Trigger:
`tests/unit/test_lspri_panel_size_budget.py` fails (2,548 lines, budget 2,545) since eva `ecfd601` (File > Export > Dataset as
OME-Zarr... added 7 lines). The maintainer asked for a whole-file audit rather than a 3-line trim.

## Checked and fine

- **Session restore**: blank first, autosave suspended during the restore, off for a root until its load is applied and kept off
  after a failed or cancelled load; `wait_until_written` before reading a root back; a late load result for a session already left
  is dropped. `dataset_cleared -> session_coordinator.unbind` is connected before any module that clears itself (comment at 871 is right).
- **Session carry** leaves out the spectral correction and the position correction: both deliberate and recorded
  (`spectral_correction_2026-11-20.md` line 142, `corrections_unification_plan_2026-12-06.md` line 301). Only the call site is silent (S2).
- **Per-dataset ranges**: `last_dataset_folder` is written from `ds.home` and connected before the highlight / display range restores,
  which compare with `ds.home`, so the saved range and the dataset match.
- **Out-of-date inputs** (`_wire_analysis_scan`, 1305-1309): geometry, mask, corrections, background, ROI geometry and renumbering,
  frame roles: the cell-hash inputs. Formula / fit / metric settings are left out on purpose; a link change only re-pairs.
- **Task indicator**: every task that reports progress has a Cancel entry (the dataset module emits two ids, both present).
- **Floating S_bulk / LbL plots** follow group edits: those emit `cosmetic_changed` ("regroup"), which both plots listen to.
- **Quit order**: the trace store shuts down after the panels; the session flush and window-state save come before
  `hide_windows_when_quitting`; the undo menu disconnects from the shared undo manager when its window goes.
- **Hidden panels**: the four display docks feed their `HiddenPanelGate`s; the out-of-date check follows Spectra and Sensorgram.
- No unused imports; every top-level function is used.

## Bugs

### B1. A live theme switch leaves the Histogram in the old theme

`_wire_theme_menu.switch_theme` (374-406) refreshes the Image, ROI table, Log, Spectra and Sensorgram panels, the docks, the Dataset
Manager and the three floating plots. **The Histogram is not in the list**, and `HistogramPanel` has no `refresh_theme` that would
forward it. `HistogramPlot.refresh_theme` (`panels/histogram/plot.py` 442) says it is "called once at construction and again on every
live theme switch", but nothing calls it a second time (grep: its only caller is its own constructor). After View > Theme > Bright,
the Histogram keeps the dark plot background, range readout, cursor readout and export button until the app restarts.

Smaller, same gap: the Data checks window (`CheckReportWindow.refresh_theme`), if open during the switch, keeps the old colours until
its next redraw. (The Position window re-themes itself each time it is shown, so it is fine.)

Fix: `HistogramPanel.refresh_theme()` forwarding to its plot, and the Histogram and `CheckReportWindow` added to `switch_theme`.
Test: switch the theme on a built window and check that the Histogram plot's background follows. Static finding: not seen by eye.

### B2. The 20 s fallback starts the scan's worker processes while the app is still loading

`_wire_startup_calculation` (1478-1498): the workers start when the start-up has finished, or after `LAUNCH_POOL_FALLBACK_MS` (20 s)
"if nothing was being loaded" (its docstring, 249-250). The timer's handler only checks whether the ROI-table calculation is running.
It does **not** check `startup.is_running()`. So a launch that takes longer than 20 s (a large dataset, a slow disk; the measured
launch on the maintainer's machine was 17 s) starts seven worker processes (~8 s of imports) in the middle of loading. This is the
slowdown the delay exists to prevent (11 s instead of 1.2 s, 2026-11-11). The same happens when a dataset is opened by hand within 20 s
of a launch that did not reopen one.

Fix: `start_pool_when_free` also waits while `startup.is_running()`. The tracker's `task_finished` already calls it again when the
start-up ends. Test: a tracker still running at the fallback gives no start; its end gives one. Serves priority 5 (performance).

## Small

- **S1 Stale text.** 2167-2169 "same reasoning as the reference-frame reset just above" (there is none). 880-882 "the Workflow panel's
  Mask section" (retired 2026-11-11). `_build_dock_layout` docstring "Ctrl+1..6" (five docks: 1..5). `_wire_analysis_scan` keeps
  an unused `startup` parameter "for the callers" (one test passes it). 980 `step_table =StepTableModule`.
- **S2 Session carry call site** (944-947): passes nine modules by position and two by keyword, and says nothing about leaving out
  the spectral and position corrections. A one-line comment naming the two design records.
- **S3 Help menu found by its text.** `_wire_about` and `_wire_log_console` look for the menu titled "&Help"; `_build_menu_bar`
  makes it but does not return it. Return it, pass it.
- **S4 A rejected saved layout is not logged.** `restoreState` returns False when the layout version changed (the default layout is
  then built); a log line would explain a layout that "reset itself".
- **S5** The plots' export-context tuple is built twice (2240-2243 and 2249).

## Size: what belongs in a file of its own

The size test asks for "a wiring helper module next to it" (the pattern of `launch_wiring.py`, `position_effect_wiring.py`). Candidates,
largest first:

| Block | Lines | New home | Note |
|---|---|---|---|
| Session wiring: `capture_session`, `apply_session`, frame naming, `_build_session_autosave`, `_wire_session_coordinator` | 449-801, ~350 | `session_wiring.py` | Tests and `tools/analysis_stage_timing.py` import `capture_session` / `apply_session` from `app_rewrite`: keep them importable from there (re-export), no test change. See D1. |
| Dock layout: `_DOCK_LAYOUT_STATE_VERSION` + its history, `_build_dock_layout`, `_wire_roi_table_title`, `_restore_window_state` | 204-246, 1826-1976, ~190 | `dock_layout.py` | Pure move. |
| Floating S_bulk and LbL plot wiring | 1690-1823, ~135 | `panels/sensorgram/floating_plots.py` | The two functions are near copies (groups, group lines, calculate, show / close); written once: ~85 lines. |
| Preferences: `_wire_preferences`, `_screen_resolution_sizes` | 2352-2484, ~135 | `preferences_wiring.py` | Takes the settings writer's `persist` as a callable. |
| Theme menu | 327-409, ~85 | with B1's fix | Optional. |

Moving the first three takes the file to ~1,850 lines. The budget is then **lowered** to the new size (the test's own rule), so it
keeps catching growth.

## Decisions for the maintainer

- **D1 Session wiring arguments.** The four session functions each take the same 14 modules, passed by position in five places
  (638, 733, 929, 935, 944). A small frozen bundle (`SessionParts`) would replace the lists, and a forgotten module could no longer
  slip through as `None`. It changes the signatures that 5 test files and one tool call. (a) Move only, signatures unchanged;
  (b) move and bundle, updating those callers. Recommendation: (a) now, (b) only if a 15th module is ever added.
- **D2 How much to move now.** (a) Session wiring + dock layout + floating plots (recommended: ~-700 lines, budget lowered);
  (b) all five blocks; (c) only enough to pass the budget (not recommended: the next feature fails it again).

## Decisions and built (2026-12-17)

Maintainer: "D1: do what is better in the long run ... do it once and correctly. D2: do all." (The stance is now in the root
`CLAUDE.md`, "Long-run solutions, done once and correctly".)

- **D1 (b)**: the session modules travel as one keyword-only `SessionParts` (`app_wiring/session.py`); `capture_session`,
  `apply_session`, `build_session_autosave` and `wire_session_coordinator` take it. The carry takes `carried_parts(parts)`, which names
  and explains the two parts it leaves out (S2). `_Modules.session_parts` holds the app's. Callers import from the new modules
  directly (no re-exports from `app_rewrite`); 5 test files and `tools/analysis_stage_timing.py` updated. The tool keeps restoring
  exactly the parts it restored before, now spelled out in the call. Noted there: it never restored the position correction, so a
  session with the correction on is timed and checked without it (a property of the tool, not changed here).
- **D2, all five blocks moved**: a new package `app_wiring/` (its own import layer, directly below `app_rewrite`, `.importlinter`
  updated) holds `session.py`, `dock_layout.py`, `preferences.py`, `theme_menu.py`; the floating S_bulk and LbL plots are
  `panels/sensorgram/floating_plots.py`, with their shared code written once. `SettingsWriter` moved to `storage/app_settings.py`.
  `app_rewrite.py`: 2,548 -> 1,597 lines, 48 -> 30 functions; budget lowered to 1,645 / 31.
- **B1**: the theme switch no longer lists panels by type. `theme_menu.themed_parts` takes every dock and its panel (new
  `PanelContainer.content`) and every window parented to the main window, each once. Only direct children count as windows:
  the pop-up pickers inside panels take `refresh_theme(theme)` from their owners. `HistogramPanel.refresh_theme` forwards to its plot.
  Tests: `test_lspri_view_menu.py` `ThemeSwitchTest` (every panel and window reached; the Histogram background follows a switch).
- **B2**: the fallback also waits while `startup.is_running()`. Test: `test_lspri_step_table.py`
  `test_the_fallback_does_not_start_the_workers_while_the_start_up_is_still_running`.
- **S1** stale texts fixed, `startup` parameter removed. **S3** `_build_menu_bar` returns `MenuBar(file, edit, view, help)`;
  Help entries (`panels/help_menu.py`, Log Console, About) take the menu. **S4** a rejected saved layout is logged (INFO).
  **S5** one export-context tuple.

## Tools follow the app's transforms (2026-12-17, approved: "yes do it all")

Found while moving `apply_session`: `tools/analysis_stage_timing.build_modules` (used by ~25 tools) never restored the position
correction, and the reference side (`tools/reference_inputs.py`, `scan_golden_check.py`, the timing tool's frame stage) read
transforms from `ChromaticModule`, against the rule "transforms come only from `CorrectionsModule`". So the golden check never
covered the position-correction path; with the correction off the two give the same matrices, so nothing was wrong yet.

- `build_modules` restores the whole session as the app does, except the spectral correction (display only; its table is read
  from the session folder on its own thread).
- `reference_inputs.py`, the timing tool's frame stage, `feature_map_lab.py`, `roi_feature_lab.py` and the 21 tool-built scan
  inputs (`chromatic=modules.corrections`, as `app_rewrite.analysis_scan_source`) use `CorrectionsModule`.
- Left on `ChromaticModule` on purpose: `corrections_bench/a1_scan_variants.py` (composes its own CC + PC variants; comment
  added). Left as history: `roi_tuning_lab/` (retired feature).
- Why this is bit-identical with the correction off: `CorrectionsModule.affine_for` returns the chromatic matrix itself, and its
  `affine_between` is the same composition as `ChromaticModule.affine_between` (`mask_affine_for` = the chromatic matrix).
- `scan_golden_check.py --synthetic-position` (new, in memory only, like `--synthetic-timeline`): switches on a position correction
  of up to 1.2 px and 2 mrad per cube, so the correction path is checked on any session.
- **Check on real data** (LbL dataset, `images_1275x799_314x27_c80IZ_u16.ome.zarr`, session `2026-10-22_172035`: 161 ROIs, chromatic
  correction on, no position correction saved; 3 cubes x 6 ROIs x 26 wavelengths x 2 sides = 936 values):

  | Run | Identical pixel counts | Largest relative difference of a mean | Problems |
  |---|---|---|---|
  | Before (committed tools), correction off | 858 / 936 | 5.80e-08 | 156 |
  | After, correction off | 858 / 936 | 5.80e-08 | 156 (the same) |
  | After, synthetic correction on (274 matrices, mask offsets -1..+1 px) | 858 / 936 | 5.39e-08 | 156 (the same kind) |
  | Deliberately wrong: scan with the correction, reference without | 373 / 936 | 9.08e-03 | 1,211 |

  Before = after with the correction off; with it on, scan and reference agree; and the check would catch a mismatch.
- **Found, not changed (pre-existing):** all 156 problems are the session's one *reference* ROI (row 160), ring side only (26 wavelengths x
  3 cubes x count and mean). Since 2026-11-18 the scan measures a reference ROI as one region with no ring (`lspri-scan.md`); the
  reference implementation `compute_cell` still gives it a ring. Every sample ROI agrees. The golden check should learn the
  reference-ROI rule (or `compute_cell` should); a decision for the maintainer, since it touches the reference implementation.
- **Fixed 2026-12-17 (later the same day): `compute_cell` learned the reference-ROI rule** (`analysis/tasks.py`): a reference ROI has no
  ring, its region loses every sample ROI's aperture in `exclude_all_sample_rois` mode, its value is the sample side (the reference side
  stays NaN), only its region is judged for coverage, and the exclusion union is made of sample ROIs only (a reference ROI's region takes
  nothing from a ring). The reference implementation now states the same rule as `frame_reduce`, so no checker special-cases it.
  `compute_cell` stores nothing in the app (reference only), so no `SCAN_ALGORITHM_VERSION` bump. Pinned by
  `tests/unit/test_lspri_compute_cell_reference_roi.py` (fails on the old code). Golden check, same LbL session: **936 / 936 counts,
  5.80e-08, MATCH**; with `--synthetic-position`: 936 / 936, 5.39e-08, MATCH. The 78 values not compared are the reference ROI's empty
  reference side.
