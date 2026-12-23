# LSPRi Evaluation: maintainability audit, second pass (2026-12-22)

> **Status: open.** Left: `RoiToolbox` / `RoiTablePanel` tests on public names (design awaiting approval: `roi_table_panel_split_design_2026-12-23.md`). Canvas items, the other long methods and the science-function check (golden MATCH, left long on purpose) done 2026-12-23. All open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Maintainer asked for "a deeper code audit, to make it more maintainable and easier to inspect for AI". Read-only: nothing in the code was changed. Measured with two
AST/token scripts (static only; no coverage, mypy or radon run). Follows `maintainability_audit_2026-11-01.md` (items A-E there).

## 1. Seven weeks of growth

| | 2026-11-01 | 2026-12-22 |
|---|---|---|
| source | 351 modules, 81.7k lines | 616 modules, 123.7k lines (+51 %) |
| LSPRi tests | 196 files, 54k lines | 398 files, 91k lines |
| docs | 102 files, 2.2 MB | 213 files, 3.2 MB (173 with a date in the name) |
| `RoiToolbox` (`roi/toolbox.py`) | 1,496 lines, 69 methods | 2,057 lines, 114 methods |
| `RoiTablePanel` | 992 lines, 75 methods | 1,386 lines, 100 methods |
| `ImagePanel` | 3,492 lines, 178 methods | 1,858 lines, 117 methods (split done 11-02 / 11-15) |

The two classes the first audit named as "next after ImagePanel" grew by 40-60 %. `SensorgramPlot` (107 methods) and `ExperimentPlanModule` (88) are new to the top.

## 2. What is healthy (do not "fix")

- Layering is enforced (`lint-imports`), size budgets exist, only 39 function-level imports of the app's own modules (`panels/menu_icons.py` 12 of them).
- **Broad `except Exception` (140)**: the ~40 that neither log nor re-raise are nearly all labelled fallbacks (`# noqa: BLE001 - <reason>`), e.g. decoder fallbacks in
  `plane_reader.py`, shutdown paths in `analysis/scan_pool.py`, `applog/setup.py`; the `error = exc` ones hand the exception to the GUI thread. Not a finding.
- Docstrings: 24k of 124k lines; function median 7 lines, 90th percentile 25.

## 3. Findings, most costly first

**F1. Tests are tied to private names.** About 2,520 accesses like `panel._x` in the LSPRi tests (largest files: `test_lspri_rewrite_roi_table_panel.py` 129 KB,
`test_lspri_rewrite_image_panel.py` 113 KB, `test_lspri_sensorgram_view_tab.py` 108 KB). Every split of a big class breaks dozens of tests that test nothing wrong,
which makes splits expensive and tempts "move code but keep names". Proposal: new tests use public methods / signals only; when a class is split, its tests move to
the new object's public face in the same piece of work.

**F2. `ImagePanel` is split in files, not in ownership.** `panels/image/ribbon_build.py`, `canvas_build.py`, `navigation_build.py`, `layers_build.py` reach
into the panel ~560 times and assign 60 of its private fields (`panel._mask_tab = MaskTab(...)`). The file docstrings say so honestly ("a first step"). For a reader
(human or AI), `panel.py` no longer shows where its fields come from. Next step already designed: seam 3 of `image_panel_split_investigation_2026-11-15.md`
(a navigation-bar object that owns the sliders, strips and slider ribbon). Do it together with F1 for `test_lspri_rewrite_image_panel.py`.

**F3. Background tasks with their own thread machinery.** `threaded_task.py` exists so that cancel, "exactly one `task_finished`" and "drop a result from an old
dataset/session" live in one place. 11 tasks use it; 6 do not: `image_tools/chromatic_auto_task.py`, `panels/image/wand_task.py`, `roi/array_find_task.py`,
`roi/stripe_find_task.py`, `selection/reference_auto_task.py`, `storage/session_carry_task.py`. Array/Stripe find are two-phase (search, then build), so
`ThreadedTask` may need a small extension first. Serves priority 1: a stale-result bug fixed in `ThreadedTask` is not fixed in these six.

**F4. Long functions (38 of 120+ lines).** Three kinds, different risk:
- *Plumbing* (best first): `dataset/io.py` `_export_ome_zarr_dataset_to_path` **373** (export writer; split into named stages, prove bit-identical output),
  `app_rewrite.py` `build_main_window` 225 / `_build_modules` 154 / `_wire_analysis_scan` 140, `app_wiring/session.py` `wire_session_coordinator` 159,
  `analysis/scan_jobs.py` `build_scan_plan` 155.
- *Widget constructors* (low risk, cosmetic): `SensorgramPanel.__init__` 277, `SpectraPanel.__init__` 248, `HistogramPlot.__init__` 190, `PreferencesDialog.__init__`
  186, `ViewTab`/`ExportTab.__init__` 164, `LogPanel.__init__` 154. Split into `_build_<section>()` methods in the same class.
- *Science* (only with the golden check, `tools/scan_golden_check.py`): `analysis/tasks.py` `compute_cell` 263 (the reference; long on purpose, leave it),
  `image_tools/mask/transient_scan.py` `scan_transients` 232, `analysis/scan_task.py` `ScanTask._compute` 183, `analysis/frame_reduce.py` `reduce_frame` 132,
  `analysis/scan.py` `scan_cubes` 130.

**F5. History inside the code.** 2,348 dates and ~1,660 history phrases ("was", "moved from", "retired", "ported") in source comments and docstrings. Most in
`storage/session.py` (46 dates), `app_rewrite.py` (45), `panels/sensorgram/panel.py` (38), `panels/image/panel.py` (37), `roi/toolbox.py`, `panels/sensorgram/plot.py`.
An AI reads all of it on every visit, and outdated statements hide in it (the first audit found 123 such). Proposal: a comment says what the code does now and
why; the story goes to the commit and the dated doc. Trim file by file in comment-only commits (no behaviour change, easy to review).

**F6. Docs: current truth and history are mixed.** 213 files, 173 dated, 53 audits/investigations/plans; `docs/README.md` is 37 KB. The README already warns
"they are not a current status". Cheapest fix that helps most: one status line at the top of each doc (`Status: current reference` / `done, history` / `open`),
and the README split into "Current reference" (≈15 docs: architecture, formats, methods, coordinate spaces, glossary) and "History". Moving files into folders
would break links in rules and memory; not proposed.

**F7. Code only tests keep alive.** `roi/detection.py` (483 lines, `detect_rois` 135) and `domain/ignored_pixels.py` (46) are imported by no app module,
only by `test_lspri_roi_detection.py`, `test_lspri_rewrite_nan_handling.py`, `test_lspri_roi_metrics_refresh.py`. Decision needed: delete (with their tests) or
keep as library. `analysis/tasks.py` also shows as "nothing imports it" in `tools/import_reachability.py`, but it is the golden reference used by tools and tests;
the tool could list it as "reference" so it does not look dead. `panels/image/tuning_tab.py` is kept on purpose (see its docstring).

**F8. Small, cheap.**
- 5 modules over 30 lines lack a module docstring, including `dataset/io.py` (1,619 lines): also `domain/exclusions.py`, `gui/app_theme.py`,
  `processing/reference_selection.py`, `roi/detection.py`.
- 2,018 of 5,049 public functions lack a docstring (many are one-line Qt accessors; low value).
- "rewrite" still in 74 test file names and `app_rewrite.py` (the rewrite ended 2026-10-29). It makes a reader look for a non-rewrite version. Renaming is churn;
  `APP_SETTINGS_SCHEMA_NAME` must not change without migration. Optional.

## Done 2026-12-22: F7 (maintainer's go)

Checked first: no app module, tool, other app, shared package or entry point imports either file (only three umbrella tests). Deleted `roi/detection.py`,
`domain/ignored_pixels.py`, `tests/unit/test_lspri_roi_detection.py`, `tests/unit/test_lspri_roi_metrics_refresh.py`; removed the class
`TestDetectionIgnoresInvalidPixels` from `test_lspri_rewrite_nan_handling.py` (its other 12 tests pass); removed `roi.detection` from the umbrella
`.importlinter` (5 contracts kept); fixed the comments naming `ignored_pixel_mask` (`analysis/tasks.py`, `image_tools/background/estimate.py`) and the
stale `RoiToolbox.detect_rois` / `roi/detection` mentions in `.claude/rules/lspri-scan.md`. The NaN rule itself is still covered where it is used: the
background estimate excludes non-finite pixels (`estimate.py`) and `TestIgnoreMaskDoesNotTouchTheImage` pins it.

## Done 2026-12-22: F8, F3, F4 plumbing ("do all items")

**F8.** Module docstrings added to `gui/app_theme.py`, `domain/exclusions.py`, `processing/reference_selection.py`, `dataset/io.py`.

**F3.** Five of the six tasks now run on `ThreadedTask`: `ChromaticAutoDetect`, `ArrayFindTask`, `StripeFindTask`, `ReferenceAutoFind`, `SessionCarry`
(public API unchanged). What `ThreadedTask` needed for them:
- each run has a serial, and a result from an earlier run is dropped;
- `expected_errors`: errors a task expects (e.g. `FinderError`) fail the run with their own text and no crash log;
- `_supersede_run()`: a new request ends the running one at once;
- `abandon(reason)`, which shares the stale-run path with `invalidate()`;
- a result can be held until it may be installed (`_may_install_now` / `_retry_held`); chromatic waits for an open undo batch or replay.

The quick second phase of Array / Stripe find (building the ROIs) uses the new `newest_request.py` `NewestRequestRunner`: only the newest request's
answer is delivered. Note for later code: `ThreadedTask._release` runs **before** `_on_result` (now in its docstring): SessionCarry lost its export stats
when its stats were cleared in `_release`. 14 new tests: `tests/integration/test_lspri_threaded_task.py`.
`panels/image/wand_task.py` stays as it is, on purpose. It answers a canvas click within milliseconds and is not a status-bar task: no progress,
no Cancel, no `task_finished`. Moving it would add an indicator row for every click.

**F4 plumbing.**
- The OME-Zarr export moved out of `dataset/io.py` (1,619 → ~830 lines). The writer is now `dataset/ome_zarr_export.py`, split into named stages
  (`_plan_export` → `_create_array` → `_write_shards` → `_write_metadata` → `_export_experimental_data`, plus the `_ExportPlan` record). The
  summary/naming helpers are now `dataset/ome_zarr_export_summary.py`.
  - Check: every file of the exported tree was hashed for 5 configurations (integer / float, frame, compression, several cubes): **identical** to
    the old code, before and after the split.
- `app_rewrite.py` went from 1,640 to 1,188 lines. Moved to `app_wiring/`:
  - `modules.py`: `AppModules`, formerly `_Modules`, plus `analysis_scan_source`;
  - `analysis_scan.py`: `wire_analysis_scan`;
  - `signal_map.py`: `wire_signal_map`;
  - `status_bar.py`: `build_status_bar`, where a new task's three connects now go;
  - `plot_export.py`: `plot_export_context`.

  `build_main_window` (225 → 145 lines) calls the new `_build_display_panels` and `_wire_view_menu_and_layout`. Callers and tests use the new names
  (no re-exports). The size budget was lowered to 1,240 lines / 29 functions.
- Not done yet: `wire_session_coordinator`, `build_scan_plan`, the widget constructors, and the science functions (those only with the golden check).

## Done 2026-12-22: F2 + F1, the navigation bar ("do F1+F2 now")

Seam 3 is built: `panels/image/navigation_bar.py` `NavigationBar` owns the sliders, the ROI and Mask rows, the slider ribbon, the marks and the slideshow.
The panel reaches them as `self._nav.<part>`; tests and `range_controls.py` use the public `panel.navigation.<part>`. The 11 test files that used
those private fields now use the public names. Details: `image_panel_split_investigation_2026-11-15.md`, section 7.

**Ribbon tabs: done 2026-12-22.** `panels/image/image_ribbon.py` `ImageRibbon` owns the tab pages, the View controls, the tab row, its drawer and the "i" icon;
29 test files use `panel.ribbon.<part>`; `panel.py` 1,893 lines / 107 methods (budget 1,950 / 110). Details: `image_panel_split_investigation_2026-11-15.md`, section 7.

Still open, and why:
- **Canvas tools of the tabs** (`ribbon_build.build_ribbon_tools`: `_array`, `_array_find`, `_stripes`, `_reorder_preview`, `_auto_transforms`, `_scale_bar_actions`,
  `_cursor_overlay`; tests use 3 of them ~25 times): they draw on the plot, so they go with the canvas items, not the ribbon.
- **Canvas items** (`canvas_build.py`: `_plot` 381 test uses, `_view` 58, `_image_item` 44, `_roi_overlay` 108): every frame of the render path reads them
  (seam 4, left alone on purpose since 2026-11-15). Moving them needs the Play timings before and after; not proposed without that.
- `RoiToolbox`, `RoiTablePanel`: the same treatment, after the ribbon.

## Done 2026-12-22: rest of F4 plumbing and the widget constructors

No behaviour change: every statement kept, in the same order; only cut into named pieces.
- `app_wiring/session.py`: the closures of `wire_session_coordinator` (159 lines) are now the methods of `SessionRestore`, a `QObject` child of the
  coordinator (so its slots live exactly as long as it: PyQt holds only a weak reference to a slot's object). The dict cells became fields
  (`_wanted`, `_locked`, `_read_only`). `wire_session_coordinator` and `SessionWiring` are unchanged for callers.
- `analysis/scan_jobs.py`: `build_scan_plan` (155) calls `_wavelength_axis` -> `_roi_sets` -> `_frame_jobs` -> `_acquired_times`. Checked by the 26 scan
  test files (cell hashes, stored numbers); the golden check (`tools/scan_golden_check.py`) needs a real dataset and was not run.
- Constructors split into `_build_<section>` / `_connect_<what>` methods of the same class: `SensorgramPanel` (277 -> 70), `SpectraPanel` (248),
  `HistogramPlot` (190), `PreferencesDialog` (186), `ViewTab` (164), `ExportTab` (164), `LogPanel` (154).
- Still over 120 lines, not in the audit's list (grew since or were not counted): `StripePanel.__init__` 160, `PanelContainer._build_title_bar` 153,
  `SensorgramPlot.show_series` 149 (render path), `SelectionToolbar.__init__` 146, `PlotLookControls.__init__` 144, `NavigationBar.__init__` 144,
  `ImageRibbon.__init__` 136, `ArrayPanel.__init__` 133, `SensorgramPlot.__init__` 130, `ImagePanel._on_rendered` / `RoiOverlay.draw` 127 (render path).
  Science (golden check only): `ScanTask._compute` 183 and the others in F4.

## Done 2026-12-23: F2 + F1, the canvas items and the tabs' canvas tools (maintainer: "do 1. canvas items")

The last part of F2. Decision (maintainer): an owner object for the items; the render code (`_on_rendered`, `_redraw`, `_draw_*`) stays on the panel.
- `panels/image/image_canvas.py` `ImageCanvas` replaces `canvas_build.py`. It owns the view, plot, image and no-data items, every tint and overlay
  item **created in the same order** (the order is the paint order), `roi_overlay`, `signal_map`, `decorations`, and the Rotate / Crop / Measure /
  area-selection tools with their floating controls and the cursor readout. It is a plain object: every Qt item keeps the panel as its parent, as
  before, so nothing lives longer or shorter. It never calls into the panel; it takes functions (frame on screen, status line, drag handlers, redraws).
  The panel reads it as `self._canvas.<item>`, tests and other modules as `panel.canvas.<item>` (`panel.signal_map` is now `panel.canvas.signal_map`).
- `panels/image/tab_canvas_tools.py` `TabCanvasTools` replaces `ribbon_build.build_ribbon_tools`: Array, Find*, Stripes, Reorder preview,
  Auto rotate / crop, the scale bar's actions, the cursor crosshair (`panel.tab_tools.<tool>`; `panel.auto_transforms` is now
  `panel.tab_tools.auto_transforms`). `ribbon_build.build_side_rails` moved to `side_rails.build_image_rails`, with its inputs as arguments;
  `ribbon_build.py` is gone.
- Tests: about 400 uses in 38 files moved to the public names. `tests/_qt_cleanup.destroy_panel` (formerly the private `_destroy` of
  `test_lspri_rewrite_image_panel.py`) now also ends `test_lspri_rewrite_area_selection.py`'s panels. That file left them to the garbage collector,
  which with the new layout cleared the navigation bar's Python side before Qt destroyed its widgets (harmless tracebacks
  "'NavigationBar' object has no attribute 'cube_title'"). It is a test-only effect: in the app the panel has a parent window, and Qt owns it.
- Eva tools: `play_bench.py`, `session_bench.py`, `bench_image_zoom.py`, `bench_roi_resize_drag.py` use the new names. Two of them still read
  `panel._slideshow` / `panel._tool_ribbon` from before the navigation-bar and ribbon splits, which would fail; they now read
  `panel.navigation.slideshow` / `panel.ribbon.tool_ribbon`.
- **Timing, headless** (maintainer's choice; offscreen Qt, 1024 x 1024 frames, 150 ROIs, the median of 250-400 calls, before -> after):
  `_on_rendered` 493 -> 478 us, `_draw_overlays` 90 -> 95 us, forced ROI overlay draw 2,029 -> 2,105 us, `_redraw` 244 -> 241 us. All within the run-to-run
  spread (p10-p90 is wider than every difference). Expected: the move adds one attribute lookup (~30 ns) per item read, a few dozen per frame.
  Real-display Play fps was not measured (`tools/play_bench.py` needs a dataset copy and the real window).
- `panel.py` 1,856 lines / 108 methods; budget lowered to 1,900 / 110 (1,864 / 110 after the render-path split below).

## Done 2026-12-23: the other long methods (rest of F4)

Same rule as before: every statement kept, in the same order, cut into named steps of the same class. A script moved each line range
verbatim and checked that no statement was cut. It worked out from the code which locals a step needs (they became parameters) and which it hands
back (return values). Steps where 8 or more values would cross were not cut.
- Split: `StripePanel.__init__` (160 lines -> 6 steps), `ArrayPanel.__init__` (133 -> 5), `ArrayFindPanel.__init__` (120 -> 5),
  `SelectionToolbar.__init__` (146 -> 5), `PlotLookControls.__init__` (144 -> 3), `SensorgramPlot.__init__` (130 -> 3),
  `PanelContainer._build_title_bar` (153 -> 3), `SessionPartsDialog.__init__` (128 -> 4).
- Render path: `ImagePanel._on_rendered` (127) -> `_put_frame_on_screen` + `_note_frame_stats`; `RoiOverlay.draw` (127) -> `_draw_samples` +
  `_draw_references`. Headless timing, the old code (HEAD) and the new code run one after the other, twice: `_on_rendered` median
  1,040 / 1,240 us old against 1,099 / 966 us new, the forced ROI draw 5,043 / 6,331 us against 5,576 / 4,697 us. The difference is smaller than the noise.
- **Left long on purpose:**
  - `SensorgramPlot.show_series` (149): its line loop reads 14 locals of the method, so a step would need 14 parameters.
  - `ImageCanvas.__init__` (166), `NavigationBar.__init__` (144), `ImageRibbon.__init__` (136): each is the list of the parts it owns,
    built in paint or layout order from 15-25 modules handed in. A cut would pass 10-20 of them along.
- Science functions: checked, then left long on purpose (below).

## Done 2026-12-23: the science functions (F4), golden check on real data

- Dataset: `04_Bulk_sensitivity_pumpplan_0-70percent_to_LbL_with_water_v1_LED_V2` (314 cubes, 8,164 frames, 26 wavelengths), read only.
  Its sessions hold no usable ROIs, so `tools/scan_golden_check.py` gained `--synthetic-rois N` (a 6 x 6 grid of 10 px circles, in memory,
  never saved) and `--save-scan FILE.npz` (per-cube pixel counts and values, to compare two code versions).
- Result for the current code (this includes the earlier `build_scan_plan` split): with synthetic ROIs and position correction,
  936 of 936 values have identical pixel counts, largest relative difference 8.0e-08: **MATCH**. Adding a synthetic ROI timeline
  (3 ROI layouts, 5 cubes): 1,560 of 1,560 identical, 8.7e-08: **MATCH**. The expected float32-vs-float64 limit is about 2e-7.
- **Left long on purpose:** `ScanTask._compute` (a cut would pass 9 values in and 8 back), `reduce_frame`, `scan_transients`, `scan_cubes`.
  Each is one loop whose state is shared by the whole body; a cut would hide that state in long argument lists. Splitting them well means a
  redesign (e.g. a per-cube state object), which is a scientific-code change of its own and not part of this audit.
- F1 for `RoiTablePanel` / `RoiToolbox`: split design in [`roi_table_panel_split_design_2026-12-23.md`](roi_table_panel_split_design_2026-12-23.md), awaiting approval.

## Done 2026-12-22: F5 and F6 (maintainer: "you can do both")

**F5.** The rule in `../CLAUDE.md` is now "a comment or docstring says what the code does now and why; the story goes to the commit and the dated
doc; trim such notes in a file you touch" (it said "leave history notes").
- Mechanical pass over all of `src/`: bare dates in comments and docstrings removed (" (2026-11-13)", "(2026-11-27; ..." -> "(...",
  "(..., 2026-12-01)" -> "(...)"). Kept: format changelog lines ("1.22 (2026-12-06): ..." in `storage/session.py`, `app_settings.py`) and
  dates in doc file names. Dates in `src/`: 2,308 -> 1,013.
- By hand: the six files the audit named (`storage/session.py`, `app_rewrite.py`, `panels/sensorgram/panel.py`, `panels/sensorgram/plot.py`,
  `panels/image/panel.py`, `roi/toolbox.py`). The module docstrings of `panels/image/panel.py` and `roi/toolbox.py` were build diaries with
  stale claims (scale bar and mask painting "not built"); both rewritten in the present tense from what the code does.
- Check: every changed file has the same code (AST with docstrings and bare string statements removed) and the same UI strings as before;
  the source-reading tests (size budgets, perf rules, shortcuts, menu icons, ui-state keys, QThreadPool ban) pass.
- Second pass (maintainer: "can you do this"): the dates inside sentences, read one by one in 270 files. Patterns first ("moved from ...",
  "(since DATE)", "maintainer's decision, DATE", "audit DATE"), then every remaining date by hand: "Until DATE it was X; now Y" became "Y",
  "Split out of `panel.py` DATE" kept the split without the date. Some notes were stale as well as dated and were rewritten from the code:
  `panels/image/tool_ribbon.py` (one `TransformsSection`, built in `image_ribbon.py`, not a "second instance"), `dock_container.py`
  (no panel uses `collapsible` / `min_width`), `chromatic_tab.py` (the position correction is built, not "measure only"),
  `image_tools/mask/raster_tools.py` (mask ROIs exist and are warped in `roi/rasterize.py`), `image_tools/geometry/module.py`
  ("storage/session.py (not started)"), `tool_ribbon._category_placeholder` (pointed at the deleted Workflow panel), the shapes TODO in
  `panels/roi_table/rows.py` (rectangles have rims), and the port diaries in `analysis/reduction.py` and `wavelength_interpolation.py`. Dates in `src/`: 1,013 -> 358, of which 283 are changelog lines or doc file names.
  The other 75 stay on purpose: when a measurement or a log was taken ("measured 2026-10-19 on a laptop"), named datasets ("the 2026-10-22
  dataset"), build-log entries (the log is searched by date), the scan format's version list (`scan_fingerprint.py`), and one tooltip
  (UI text, unchanged). Same check as the first pass: no code or UI string changed; ruff and the source-reading tests pass.

**F6.** Every doc in `docs/` starts with `> **Status: reference | open | history.**` under its title. Only four docs are kept current
(`spectra_analysis_methods.md`, `image_tools_coordinate_spaces.md`, `format_versioning.md`, `dark_frame_wavelength_zero_policy.md`): the
2026-09 design records were last changed in September, so they are history, not reference. Six docs are open (the work list and the designs
waiting for decisions). `README.md` starts with "Current reference" and "Open"; everything after is history by topic. Two docs that were missing
from the index were added. `tests/unit/test_lspri_docs_status_lines.py` (umbrella) fails when a doc has no status line or is not in the index,
or when a reference / open doc is not at the top.

## 4. Suggested order (maintainer's choice)

1. F8 module docstrings + F7 decision (minutes).
2. F3 tasks onto `ThreadedTask` (correctness; one task per commit, its tests first).
3. F4 plumbing: the export writer first (bit-identical check), then `app_rewrite.py` wiring into `app_wiring/`.
4. F2 + F1 together: ImagePanel seam 3 and its tests on public names; then `RoiToolbox`, `RoiTablePanel` the same way.
5. F5 / F6 gradually: comment trims and doc status lines, one area at a time.

Scripts used: kept out of the repo (session scratchpad); they are short AST walks over `src/lspr_imaging_app`.
