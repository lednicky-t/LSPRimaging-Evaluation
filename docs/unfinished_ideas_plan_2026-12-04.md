# Unfinished ideas: the work list after 0.5.0 (2026-12-04)

Source: `audit_before_testing_2026-12-04.md` section D and the maintainer's decisions of 2026-12-04. Worked through one by one, in the
order the maintainer picks. Update the status column when an item moves; keep the record of each item in its own doc and link it here.

| # | Item | Status | Notes |
|---|------|--------|-------|
| 1 | Results export (numbers out of the app as a file) | open | today only plot export (`lspri_plot_export` 0.1, provisional) |
| 2 | Method comparison in the app (which fit method / metric is best on this data) | open | decided 2026-12-04: the method-dependent shift is accepted; the app shows the user an overview |
| 4 | Scope for a scan (cube range / ROI subset) and naming of the scan buttons | buttons **done** 2026-12-04; scope **later** | see below |
| 4b | One scope picker shared by the scan and the OME-Zarr export (cubes, wavelengths; no ROIs) | **Done** as the Range: sliders, Play, export; scan follows the cube range on request | `range_2026-12-04.md` |
| 5 | Command line | open | |
| 6 | Motion following (ROIs follow a moving image) | **done** 2026-12-06 | built as the optional position correction (Corrections tab; session schema 1.22; Estimate effect; Correction grid; eva d906e08 -> 8f5179a); `position_correction_plan_2026-12-05.md`, `corrections_unification_plan_2026-12-06.md` |
| 10 | HDF5 citation stamp | open | waits on the licensing / schema-bump decision |
| 11 | Crash notes (PyQt6-sip on close, exit code 1, closed-plot GC abort) | open | stability before testers |
| 12 | Leftover constants in `format_versions.py` | **done** 2026-12-04 | the original app's three format versions and `version.SCHEMA_VERSION` removed (nothing read them); only `ACQUISITION_METADATA_VERSION` is left; no saved file changes |
| 13 | Feature map on any sample: clean model from Spots (auto, today) / Stripes (auto) / Sample ROIs; then other spot-only features (2026-12-18) | design written, awaiting Q1-Q3 | trigger: scratches on striped samples can't be found; `feature_map_sample_models_design_2026-12-18.md` (build order, check plan on the bulk striped dataset) |
| 14 | Chromatic correction over the whole run: per-cube fits at probe cubes, interpolated over cube time (2026-12-18) | open, design not written | today one fit on the reference cube is applied to every cube; the stability check (`chromatic_stability_check_2026-12-01.md`) fits 5 probe cubes but only reports. Idea: when "not stable", keep those per-cube fits and interpolate coefficients across cubes (as across wavelength), stored as per-cube runs in `model_table.py`; open: step changes (liquid exchange) need extra cubes around the jump. Needs `SCAN_ALGORITHM_VERSION` bump + before/after on real data; first measure the stability check on real data (threshold 0.3 px, timing) |
| S1 | Dark-current subtraction | design first | scientific discussion of exposure-time scaling; questions in `dark_frame_wavelength_zero_policy.md` |
| S2 | End-to-end accuracy test | later | bulk-sensitivity run, first 60 cubes (baseline step, then signal step) |

Done, removed from the list on 2026-12-04: pump-plan overlay; faster Gaussian-fit sensorgram.

Removed from the list by the maintainer on 2026-12-04 (numbers of the other items are kept):

- 3, editable step manager. Steps are already edited on the Sensorgram's plan bar and RIs in the Dataset Manager. What was left of the
  idea: an RI per step and flow channel (not needed: all ROIs see the same solutions), a step table in the Dataset Manager (skipped),
  a solution list across experiments (probably skipped).
- 7, edge-based centring / Find* seed refinement.
- 8, ROI table rows for rectangle / polygon / freehand ROIs.
- 9, Zarr chunk planner phases 2-4: checked against the code and found essentially built (Find best and grid position; Auto rotate and
  Auto crop as separate buttons instead of one Auto adjust; Session carry, `session_carry_export_2026-10-22.md`). Known limit left:
  the ROI read boxes ignore per-cube ROI moves, which matters only for the lossy grid position (from reading the code, not tested).

## Item 4: scan buttons and scope

What there was (Analysis tab, until 2026-12-04): **Scan** (every cube again), **Fast scan** (only cubes holding a stale cell,
`scan_fingerprint`; a cube with few stale ROIs computed for those alone, `CubeJob.roi_subset`; same numbers), and **Mode** Normal /
Performance (only whether the worker processes stay alive between scans, `scan_pool.py`; no effect on what is scanned or on any number).
Measured gain of Performance after a 1 px ROI nudge: 63 cubes 5.8 -> 1.1 s, 314 cubes 12.1 -> 7.8 s
(`roi_nudge_partial_scan_proposal_2026-10-26.md` section 11); about 150 MB per idle worker.

Decided and built 2026-12-04 (maintainer):

- **One button** (`panels/image/analysis_tab.py`). Click = **Update** (only what is out of date). Face: refresh icon, amber "Update" while
  cubes are out of date or it is not known, dim "Up to date" when every stored cell is current (`ScanResultsModule.stale_cubes`), red Stop while
  running. Right-click menu: Update, **Complete scan** (every cube; for raw files replaced under the same names, which the file-name-based
  check cannot see). Icons: `refresh` (= "calculate what is missing" across the app), `stack-3` (= "all of them").
- **Normal mode retired**: the app always keeps the warm pool (`main()` sets it; test windows stay Normal so the suite starts no workers). New:
  idle close after 10 min without a scan (`scan_task.IDLE_CLOSE_SECONDS`, `WarmPool.release`), woken when something becomes out of date
  (`ScanTask.wake_pool`) or by the next scan. The saved `analysis/mode` value is ignored.
- **Scope skipped for now**: to be built later as one scope picker for the scan *and* the OME-Zarr export (item 4b).
