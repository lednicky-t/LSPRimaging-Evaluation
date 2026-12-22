# Lag after selecting / moving / deselecting a ROI (2026-12-01)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Source: `logs/lspri-20261201-101038-53320.jsonl` (160 ROIs, 2,655 cubes, 161 step columns, a session with persistent ROI changes).

## What the log shows

The edit itself is cheap: `roi.geometry_write` 0.2-0.5 ms per mouse step, `render.overlay_only` 4 ms. The lag comes **about 4 s after the last
edit**, when debounced follow-up jobs run on the GUI thread (`gui.stall`, after t = 100 s: 15 stalls in `app_rewrite.main`, 17 s in all):

| follow-up | GUI-thread cost | where |
|---|---|---|
| staleness check, `snapshot_source` | **2.8-4.2 s** per edit (5 stalls, 17 s) | `analysis/scan_jobs.py` `copy_of` (ROI copies per cube) |
| autosave `session.capture` | 0.6-2.0 s (+ GC pass 0.4-0.5 s) | `storage/session.py` `prepare_session`, `_flat_asdict`; session JSON 44 MB |
| ROI table repaint (161 step columns) | 70-320 ms per paint | `roi_table.slow_paint` |
| Sensorgram `steps_refresh` | 60-90 ms | `sensorgram.draw` |

## Fixed (2026-12-01): `snapshot_source` ROI copies

`copies.setdefault(id(r), (r, copy.copy(r)))` builds the copy before it looks, so every (cube, ROI) pair made a copy: 425,000 copies to
keep 160. Now it looks first. Offline (`scratchpad/snap_copy_bench.py`, 160 ROIs x 2,655 cubes): 5,044 ms -> 262 ms, same values.
Output is identical (same copies, same hash inputs); tests `test_lspri_rewrite_scan_jobs.py`, `test_lspri_scan_jobs_frame_cache.py`,
`test_lspri_scan_check_hold.py` pass. Not re-measured in the real app.

## The sequence after a ROI move (log, 4 bursts)

+0.5 s table rebuild + full repaint (65-150 ms) -> **+1.5 s** the scan check starts (`CHECK_DELAY_MS` = 1.5 s debounce: it already merges quick edits;
the "restarts at once" line in `snapshot_source_cost_2026-11-23.md` is out of date) -> snapshot freeze 3.3 s -> **autosave capture 2 s right after it**
(`AUTOSAVE_DEBOUNCE_MS` = 2.5 s) -> a click made meanwhile (deselect) is handled 7-8.5 s after the move. Each check also emits `staleness_changed` twice
(start, end): Sensorgram redraw 65-90 ms each.

## Fixed (2026-12-01): the table repainted everything for a move

`RoiTreeModel._adopt` announced every cell of every row after every in-place rebuild, and `RoiTreeView.dataChanged` answered a values-only change with
`viewport().update()` (the whole viewport, whatever range). Now `_adopt` compares each row / header with what was on show and announces only the ones that
differ (everything else that decides a cell is in `_cells_context()`; when it differs, all rows are announced as before) and the view draws only the rows
named (`values_changed_rect`). A moved ROI with X/Y hidden still changes its row (the row holds them), so that one row (+ its group header) is redrawn;
nothing else. Tests: `OnlyChangedRowsAreAnnouncedTest` (property: every cell whose answer changed is in an announced row; mutation-checked), 472 ROI-table tests pass.
Not re-measured in the real app; `tools/roi_table_timing.py` (pixel hashes) not run (a visual run, needs the maintainer's OK).
Not explained: 16 of 36 slow paints have no rebuild or selection before them (median 182 ms): hover / scroll paints while background threads hold the
interpreter lock (the check thread runs 4 s of Python after every edit).

## Autosave capture: what the 44 MB is (read-only look at the real session, 2026-12-01)

`session.json` is 47 MB on disk; **99.6 % is `chromatic.models`: 69,030 fitted records** (one per frame, 2,655 cubes x 26 wavelengths). Every autosave
(any ROI edit) rebuilds all of them on the GUI thread: `ChromaticModule.models()` sort 60 ms + `_flat_asdict` 824 ms + the GC passes those 69,030 new
dicts / lists trigger (0.2-0.5 s) = the 0.6-2 s `session.capture`; then the worker's `json.dumps` of that list takes 1.5 s and holds the interpreter lock.
A ROI edit never changes a chromatic model, and `ChromaticTransformModel` is not frozen. Options (not built): (a) a revision counter in `ChromaticModule`
(bumped wherever `_models` / `_landmarks` / settings change) and `prepare_session` reusing the encoded list while it is unchanged: byte-identical file, saves
~1-1.4 s of the GUI thread per edit; (b) also keep the encoded JSON text of that section so the worker does not dump it again (1.5 s of lock) - needs the writer to splice
text; (c) a separate chromatic file: a saved-format change (needs a migration plan).

## Chromatic models are one fit per wavelength, saved once per frame (maintainer's observation, analysed 2026-12-01)

Real session, read-only (`scratchpad/cc_redundancy.py`, `cc_runs_prototype.py`): the 69,030 saved records hold **26 distinct bodies, one per wavelength**; for each wavelength
all 2,655 cubes have the *same* record, number for number (affine, shifts, rmse, scores, counts). `ChromaticModule.refit()` says so itself ("fit once per unique wavelength, applied
identically to every cube; per-cube variation is a later extension"), yet `_models` and `session.json` hold one copy per (cube, wavelength).

Prototype (run-length form: one entry per wavelength per run of consecutive cubes with identical numbers, `{..., "cubes": [[0, 2654]]}`): 26 entries, **10 KB instead of
27.5 MB** (session.json ~47 MB -> ~0.3 MB estimated); expanding gives back **all 69,030 records exactly** (dataclass equality, float bits included). Building the runs from today's
69,030-record dict takes 0.8 s, expanding 0.4 s, so **a format change alone does not remove the GUI-thread capture cost** (it would still scan 69k objects): the gain needs the module to hold
the runs itself (`affine_for` finds the run by wavelength + cube), which also makes `models()`, `fitted_affines()` (69k matrices into `affine_reach`), the undo snapshots
(`dict(self._models)` per landmark / refit command) and the Export carry (`_carry_model` x 69k) cost O(26). Nothing modifies a model after it is made (no assignment found).
Scan hashes read `affine_for` per frame, which gives the same numbers, so no scan goes stale and `SCAN_ALGORITHM_VERSION` is untouched. Format: session schema 1.17 -> 1.18 (additive),
reader accepts the old `models` list and the new runs, writer writes runs (the migration = the next save); an older build reads a 1.18 file "minus the fields it does not know" (no
chromatic correction shown) and refuses to save over it (`refuse_to_overwrite_newer_session`).

### Built 2026-12-01 (maintainer approved "do compact form"); uncommitted

`image_tools/chromatic/model_table.py` (`ModelTable`, `ModelRun`: immutable, Qt-free); `ChromaticModule` holds `_fits` (a `ModelTable`) instead of the per-frame dict, `refit` makes one record per
wavelength and stretch of cubes (`ModelTable.from_fit`), undo snapshots are the table itself, `fitted_affines()` gives one matrix per run, new `model_table()`; `models()` still gives one record per
frame (tests, tools; ~0.4 s, not for per-edit use). `storage/session.py`: schema **1.18**, `SessionState.chromatic_models` is a `ModelTable` (a tuple of records is turned into runs), the file
holds `chromatic.model_runs`; `_decode_chromatic_models` reads `model_runs` or a 1.17 file's `models`. `session_carry._carry_chromatic` maps once per run. `app_rewrite.capture_session` passes
`chromatic.model_table()`. Old file -> new reader -> table is exact; the next save writes the new form (the migration).

**Real-session check** (`scratchpad/cc_real_check.py`; the dataset was only read, the new file went to a temp folder): the 1.17 file read by the new reader gives 26 runs; **all 69,030 records
identical bit for bit** (`repr`) to the old reader's; chromatic part of the autosave capture **870 ms -> 0.05 ms**; file **47.1 MB -> 0.30 MB** (same indent), write 9 ms, load 21 ms + 0.9 ms decode
(was `json.load` 0.9-2.6 s + decode 0.4 s). The one-time cost is the first open of an old file: building the runs from 69,030 records takes ~1.4 s (in the session load thread). Scan hashes read
`affine_for` per frame, which returns the same numbers, so no cube goes stale. Tests: `tests/unit/test_lspri_chromatic_model_table.py` (18; mutation-checked on the `-0.0` rule), the memo and
writer tests updated, 11 schema-version pins 1.17 -> 1.18.

## Open (needs a decision)

1. Not re-measured in the real app (the autosave stall in the log): repeat select-move-deselect and look at `session.capture` / `session.write` / `gui.stall`.
2. Further cut in `snapshot_source`: resolve ROIs once per `RoiToolbox.geometry_segment` instead of once per cube; needs an optional `ScanSource` field. Probably
   not needed after the copy fix (0.26 s).
3. The check runs after every ROI move because a moved ROI's cells really are stale; making it incremental (only the moved ROI's cells) is a large change.
