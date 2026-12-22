# ROI position tuning: compass search (built 2026-11-30)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

> **RETIRED 2026-11-30.** The ROI position tuning described here was removed (git tag `roi-tuning-final` in the eva repository); why: `roi_tuning_objective_vs_blob_2026-11-30.md`. Kept as the record of what was tried and measured.

Engineering priority served: 5 (speed), with 1 kept: every number of a visited position is the one a lattice trial gives there (bit-identical, pinned by a test); a search only decides *which* positions to scan.
Study that led here: `roi_position_tuning_search_study_2026-11-30.md`.

## What it is
Settings (gear): **Method** = "Every position of a lattice" | "Compass search". Compass: each ROI looks at a 3 x 3 block around where it is (first block ~4 px wide), moves to the best of what it has seen, and when the
best is the middle halves the step: 4, 2, 1 px for a 1 px pitch (the pitch = the finest step), 4, 2 px for 2 px. Limit: a ROI is never tried more than 16 px from where it is (`COMPASS_MAX_RANGE_PX`); one that ends there is reported.
Code: `analysis/roi_tuning_search.py` (the walk + the loop, pure), `roi_tuning_run.scan_slots` (the scan of any list of ROI sets, every frame read once), `roi_tuning_task._search` (wires scan / fits / ranking), module + tab + overlay.
Each ROI has its own path, so a scan *slot* holds a different shift per ROI (`roi_tuning.shifted_roi_set_each`); a ROI that is finished is not scanned in later passes. A result is the usual `TuningResult` over the positions any ROI visited
(`matrix.visited` says who went where; unvisited = NaN / not scanned); Accept, export, crosses, undo work as before. No interpolation (no lattice).

## Two things found on the real data (12 ROIs, 74 cubes, LbL zarr)
1. **Smoothing noise over everything visited distorts the objective.** `snr_smooth` fits a quadratic to the noise over the positions it is given. A walk passes positions with several times the noise (ROI 20 at y = -16: 0.31-0.58 against 0.09),
   which a quadratic cannot follow; the smoothed noise at the best position came out 16 % too high and the walk stopped 6 px short of the lattice's best (regret 12 %). Now each ROI is judged only in a window of 2 block-steps around its walk
   (`roi_tuning_search.windowed`), during the walk and in the final ranking, and only those crosses are drawn.
2. **The saved metric made every trial empty.** Template shift with reference cubes 0-9 while the steps are cubes 67-175: a template trace is a gap without its reference cubes, so "No ROI could be ranked". The trial now scans the template's
   reference cubes too (`_template_cubes`, listed in the preview: "10 more for the template's reference cubes"); a reference range with no measured cube is refused with the reason; a refit that needs reference cubes the trial did not scan marks the result out of date.

## Measured (headless, real session, 4 workers, same conditions; the full 9 x 9 at 2 px = truth)
| | positions per ROI | passes | wall | picks equal to the grid's | regret mean / max | distance mean / max |
|---|---|---|---|---|---|---|
| full 9 x 9 lattice | 81 | 1 | 90 s | - | - | - |
| compass, 2 px pitch (4, 2 px) | 21.9 | 6 | 48 s | 10 of 12 | 0.36 % / 3.28 % | 0.4 / 2.8 px |
| compass, 1 px pitch (4, 2, 1 px), saved template metric | 33 | 8 | 76 s (84 cubes) | - | - | - |
Regret = how much lower the grid's own objective is at the compass pick than at the grid's best. The two ROIs that differ are within the noise of the full grid's own pick. A first block of 8 px (pitch 2, factor 4) cost 30 positions and 7 passes: now 4 px.

## Does a cache help? (asked 2026-11-30) - not worth building now
Per pass (12 ROIs, 8 slots, 4 workers): busy reduce ~24 s, read ~5.5 s, layouts ~2.7 s, fits + ranking ~0.6 s wall. Read is ~15-18 % of the busy time, i.e. ~1.4 s wall per pass; a decoded-pixel cache would save at most ~10-12 % of a run.
It would hold the pixels of every ROI's +-16 px window for every frame: ~0.8 MB x 1,924 frames = ~1.6 GB (RAM or a temp file), tied to the dataset, the session and every image setting (rotation, background, chromatic): a lot of state to keep correct for a 10 % gain.
What already is cached and now works because the search keeps ONE worker pool for all passes (before: a new pool, 6 s and cold caches, per pass: 196 s -> 104 s): the shard indexes and layouts inside the workers.
The costs that remain are the reduction (~3 s busy per slot at 12 ROIs, proportional to slots x ROIs) and idle ROIs padded into a slot (~30 % of the executed ROI-slots). Open idea: a ROI subset per slot (needs `LatticeJob.roi_subset` per slot), ~15 % of the reduce.

## Progress bar and ETA of a search (2026-11-30)
Problem: the bar gave every pass an equal slice (`pass / (stages + 2)`), but the number of passes is not known in advance and the passes differ (the first has 9 positions per ROI, later ones 3-8, and fewer ROIs are scanned as they finish): the bar ran at a different speed in every pass and the indicator's ETA (elapsed / fraction) jumped.
Now (`analysis/roi_tuning_forecast.py`, used by `run_compass_search`): the **work** of a pass = `slots x active ROIs + 30` (reduction is per slot and ROI; read / layouts / fits are about 30 slot-ROIs, from the measured pass costs above). The work still to come is forecast from a small model of a walk: at each step size the first decision moves with chance `a`, a decision after a move with `c` (both learnt per size from the walks so far, shrunk towards 0.5); a ROI needs the move passes left at its size plus, for each smaller size, one block pass and its moves; the search ends with its slowest ROI (+0.3 sd margin); slots per pass follow the number of active ROIs (`8 - 5 x 0.75^(active-1)`: a block asks for up to 8 new cells, a straight move for 3). Once a pass has been timed the work is turned into seconds at the speed measured so far (first pass excluded once there are others: pool start and cold caches; discounted by 1.5 while it is all there is): `fraction = elapsed / (elapsed + remaining)`. The bar never goes back (a forecast that grows only stalls it), never reaches 1, and the message says "pass n of about m". The log line `tuning.search_pass` now carries `pass_s` and `forecast_passes_left`.
Checked on **simulated** searches only (12 ROIs, random peaks, noisy bowls, a pass costing `0.25 s x work`, 150 runs per setting; `tests/unit/test_lspri_roi_tuning_search.py::ForecastTests` pins the shape): ETA error as a share of the whole run, mean |error| at 25 / 50 / 75 % of the time: 1 px pitch 12 / 15 / 8 %, 2 px pitch 6 / 15 / 15 % (old equal slices: 17 / 19 / 19 % and 6.5 / 11 / 13 %, with the bar past 100 % in the late passes). Early in the first pass it cannot be good (nothing is timed yet); a first pass 1.8x slower than the rest leaves the ETA 40-60 % of the run too long until the second pass is done. **Measured on the real session** (40 ROIs, 162 s; see `roi_tuning_objective_vs_blob_2026-11-30.md`, last section): predicted total / true total 0.99-1.03 from 30 % to 60 % of the time, 1.10-1.15 late, 1.3-1.9 in the first pass (nothing timed yet). The first version of this wiring did not work: the task relayed the scan's own fraction (fixed 2026-11-30, tested). The constants (30, 0.75, 0.3, 1.5, prior 0.5) come from the doc's measurements and the simulation. To check on real data read `tuning.search_pass` (`pass_s`, `forecast_passes_left`) in the log against the passes that really followed.
