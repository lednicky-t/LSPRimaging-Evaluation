# ROI position tuning: compass search (built 2026-11-30)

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
