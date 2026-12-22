# ROI position tuning: performance audit (2026-11-30)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

> **RETIRED 2026-11-30.** The ROI position tuning described here was removed (git tag `roi-tuning-final` in the eva repository); why: `roi_tuning_objective_vs_blob_2026-11-30.md`. Kept as the record of what was tried and measured.

Read-only audit of the lattice scan (`analysis/roi_tuning_run.py`, `roi_tuning_task.py`, `scan.py`). **Nothing was measured today**: the test Zarr is outside what the
agent may open, so every number below is from `roi_position_tuning_2026-10-28.md` / `roi_subset_scan_bottlenecks_2026-10-28.md`, or is a stated estimate from them.
Engineering priority served: 5 (speed), with priority 1 kept by "identical numbers at any change" (Accept copies trial numbers into `scan.h5` bit for bit).

## Status (same day, later)

Maintainer: none of the "needs the maintainer" options (fewer positions, shared offset, anchor-cube handling, cube decimation) is wanted; steps 0 and 1 go ahead.

* **Step 0 built (uncommitted):** `scan.py` `run_cube` now times `layout` (pixel layout + read plan) apart from `read` (the fetch only), `prepare` and `reduce`; `analysis.scan_done` /
  `analysis.scan_cube` and `tuning.lattice_scan` log `busy_layout_s`. Meaning of the old numbers moved: a chunk read's layout time used to be inside `read`, a whole-plane read's inside
  `prepare`. `reduce` no longer includes copying the result into the cube's arrays (it did not before the rewrite of the loop either: the mark is taken right after `reduce_frame`).
* **Step 1 built (uncommitted):** `ScanTask.warm_pool()` (None in Normal mode and while a scan runs) is passed to `RoiTuningModule(warm_pool=...)` and on to `RoiTuningTask` in `app_rewrite.py` (not a separate line: that file is at its size budget); the trial passes the pool
  to `run_lattice_scan(warm=...)` and trims it after the scan (also after a cancel or failure). Numbers cannot change (the pool only supplies processes); pinned by
  `test_lspri_roi_tuning_run.py` (warm pool gives the same matrix) and `test_lspri_analysis_warm_pool.py`. **Not measured**: the 5-6 s saving is the `scan.py` docstring's figure.
* **Read-once job built (maintainer: "continue"):** the read-once job, `analysis/scan_lattice.py` (`LatticeJob` = frames of one chromatic affine, all positions;
  `run_lattice_job`), used by `run_lattice_scan` (`roi_tuning_run.lattice_jobs`, `frames_per_job`). The worker builds the layouts of all positions once per affine, reads the union of their
  pixels once per frame and reduces it at every position with the ordinary `reduce_frame`. The ordinary scan (`run_cube`) is untouched. Where chunk reads do not apply the plane is read
  once and each position is prepared as before. Pinned by tests against the ordinary whole-plane scan of the moved ROI table on every Zarr layout (`test_lspri_zarr_partial_reads.py`,
  `LatticeChunkReadTests`: 3 shard/chunk layouts, a rotated export with NaN pixels, reader failure, 2 worker processes, **6 plane reads for 9 positions x 6 frames**) and by
  `test_lspri_roi_tuning_run.py` (job size 1, 2, 5, automatic give identical matrices).
* **Measured** (scratchpad `bench_lattice.py`, synthetic OME-Zarr at the real frame size 1275 x 799, 80 px chunks, per-image shards, 4 processes, both paths on an already started pool;
  random pixel values, so I/O and reduce are representative, the real data's mask / chromatic mix is not). Numbers identical to the old path for every position and cube (`np.array_equal`).

  | case | OLD wall | NEW wall | busy read OLD -> NEW | busy reduce | busy layout OLD -> NEW |
  |---|---|---|---|---|---|
  | 20 ROIs, 5x5, 8 cubes x 26 wl | 16.7 s (2nd rep; 28.6 s cold) | 5.5 s | 50-64 s -> 3 s | 12.7 -> 12.5 s | 1.2-4.7 -> 2.2-2.9 s |
  | 160 ROIs, 3x3, 4 cubes x 26 wl | 9.8 s (2nd rep; 19.9 s cold) | 7.5 s | 15.6-21 s -> 3.1 s | 14.3 -> 13.5 s | 1.3-4.6 -> 7.1-7.8 s |

  Read: 3-5x for 20 ROIs; 1.3-2.5x for 160 ROIs, where the reduce stage is the floor (as estimated) and the layouts cost more: with only 4 cubes a job holds 4 frames of an affine, so each job builds
  its 9 layouts for 4 frames. With the real 57 cubes a job holds 22 frames at 160 ROIs, so that cost should shrink to roughly a seventh of the reduce time: **re-measure on the real data**
  (log `tuning.lattice_scan`: `busy_layout_s`, `busy_read_s`, `busy_reduce_s`, `jobs`). A fresh pool (Normal mode) adds ~6 s to both. Idea, not built: hand a whole affine group to one worker
  (`cubes_per_task` = jobs per group) so its layouts are built once; costs coarser progress / cancel (7-20 s per task at 160 ROIs), so only if the real log shows layouts matter.
* **Open, not started:** centre position from `scan.h5` (finding 3).

## Where the reads come from

`run_lattice_scan` (`roi_tuning_run.py:182-194`) makes one `CubeJob` per (position, cube) and hands all of them to `scan_cubes`. Every job re-reads every frame of its
cube. A 5x5 lattice over 57 cubes x 26 wavelengths = 1,482 frames is therefore **37,050 frame reads** (25 x), although the pixels needed at the 25 positions are almost
the same (a 1 px shift never leaves the 80 px chunks the centre already needs). Nothing is kept between positions: `read_plane_pixels` caches only the shard *index*
(`plane_reader.py`, `_shard_index`), not decoded chunks.

Several ROIs are **not** the multiplier for reading: they are shifted together, so a frame is read once per position for all of them (the cost grows with the union
of their chunks, 160 ROIs touch ~all 160 chunks). The multiplier is the number of lattice positions. ROIs multiply only the reduce stage.

Why the loop is shaped like this: jobs are in point-major order (`roi_tuning_run.py:181`) so that a worker keeps reusing its `LayoutCache` (one layout per
position and wavelength, `scan.py:182`, cache bounded to 64 subset layouts, `frame_reduce.py:684`). Reading once per frame and keeping the layouts cached pull in
opposite directions in the current job shape; that is the design problem (below).

## Findings, largest first

| # | Finding | Evidence | Estimated gain |
|---|---|---|---|
| 1 | Every position reads and decodes every frame again (25x for 5x5) | code above; busy per frame 3.6 ms read + 1.3 ms reduce (20 ROIs, 5x5), 16 + 14.5 ms (160 ROIs, 3x3) from the 10-28 doc | 20 ROIs: ~3.4x less busy time; 160 ROIs: ~1.9x (reduce becomes the floor). Estimate, not measured |
| 2 | The tuning run never uses the Performance-mode warm pool: `run_lattice_scan` has a `warm` parameter (`roi_tuning_run.py:160`) but `RoiTuningTask._scan_and_fit` (`roi_tuning_task.py:191`) does not pass one, and only `ScanTask` owns a `WarmPool` (`scan_task.py:119`). Each run starts a fresh pool | `scan.py:319` docstring: starting workers costs 5-6 s | 5-6 s per run, i.e. ~40 % of a 13 s run (6 ROIs, 3x3), ~11 % of 49 s (20 ROIs, 5x5) |
| 3 | The centre position (0, 0) is rescanned although `scan.h5` usually has exactly those numbers (the lab's `--check` proves they are identical) | 10-28 doc | 1 of 25 positions (4 %); 1 of 9 for 3x3 (11 %) |
| 4 | Drift-baseline anchor cubes (`extra_cubes`, `roi_tuning_module.py:566`) are scanned at **every** position | code | Unknown: depends on how wide the anchors are. If they cover long stretches, this can dwarf the 57 cubes of the two steps |
| 5 | The "read" stage timer (`scan.py:176-186`) includes the layout build and read-plan `np.unique`, not only the chunk read, so the split read / layout is not known | code | Needed to size finding 1 correctly |
| 6 | Fits (`compute_traces`) are 5-8 % today; they stay small (25 x ROIs x cubes 1-D fits, in a helper process) | 10-28 doc | none; becomes 15-25 % after finding 1 |

Not a problem: plan building, hashing and the snapshot happen once per run (prefix ~1.4 s), Accept takes two snapshots and two plans of the 57 cubes (about the
same again, once per Accept), the refit after a settings change does no scan.

## Proposal

**Step 0, no behaviour change.** Split the `read` timer into layout / read-plan / chunk read / gather (one aggregated debug line per run, as the performance rules ask).
Needed before finding 1 is sized.

**Step 1, small, safe: use the warm pool for tuning (finding 2).** The tuning task asks the same owner as `ScanTask` for the pool and passes `warm=`. No numeric effect.
Design question: who owns the pool (a documented method on `ScanTask`, not touching its internals). Accept already refuses while a scan runs, and a trial and a scan
should not run together either.

**Step 2, the main change: one read per frame, all positions reduced from it (finding 1).** New job shape for the lattice only (the normal scan is not touched):
a job = one chromatic affine (in practice one wavelength) x a range of cubes. The worker builds the 25 position layouts **once** for that affine (25, not 650, so memory
stays bounded: 25 x ~9 MB at 160 ROIs), then for each cube reads the frame **once** at the union of the 25 layouts' pixels and reduces it 25 times by
indexing the union into each layout. Same float32 pixels, same reduction code, so the numbers must be identical to today's; that is pinned by a test that runs old
path vs new path on a synthetic Zarr at worker counts 1, 3 and automatic, and by the lab's `--check` against `scan.h5` on real data. Worker count from `lspr_core.perf`
as today; the new pool, if any, is registered in `tests/unit/test_parallel_work_follows_perf_rules.py`.
Things to check first: whether `chromatic_affine(cube, wl)` (`scan_jobs.py:322`) really depends on the wavelength only (if it also depends on the cube, jobs are grouped by identical affine bytes instead); that the union read stays a partial read (`PARTIAL_READ_MAX_SHARE`); the ignore mask, which belongs to the frame and is the same for all positions.
After this the reduce stage (25 x per frame) is the floor. Faster reduce by convolution or incremental sums is **rejected**: sums in another order differ in the last
digits and Accept must be bit-identical to a real scan.

**Step 3, small (finding 3):** take position (0, 0) from `scan.h5` when the cell hashes say it is current; only when the saved cell and the trial cell are the same recipe.

## Needs the maintainer (science, not speed)

* **Fewer positions.** Edge-of-lattice picks mean one lattice is not the answer anyway (10-28 doc). A coarse-to-fine search (3x3, move, 3x3) or a sparse pattern plus a local surface fit needs 9 or fewer positions instead of 25: 2.8x, on top of everything above. It changes what is measured, so it is your call.
* **Whole-array mode** (open question 3 of the 10-28 doc): the best offset looks shared by nearly all ROIs; estimating it from ~20 ROIs and applying it to all cuts the ROI count, which is what multiplies the reduce stage.
* **Anchor cubes (finding 4):** scan them only at the centre position and take the drift curve as position-independent, or keep exact. Changes numbers against the Sensorgram, so a before/after comparison would be needed.
* **Decimating cubes** (every 2nd cube of a step): halves the work and widens the delta uncertainty by ~1.4x; only if you accept that.

## Real-run finding: layout cache thrash (2026-11-30, evening)

First real run with the new log lines (`tuning.lattice_start` / `tuning.lattice_job`): 12 ROIs, **81 positions** (9 x 9), 74 cubes x 26 wl = 1,924 frames, 78 jobs of <= 32 frames; estimated 17 min. Busy time of a
32-frame job: **layout 40-43 s**, read 0.5 s, reduce 5 s. A 10-frame job spent 13.7 s on layouts, a 32-frame job 43 s: 1.3-1.4 s per *frame*, so nothing was cached.

Cause: `run_lattice_job` asked `worker.layouts` (LayoutCache, 64 subset entries) for every position's layout at every frame. 81 > 64 and the order is the same each frame, so LRU evicted the layout
needed next every time: all 81 layouts were rebuilt per frame (and the union read plan, keyed by layout ids, with them). The earlier bench used 25 positions or fewer, below the 64 limit, so it never showed.

Fix (`scan_lattice.py`, `layouts_of`): the job keeps the layouts of its current affine and shape in a local variable, built once per affine. Test:
`LatticeChunkReadTests.test_a_lattice_wider_than_the_layout_cache_builds_each_layout_once_per_affine` (486 builds before, <= 81 after; numbers still equal the ordinary scan).
Synthetic 12 ROIs, 9 x 9, 4 cubes, 4 workers: NEW 3.8 s vs OLD (per position and cube) 12-18 s, identical numbers. Extrapolated to the real run (busy: reduce ~155 s, layout ~100 s, read ~20 s): about 70 s wall at 4 workers.
Left over: each job still builds its 81 layouts once, ~1.3 s, i.e. ~35 % of the remaining busy time with 78 jobs; longer jobs (`FRAME_WORK_PER_JOB`) would cut that at the price of coarser progress / cancel.

**Real-data check after the fix (2026-11-30, 14:23, real app driven through UI Automation, same 12 ROIs / 9 x 9 / 74 cubes):** `tuning.lattice_scan` wall 94 s (whole trial 96 s) instead of the estimated 17 min.
Busy: layout 85 s (1.1 s per job instead of ~42 s), read 22.6 s, reduce 259 s, 4 workers (tuned count). Reduce is 70 % of the busy time and is the floor; layout is 23 % (78 jobs x 81 layouts).

**Longer jobs (2026-11-30, 14:33, real app, same trial):** `FRAME_WORK_PER_JOB` 32000 -> 80000, `MAX_FRAMES_PER_JOB` 64 -> 128: 26 jobs (one per wavelength, 74 frames) instead of 78. Scan wall 94 s -> 84 s (trial 96 -> 87 s);
busy layout 85 -> 34 s, read 23 -> 20 s, reduce 259 -> 263 s (unchanged, the floor). A job is now ~10 s of work: progress steps and cancel are coarser than before (cancel waits for the running jobs).
Not done, needs the maintainer: worker count. The app runs `analysis.scan` at "4..4 workers (start 4, manual)" on 4 cores / 8 threads. Synthetic 12 ROIs x 81 positions x 8 cubes (warm pool, wall): 2 workers 10.3 s,
4 workers 6.3 s, 6 workers 6.5 s (26 jobs do not divide into 6), 8 workers 4.7 s: 8 is ~1.35x faster than 4 although each frame's reduce gets slower (busy 14 -> 20 s: threads share cores). Reduce is already the
mean-only fast path of 2026-11-28 (profile: `_mean_std_in_blocks` 57 %, gather `np.take` 16 %), so what is left of it is the worker count.
