# Audit before handing the app to testers (2026-12-04)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Read-only audit of LSPRi Evaluation at eva `28f1efb` (19 commits after tag `v0.4.0`), from the angles science, code culture and documentation. Follows `release_readiness_audit_2026-12-01.md`; does not repeat what that audit settled. Nothing was changed by this audit except this file and its line in the index.

## Baseline (what is in good shape)

- 546 source files; 358 LSPRi test files, ~6,300 tests; umbrella CI (`tests.yml`, Windows, 3 shards, every file) green on the last pushes.
- ruff with bugbear / blind-except / RUF100, import layers in CI, size budgets, golden scan test (`tests/unit/test_lspri_scan_circle_golden.py`), batch vs one-spectrum agreement tests, structured logging, `faulthandler` + excepthook (`applog/setup.py`), Help -> Open Log Folder, atomic writes for sessions and exports.
- Maths documented step by step (`spectra_analysis_methods.md`); the Sensorgram plot export records app version, formula, metric and statistics settings (`panels/sensorgram/panel.py:1049`).
- The 0.4.0 checklist was carried out: `rewrite` merged into `main`, tag `v0.4.0`. October audit decisions D1-D11 are done or obsolete.

## A. Before testers (release hygiene)

| # | Finding | Where | Suggestion |
|---|---|---|---|
| A1 | 19 commits since `v0.4.0`, session schema 1.17 -> 1.20, but `APP_VERSION` is still 0.4.0 and `CHANGELOG.md` has no entry after 0.4.0 | `version.py`, `CHANGELOG.md` | Write the changelog section, bump to 0.5.0 (new features + schema), tag, so a bug report names an exact build |
| A2 | A 0.4.0 build reads a 1.18+ session **without chromatic models** and refuses to save over it | `storage/session.py:142-147` | All testers on the same build; tell them not to open one dataset folder with two versions |
| A3 | Much is unseen by eye: the 0.4.0 smoke list plus everything since (raw camera frames, column plot, Recent / Find Sessions, steps by cube, chromatic model runs, chromatic stability check) | memory notes, release audit "smoke test" | Run the ~30 min smoke test yourself before testers see it |
| A4 | Real-data re-measure of the scan fast paths still open; `SCAN_ALGORITHM_VERSION` is still 1 after many scan speed changes (all claimed bit-identical) | `analysis/scan_fingerprint.py:53` | Rescan one old real session, compare `scan.h5` numbers; if equal, the version stays 1 with evidence |
| A5 | CI tests Python 3.12; development machine runs 3.14 (numba pin comments assume 3.14) | `.github/workflows/tests.yml:27,57` | Either add 3.14 to CI or state which Python the portable bundle ships |
| A6 | Load-sensitive tests: ~120 `time.sleep` / `qWait` in LSPRi tests; several time out under parallel load | release audit, "Test result" | Replace fixed waits with waits on signals, file by file when touched |
| A7 | No tester instructions and no feedback route (no issue template in either repo) | `.github/` | A `TESTING.md` (install, what to try, how to report, known limits) + a GitHub bug-report template asking for version, log file, dataset kind |

## B. Science

| # | Finding | Why it matters | Suggestion |
|---|---|---|---|
| B1 | **No dark-current subtraction.** `A = log10(Ir / Is)` uses raw means; the 0 nm dark frame is only excluded, never used (`docs/dark_frame_wavelength_zero_policy.md`, last section) | A camera offset `D` in both `Is` and `Ir` compresses absorbance toward 0; because `D/I` changes with wavelength (lamp x filter throughput), it tilts the spectrum and can move the fitted peak | Measure first: one real dataset with a 0 nm frame, peak position with and without `(Ir-D)/(Is-D)`; then decide (design + scan / formula provenance) |
| B2 | No end-to-end accuracy test. Pieces are tested (golden pixels, fit recovers a bell, template shift recovers a movement, batch = single route) but no test pushes a synthetic image stack with a **known peak shift** through scan -> formula -> fit -> Sensorgram | Catches wiring errors between stages (wavelength order, sample / reference swap, sign of a shift, unit of the step statistics) that unit tests cannot | One integration test: synthetic TIFF stack, known shift per cube, check the Sensorgram trace |
| B3 | No independent validation record yet; MATLAB comparison open, first cubes drift ~0.6 px, no motion following | Testers and reviewers will ask "does it agree with the old method?" | One dated validation doc: same ROIs in MATLAB vs LSPRi, shift agreement in nm |
| B4 | The reported shift depends on method: polynomial maximum moved 2.0 nm per 1 nm real shift (whole-spectrum cubic); centroid 0.2-0.5 nm per nm | `spectra_analysis_methods.md` §4 | Tell testers which default to use and to quote the method with any number; consider showing the gain next to the metric |
| B5 | Sensorgram values carry no per-point uncertainty from the fit; SD / SEM exist only across ROIs and steps | | Decide whether a per-point fit error is wanted (cost: Gaussian / Voigt covariance) |
| B6 | Open decisions left from 0.4.0: `reduction.weighted_median` not wired; `scan_store.spectral_key` has no caller while a rule says the cache key uses it; temperature of the spectral correction | release audit item 5 | Decide or delete |
| B7 | Not verified here: whether the plot export records the scan algorithm version and the spectral correction mode | `storage/plot_export.py:69-78` gets the rest from the caller | Check; add both if missing (reproducibility) |

## C. Documentation inconsistencies

| # | Finding | Where |
|---|---|---|
| C1 | `DATA.md` documents `LSPR_DATA_DIR`, `LSPR_DEFAULT_DATASET_DIR`, `data/One_frame`; no code in the Suite reads any of them | `DATA.md` |
| C2 | `format_versioning.md` (linked from README as "File formats") and umbrella `docs/schemas/LSPRi-format-versioning.md` describe the original app (`roi_table.json`, processing profile, `storage/workspace.py` functions that no longer exist). There is **no current description of `session.json`, `scan.h5` or the plot export** outside code comments | `docs/format_versioning.md`, umbrella `docs/schemas/` |
| C3 | Dark-frame policy names `analysis/engine.py` and `panels/workflow/dataset_export.py`; both were removed | `docs/dark_frame_wavelength_zero_policy.md` |
| C4 | Stale docstrings: Histogram / Spectra / Sensorgram "still NotImplementedError stubs"; undo "only RoiToolbox uses this today" (six modules do) | `app_rewrite.py:343-347`, `undo/manager.py:44-47` |
| C5 | README "Not built yet: export of results" without saying plot CSV / SVG export exists (the route testers will use) | `README.md:16` |
| C6 | Two records missing from the docs index | `roi_edit_aftermath_stalls_2026-12-01.md`, `roi_subset_scan_task_size_2026-12-02.md` |
| C7 | 174 docs, mostly dated records (build log 490 KB); the few "true now" references (architecture, formats, methods, user guide) are hard to tell from history | `docs/` |

## D. Not finished (collected)

Editable step manager; cube / ROI scope for Run and the background toggle; command line (headless rerun); pump-plan overlay; faster Gaussian Sensorgram; rectangle / polygon / freehand rows in the ROI table (`panels/roi_table/rows.py:72`, the only TODO); dark subtraction (B1); motion following; edge-based centring / Find\* seed (empty, detached `panels/image/tuning_tab.py`); zarr chunk planner phases 2-4; HDF5 citation-stamp schema bump decision; column-plot scatter; results export format; crash notes that can recur (sip on close, exit code 1 on close, ghost window, Sensorgram helper death at launch).

## Maintainer's decisions (2026-12-04) and what was done

| Item | Decision | Done |
|---|---|---|
| A1, A7 tester pack | do it | `APP_VERSION` 0.5.0; `CHANGELOG.md` 0.5.0 section; `TESTING.md`; umbrella `.github/ISSUE_TEMPLATE/bug_report.yml`. Tag and release not done yet (needs the push) |
| A5 Python | unify | proposed: CI and the portable build on 3.14, the version the whole `.venv` already runs (waiting for the maintainer's choice of variant) |
| B1 dark current | **will be implemented**, after a scientific discussion of how (exposure time) | open questions written into `dark_frame_wavelength_zero_policy.md` |
| B2 end-to-end accuracy | later, on a real dataset section: the bulk-sensitivity run, first 60 cubes (two steps: baseline, then signal) | - |
| B3 MATLAB comparison | **none** | - |
| B4 method dependence | accepted; an in-app comparison of methods (which suits the data best) is to be added | - |
| B6 `weighted_median` | drop | removed from `analysis/reduction.py` (no caller, no test) |
| B6 `spectral_key` | investigate | **No bug**: a changed correction emits `results_changed`, which drops every display cache; `trace_key` already includes the correction inline; the disk trace cache hashes the corrected axis. The method had no caller and duplicated `trace_key`: removed; rule `lspri-plots-plan.md` now says how it really works |
| C1-C6 docs | fix | `DATA.md` rewritten (what opens, where it writes); `format_versioning.md` rewritten as the current format reference, umbrella `docs/schemas/LSPRi-format-versioning.md` now points to it; dark-frame doc updated (frame roles, no `engine.py`); README; stale docstrings in `app_rewrite.py`, `undo/manager.py`, `storage/session_index.py` (it gave `data.h5` and the wrong folder); index |

Found while fixing, not changed: `format_versions.py` still exports the original app's `WORKSPACE_SCHEMA_VERSION`, `PROCESSING_PROFILE_VERSION` and `ROI_EXPORT_VERSION` (re-exported in `__init__.py`, used for nothing but `version.SCHEMA_VERSION`); only `ACQUISITION_METADATA_VERSION` is live.

## Order suggested

A1, A3, A4, A7 (and C1, C2, C5, which testers read) before the first tester; B1 and B2 next (the two that could change or guard a scientific number); the rest as it comes.
