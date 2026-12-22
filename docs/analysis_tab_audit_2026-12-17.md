# Analysis tab audit (2026-12-17)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Sixth ribbon-tab audit, after `background_tab_audit_2026-12-16.md`. Static reading only, no code changed, no probes run.

**Scope.** `panels/image/analysis_tab.py`; `panels/image/signal_map_group.py`; `app_rewrite._wire_analysis_scan` / `_wire_signal_map`;
`analysis/scan_task.py`, `scan_scope.py`, `scan_neighbours.py`, `scan_fingerprint.py` (hash and staleness parts), `signal_map.py`;
`selection/signal_map_module.py`; `threaded_task.py` (finish signals); `analysis/live_state.py`.
Not read: `panels/image/signal_map_display.py` (the drawing), the inside of `step_table_module.py` (Sensorgram territory).

## Checked and fine

- **Out-of-date logic.** A role change (sample <-> reference) emits `geometry_changed`, so it reaches the check; the ROI-set key holds the roles
  (`frame_reduce.build_roi_set`), so after Background B2 (only sample ROIs excluded) a role change correctly makes cells stale when background
  removal cuts out the ROIs. References are counted as "rings" in the neighbour test, so a sample moved onto a reference makes the reference stale.
- **Selected ROIs.** A selected sample brings its linked references (`roi_scope`); out-of-date neighbours are read with it (`neighbours_to_rescan`),
  every ROI when the layout is global (background removal with ROIs excluded). A computed subset still uses the whole ROI set for the
  background exclusion (`scan.py` `exclusion(rs, ...)` takes `job.rois`, not the subset).
- **Edits during a scan.** The inputs are snapshotted on the GUI thread at start; the results check does not run while a scan writes
  (`scan_results` `_scan_running`); the file is reloaded after a finished, stopped or failed run. A session change stops the run ("stopped: the
  dataset or the session changed"); finished cubes stay saved.
- **Old hash stamps.** Both the scan and the results check treat cells stamped with the pre-2026-10-28 formula on unchanged inputs as current.
- **Button face.** Never "Up to date" between an edit and the end of the check (`set_out_of_date(None)`); while paused it stays "Update".
- **Signal map numbers.** Read from the ROI / Groups table's step numbers (no second calculation); S − B, S/N and SD formulas are
  `step_table.compare_values`; a ROI is in at most one group (`add_rois_to_group` enforces it), so the group colours cannot double-count.
  The cube-signal colour range is cached on the identity of the line arrays, which the step module keeps, so Play only looks values up.

## Bugs

**B1. The Signal map cannot show evaluation pairs 7 and 8.** Its Pair list is built from its own `MAX_PAIRS = 6`
(`signal_map_group.py`), while the Sensorgram's Evaluation pop-up allows 8 (`panels/sensorgram/evaluation_group.py` `MAX_PAIRS = 8`).
Pairs 7-8 can be set in the plan but not picked for the map (or in the legend's right-click "Pair" menu).
Fix: use the Sensorgram's constant (one source), so the two cannot drift again. Small, no numbers change.

## Clarity

**S1. A ROI that cannot have a value says "no value yet".** With S/N, a ROI whose baseline step has fewer than 3 cubes or zero noise gets NaN
(`compare_values`); with Cube signal, a cube outside the scan does too. These ROIs are grey, the hover says "no value yet" and the status line
counts them as neither missing nor shown, so it looks as if Refresh would help; it does not. Fix: count them apart ("12 ROIs cannot have an
S/N: their baseline step has fewer than 3 cubes or no noise") and say why in the hover.

**S2. After a selected Update, "N cubes were already current" means current for the selected ROIs only.** `scan_task` counts
`cubes - cubes read`, whatever the scope. Fix: "... already current for the selection" when a selection was used. Wording only.

## Decision needed

**D1. Exported CSVs garble "−" and "σ" in Excel on Windows.** `storage/plot_export.py` writes UTF-8 without a BOM (a marker at the start of
the file that tells Excel the encoding). Excel then reads the file as the Windows code page, so the Signal map header "Shift S1 − B1 (nm)" or
"(S1 − B1) / σ_B1" shows as garbage characters; numbers are unaffected. This is the shared writer of **every** plot export, not only the map.
Options: (a) write `utf-8-sig` (with BOM) everywhere: Excel, pandas, MATLAB `readtable` and the app's own readers (`utf-8-sig`) all accept it;
I believe a few plain tools show the BOM as stray characters at the start of the first header; (b) use ASCII in the headers ("S1 - B1", "sigma_B1");
(c) leave it.

## Tidy-up (no visible effect)

- A failed or refused scan sets the same status text twice (`task_finished` and `failed` are both wired to `set_status(..., announce=True)`).
  The second replaces the first with identical text, so nothing shows; one connection could go.

## Decisions and built (2026-12-17)

- **D1: (b), ASCII in exports only.** The app keeps its symbols on screen; every exported CSV is plain ASCII. `analysis/export_tables.ascii_text`
  (symbols spelled out: "−" -> "-", "σ" -> "sigma", "±" -> "+/-", "µ" -> "u", "²" -> "^2", "⁻¹" -> "^-1", Greek letters by name; accents dropped;
  anything else "?") is applied to the header and text cells in `storage/plot_export.write_plot_export` (every plot / table export, and the
  column names in its JSON record) and in `analysis/check_report.to_csv` (Checks and Position windows). Numbers are untouched. The .txt and
  .json report exports are unchanged (JSON escapes non-ASCII itself). Tests: `test_lspri_export_tables.py` `AsciiExportTests`,
  `test_lspri_analysis_check_report.py` `test_csv_is_plain_ascii`.
- **B1 built.** The Signal map's Pair list takes the Sensorgram's `evaluation_group.MAX_PAIRS` (8) instead of its own 6.
- **S1 built.** `SignalMapView.no_value` (ROI -> why) holds ROIs whose numbers are calculated but give no value; the hover says "no value (why)"
  instead of "no value yet", the status line counts them ("N ROIs have no value (grey): why"), and the export notes say so. Reasons: S/N (fewer
  than 3 usable cubes or no noise in the baseline step), cube signal (cube not in the scan / no value at this cube), shift or step mean (no
  usable cubes). The old cube note "Cube N is not in the scan: no value." is replaced by this note.
- **S2 built.** After a selected Update: "N cubes were already current for the selection".
- Tests: `test_lspri_signal_map.py` (unit + integration), `test_lspri_scan_selected_rois.py` `SelectedScanMessageTests`.
