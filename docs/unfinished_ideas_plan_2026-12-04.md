# Unfinished ideas: the work list after 0.5.0 (2026-12-04)

Source: `audit_before_testing_2026-12-04.md` section D and the maintainer's decisions of 2026-12-04. Worked through one by one, in the
order the maintainer picks. Update the status column when an item moves; keep the record of each item in its own doc and link it here.

| # | Item | Status | Notes |
|---|------|--------|-------|
| 1 | Results export (numbers out of the app as a file) | open | today only plot export (`lspri_plot_export` 0.1, provisional) |
| 2 | Method comparison in the app (which fit method / metric is best on this data) | open | decided 2026-12-04: the method-dependent shift is accepted; the app shows the user an overview |
| 3 | Editable step manager | open | |
| 4 | Scope for a scan (cube range / ROI subset) and naming of the scan buttons | buttons **done** 2026-12-04; scope **later** | see below |
| 4b | One scope picker shared by the scan and the OME-Zarr export (cubes, ROIs, ...) | open | maintainer 2026-12-04: build it once, for both; it joins the Update button's right-click menu |
| 5 | Command line | open | |
| 6 | Motion following (ROIs follow a moving image) | open | Motion check exists, it only measures |
| 7 | Edge-based centring / Find* seed refinement | open | home: `panels/image/tuning_tab.py` (detached) |
| 8 | ROI table rows for rectangle / polygon / freehand ROIs | open | |
| 9 | Zarr chunk planner, phases 2-4 | open | |
| 10 | HDF5 citation stamp | open | waits on the licensing / schema-bump decision |
| 11 | Crash notes (PyQt6-sip on close, exit code 1, closed-plot GC abort) | open | stability before testers |
| 12 | Leftover constants in `format_versions.py` | open | small |
| S1 | Dark-current subtraction | design first | scientific discussion of exposure-time scaling; questions in `dark_frame_wavelength_zero_policy.md` |
| S2 | End-to-end accuracy test | later | bulk-sensitivity run, first 60 cubes (baseline step, then signal step) |

Done, removed from the list on 2026-12-04: pump-plan overlay; faster Gaussian-fit sensorgram.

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
