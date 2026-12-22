# Release readiness audit for 0.4.0, the first stable release (2026-12-01)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Whole-app clean-up and maintenance pass over `apps/LSPRi/eva` (HEAD 1dbc2c3 before this pass), after the removal of ROI position tuning. Follows `maintenance_pass_2026-11-25.md`. Maintainer's decisions this session: version **0.4.0**; **merge `rewrite` into `main`** (prepared, not pushed); the empty "Position tuning" ribbon section is **hidden**; dead code and the retired tuning material may be **deleted**.

## Numbers and checks

- 526 source files, 118k lines; ruff and pyflakes clean on `src`, `tools`, `run.py`.
- Import reachability (`tools/import_reachability.py`): no module reached only by the old app. Four modules nothing imports: `analysis/tasks.py` and `roi/detection.py` (the reference implementation and `RoiToolbox.detect_rois`, kept on purpose, used by tests and tools), `applog/__main__.py` (an entry point) and `panels/image/masks_menu.py` (deleted now).
- Tools and tests that import something that no longer exists: 10 findings, all in the retired tuning study scripts (now removed or trimmed) except one false alarm (`thread_cpu_times` is defined inside an `if`).
- No `print` in `src`; no hard-coded user paths in `src` (the study scripts in `tools/` have the maintainer's paths on purpose, they say so); one `TODO` (`panels/roi_table/rows.py`: rectangle / polygon / freehand rows). All `except ...: pass` sites catch a narrow exception (cleanup after a failed temp-file write, a number that may not parse).

## What was left from the position-tuning removal, and what was done

| Where | What | Done |
|---|---|---|
| `roi/toolbox.py` `linked_sample_ids` | no caller, only its own test | removed with the test |
| `selection/experiment_plan_module.py` `cubes_and_membership` | no caller, no test | removed |
| `analysis/scan_store.py` `prepare(create=False)` | no caller | parameter removed (default behaviour unchanged) |
| `analysis/scan_task.py` `warm_pool()` | only its own test | removed with the test |
| `panels/image/tuning_tab.py` + wiring in `panel.py`, `ribbon_build.py` | empty "Position tuning" section visible in the ROIs ribbon | **no longer built or attached**; the module stays (docstring says how to re-attach); `RoiTab.add_tuning` stays as the attach point |
| `docs/retired_roi_tuning_2026-11-30/` | forecast + relay-fix patch never committed before | deleted (in git history of 1dbc2c3; the code is in tag `roi-tuning-final`) |
| `tools/roi_tuning_lab/lattice_scan.py`, `blob_study/{run_lattice,run_compass,dump_req,analyse_a,analyse_b,analyse_e}.py` | could not run on HEAD | deleted; `common.py` trimmed of the removed imports; README of the study says what is left |
| 5 `roi_position_tuning*` docs, `single_roi_tuning_design`, `roi_tuning_objective_vs_blob` | records | kept; the first five carry the RETIRED banner, all are in the docs index |
| rules (`.claude/rules/lspri-scan.md`), app `CLAUDE.md` | said the section stays / `create=False` unused | updated |

Everything else the tuning commits added outside the tuning files was checked (names added by those commits vs. their callers today): nothing else is orphaned.

## Other dead code found and removed

16 small functions with no caller anywhere in `src`, `tools` or `tests`: `curves_table`, `is_sample`, `border_from_edit`, `raw_bounding_box_for_processed_box` and `resample_raw_patch_to_processed_box` (77 lines, old chunk-aware resample path), `active_visible`, `draw_icon`, `handle_points`, `can_paste`, `show_wand_settings`, `selected_columns`, `offset_button`, `set_handles_shown`, `add_action`, `tidy_svg`, `ri_has_edits`, `is_calculating`. (Found by a name-count scan, not vulture; Qt overrides such as `hoverEvent` and `updateEditorGeometry` were ignored on purpose.)

**Left on purpose, to decide:** `analysis/reduction.weighted_median` (fractional pixel weighting, built but not wired, documented in `lspri-scan.md`); `scan_store.spectral_key` (no caller, but `lspri-plots-plan.md` says a cache key adds it: either the rule or the code is out of date, check before the next change to the spectral correction cache).

## Release preparation done

- `APP_VERSION` 0.3.0 -> **0.4.0**; `CHANGELOG.md` section "0.4.0 (2026-12-01): first stable release" written from the 167 commits since 0.3.0 (the old "Unreleased" held 4 of them).
- `README.md` rewritten for the current app (it still described the original app and linked three ROI-redesign documents of the original); `CONTRIBUTING.md` branch examples and release rule; `docs/README.md` index now lists the 26 records that were missing.
- `pyproject.toml`: `PyQt6-sip` had a floor but no ceiling (`>=13.12.0,<14` now), as the pinning policy requires. `pip check` reports no conflict; installed versions equal the floors.
- CI was red on the last pushes for one reason, a stale test (`test_lspri_about_menu.py`: Help -> Getting started is the first entry, shortcuts second); updated.
- Merge plan: `git merge-tree origin/main origin/rewrite` is conflict-free and the result is **byte-identical to the `rewrite` tree**, so merging loses nothing (`main` = old app + the LICENSE commit; the old app stays reachable as tag `legacy-final`).

## Still to do by the maintainer (needs eyes or a decision)

1. **Look at the features that were built but never seen** (list below). The code passes its tests, but a screen was not looked at by a person; that is the one thing this audit cannot do.
2. Decide the merge: `git checkout main && git merge --no-ff rewrite` in the eva repository, push, tag `v0.4.0` (the release workflow checks the tag equals `APP_VERSION`), then bump the submodule in the umbrella. The Suite launcher reads the version file of the default branch, so until `main` holds the new app it offers the old one.
3. Open crash notes that can still recur (in the maintainer's notes, not in code): sip crash on close (mitigated), exit code 1 on close (undiagnosed), ghost window at quit (fix built, not reproduced), the Sensorgram helper that died at launch once. None is known to happen on a normal session; a first public version should say "report a crash with `logs/`".
4. Licensing follow-up from 2026-11-02: the HDF5 citation stamp was added **without** a schema version bump (`docs/schemas/hdf_standard.md`); decide whether it is a minor bump before files from this release circulate.
5. `weighted_median` and `spectral_key` (above); the one `TODO` for rectangle / polygon rows in the ROI table.

## Smoke test to run by eye before tagging (about 30 minutes, any real dataset)

Built after 2026-11-02 and never looked at (from the notes of those sessions):

1. Launch from the Suite launcher: the launch card, the Image panel without an empty "Position tuning" group in the ROIs ribbon, ready within the expected time; close with the window button: no ghost frame, no crash dialog (also with an LbL / S_bulk window open).
2. Open a dataset, Find\* then Array\* (live preview, Cancel / Apply), Add ROI from selection, copy / paste ROIs, Rim on / off.
3. ROI table: sort while scrolled sideways, step columns, group header highlight (hundreds of step columns), Geometry / Simple toggle.
4. Scan (Normal and Performance mode) and Fast scan; the numbers equal the previous scan of the same session (the mean-only fast path is bit-identical on synthetic data; **a real-data re-measure is still open**).
5. Sensorgram: plot axes (ticks, range, grid, x breaks, x zero, guides) in the Sensorgram, LbL and S_bulk windows; plan drag with the ROI table held, Move step, Batch edit; spectral correction on / off.
6. Bright theme and dark theme: icons, menus, tooltips; Help -> Getting started and a panel's **?**.
7. Quit while a task runs (a scan, an export): the app ends cleanly and the next launch opens the same session.

## Test result of this pass

Two full runs of the LSPRi subset (`python tools/run_tests_per_file.py --pattern "test_*lspri*.py"`, 343 files, 7 at a time): the first on the code before the dead-code removals, the second on the final code. **Both end with "All files passed"**, but only after the runner's own retry for a few files that fail or time out while seven files compete for the 8 cores and pass alone:

- timeouts at 600 s, pass alone in 110 - 270 s: `test_lspri_step_table`, `test_lspri_rewrite_preferences`, `test_lspri_plan_bar`, `test_lspri_sensorgram_panel`, `test_lspri_sensorgram_view_tab` (first run); `test_lspri_step_table`, `test_lspri_rewrite_preferences` (second);
- first-run failures that pass alone: `test_lspri_feature_map_tool` ("the run did not finish", a fixed wait for a worker process), `test_lspri_rewrite_histogram_panel` (`test_bin_width_changes_the_number_of_bins`, a result read before the worker delivered it).

These are load-sensitive tests (a fixed wait for a worker), not red runs, but they will fail CI on a slow runner; making them wait on a signal instead of a time is worth doing (not done here: it touches many test files). The `tests.yml` CI (3 shards) was green on 2026-11-30 except the stale About-menu test fixed in this pass.
