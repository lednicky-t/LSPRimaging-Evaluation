# ROI position tuning: can a search replace the full lattice? (2026-11-30)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

> **RETIRED 2026-11-30.** The ROI position tuning described here was removed (git tag `roi-tuning-final` in the eva repository); why: `roi_tuning_objective_vs_blob_2026-11-30.md`. Kept as the record of what was tried and measured.

Engineering priority served: 5 (speed), with 1 kept: a search only ever *scans* positions, and a position's numbers do not depend on which other positions are scanned with it.

## Method
Real data (the LbL OME-Zarr, the user's session, 12 neighbouring ROIs 17-22 and 33-38, baseline cubes 67-123, signal 159-175, 74 cubes), the app's own modules run headless (scratchpad scripts `full_grid.py`, `search_sim.py`).
Full 9 x 9 lattice, pitch 2 px (+-8 px), objective `snr_smooth`, template-shift metric with reference cubes 67-76. Then every search strategy was **replayed** on that surface: it only sees values at the
positions it has "visited", and the noise smoothing of `snr_smooth` is refitted from the visited positions only (what a real search could compute).
Replay is exact: a real 3 x 3 run at 4 px pitch gave baseline/signal mean, SD and noise **bit-identical** to the same nine positions of the 9 x 9 run (max difference 0.0).

## Finding 0 (not about search): the saved template reference cubes made every trial empty
The session's metric is `template` with reference cubes 0-9, which are not among the cubes of the two steps (here 67-123, 159-175). A template metric then gives gaps ("No ROI could be ranked").
The app run of 14:33 used the same saved metric, so it very likely ranked nothing either (never looked at on screen). Open: let the trial add the template's reference cubes to the scan, as it does for drift anchors, or say so in the preview.

## The surface
Smooth, broad, single-peaked bowls (all 12 ROIs). The best x was the centre for all 12; y differed. 12 of 12 ROIs would move (+2 to +23 % objective), by up to 8 px; ROIs 20 and 21 peak at the lattice edge (-8 px): the grid cannot see beyond its edge, a search can keep walking.

## Replay (truth = best of the full grid; regret = 1 - truth value at the pick / truth maximum)
| strategy | positions per ROI | passes | same pick as the grid | regret mean / max | distance mean / max |
|---|---|---|---|---|---|
| full 9 x 9 | 81 | 1 | 12/12 | 0 | 0 |
| coarse-to-fine, 3 x 3 at strides 8, 4, 2 px | 23.8 | 3 | 11/12 | 0.20 % / 2.36 % | 0.4 / 4.5 px |
| compass pattern search (3 x 3 at 4 px, walk to the best, then 2 px) | 20.1 | 2-4 | 10/12 | 0.16 % / 0.99 % | 0.3 / 2.0 px |
| quadratic jump, 2 passes | 15.6 | 2 | 8/12 | 0.67 % / 4.62 % | 0.7 / 2.0 px |
| 5 x 5 at 4 px, one pass | 25 | 1 | 8/12 | 2.07 % / 10.7 % | 1.0 / 4.0 px |
| 3 x 3 at 4 px, one pass | 9 | 1 | 2/12 | 5.34 % / 13.4 % | 2.0 / 4.0 px |
The full grid's own pick is only noise-level better than its neighbours (the noise of a position is known to ~13 %), so "same pick" is stricter than needed; regret is the fair number.
Only 12 ROIs, from one array and one dataset, strongly correlated: this is evidence, not proof.

## Cost
Passes are sequential (the next positions depend on the last result) and each pass re-reads every frame, pays fits and dispatch (~5 s wall warm; first read after a cold file cache was 67 s for 9 positions vs 24 s warm).
Measured: ~0.92 s wall per position for 12 ROIs at 4 workers (reduce 3.2 s busy, layouts 0.4 s busy per position). Estimates (12 ROIs): full 9 x 9 ~85 s (measured 87 s); coarse-to-fine 25 position slots over 3 passes ~40 s;
compass 27 slots over 4 passes ~49 s. Slots are the *maximum* over ROIs per pass, ROIs that need fewer idle. The saving grows with the ROI count: reduce is proportional to ROI x position, so for 160 ROIs the limit is
81 / 25 = 3.2x (about 10 min -> 3 min at 4 workers, estimate).

## What building it needs
Each ROI follows its own path, so a position "slot" holds a different offset per ROI: the tuning matrix, objectives, ranking and the overlay crosses move from one offset per position to one offset per (slot, ROI).
The scan itself needs nothing new (ROIs do not interact: `interacting_pairs=0`; a slot is a ROI set where ROI i sits at its own offset). Final pick must be a scanned position (Accept copies exact numbers; an interpolated centre cannot).
