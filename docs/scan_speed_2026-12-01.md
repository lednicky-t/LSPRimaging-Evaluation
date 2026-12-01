# Scan speed on the real dataset: read-ahead, exact sums, leftover helper processes (2026-12-01)

Follow-up of `scan_speed_2026-11-28.md`, this time measured on the real LbL export (2,655 cubes x 26 wavelengths, 160 ROIs, uint16, chunk reads,
an ignore mask on every frame). Engineering priority served: **performance (5)**; **correctness (1)** pinned: every stored number is the same bytes,
so `SCAN_ALGORITHM_VERSION` is not bumped.

## How it was measured

`tools/scan_subset_lab/bench_scan_speed.py` runs the real `scan_cubes` (4 worker processes, as the app) on 80 neighbouring cubes (2,080 frames) of
the real export and saves every result array. "Before" ran from a git worktree of the committed code, "after" from the working tree. The export is
80 GB and the laptop has 32 GB, so a slice read once stays in the file cache: **each timed run used its own slice**, and before / after alternated.
Byte identity was checked on one slice run with both (`bench_scan_speed.py compare`): mean, std, n_valid, n_nominal, n_masked of 160 ROIs x 2,080
frames, **identical bytes**.

## The biggest effect was not in the scan: leftover Sensorgram helpers

The first baselines gave 25-29 frames/s (the 2026-11-28 log said 87). The machine had ~3.5 GB of RAM free and 73.6 of 82.9 GB committed: **18
orphaned helper processes** (~0.5 GB each) from the day's earlier launches, plus a stray whole-disk `find` (not the app's). With them gone the same
code gave 70-80 frames/s. Cause: the Sensorgram helper pool (`analysis/trace_pool.py`) was the one process pool whose workers had no parent watch;
`shutdown()` does not wait for the helper to hear it, so after a quick quit (or a crash) the helper waited on its pipe for ever. Fix: the watch moved
to `analysis/parent_watch.py` (shared by the scan pools, the scan check and now the helper); the helper ends itself within 5 s of the app
(`tests/unit/test_lspri_parent_watch.py`). `image_tools/mask/feature_map_run.py`'s pool still has no watch (it is not started at launch; not changed).

## Read-ahead (`scan._FrameReads`, `ScanSettings.read_ahead`, default on)

Each worker reads the next frames of a cube in a thread while it reduces the current one, at most `READ_AHEAD_FRAMES` (2) ahead. The reads are the
same calls on the same plans and every frame is reduced in order on the worker's own thread, so nothing computed changes
(`tests/integration/test_lspri_zarr_partial_reads.py` `ScanReadAheadTests`: same bytes on and off, chunk and whole-plane reads, worker processes,
a failed read raised at its frame, the thread's lead and end). New stage time `read_wait` (what the worker still waits for; `read` is now the
reader thread's time); logged as `read_wait_s` per cube and `busy_read_wait_s` in `analysis.scan_done`.

## Exact sums for raw counts (`reduce_frame(whole_counts=True)`)

When the values are the raw counts of a <= 16-bit integer export (the scan's chunk reads: `plane_reader.ome_zarr_chunks_are_small_integers`), the
mean's per-ROI sums use `np.add.reduceat` instead of `np.bincount`. Sums of whole numbers below 2**16 are exact in float64 in any order, so the bytes
are the same (tests: `WholeCountsSumsTests` re-runs every fast-path case on counts; a float32 sum planted on purpose fails them). **Gain is small on
the real ROIs**: 336 k pixels per frame (not the ~600 k assumed on 2026-11-28), so the two sums save well under 1 ms of a ~17 ms reduction,
inside the run-to-run noise.

## Result (4 workers, 80-cube slices, machine in the same state)

| | frames/s, one per slice | mean |
|---|---|---|
| before | 69.5, 76.9, 79.6, 73.9 | **75.0** |
| after (read-ahead + exact sums) | 79.4, 82.2, 84.6, 81.5 | **81.9 (+9 %)** |

Per frame (busy ms, worker thread): before layout 7 + read 19.5 + reduce 16.5; after layout 6 + read wait 5.8 + reduce 28. Read-ahead hides most
of the read, but the reader thread and the reduction now share four cores and the memory bus, so the reduction slows (16.5 -> 28 ms): the scan is
now **CPU-bound**, not disk-bound. Each slice includes the pool start (~5 s) and 26 layout builds per worker (`layout`, ~0.2 ms per frame over a
whole run), so a full run's frames/s is higher than these numbers.

## Ignore-mask lookup reused per (layout, mask) (built later on 2026-12-01)

The reduction used to gather the ignore mask at the ROI pixels and find the masked ones again for every frame, although a persistent mask is the
same processed-space mask for every cube at one wavelength (`build_scan_plan` already shares one array per authored frame + warp,
`scan_jobs.py`). Now `frame_reduce.ignore_lookup(layout, ignore)` does that once and returns an `IgnoreLookup` (bool per ROI pixel + masked pixels
per ROI, read-only); the worker keeps them in `scan._Worker.mask_lookup`, keyed by (id(layout), `FrameJob.ignore_key`), at most
`IGNORE_LOOKUPS_KEPT` (64, ~0.35 MB each), oldest dropped first. Per-frame (individual) masks have new keys, so they just miss and cost what they
did before. A frame with a mask but no key (hand-built jobs) is not cached. The lookup depends only on the mask and the layout, so the numbers are the
same bytes (`tests/unit/test_lspri_scan_ignore_lookup.py` re-runs every mean fast-path case with a lookup made beforehand, plus reuse over many
frames and the cache's keys / limit); `SCAN_ALGORITHM_VERSION` unchanged.

Measured (synthetic, real scale: 160 ROIs, 414 k ROI pixels, 45 k masked aperture pixels, ~2.5 k NaN; one process, 7 alternating runs of 40 frames,
`whole_counts=True`): reduce **9.24 -> 7.46 ms per frame (median, -1.8 ms, -19 %)**, bytes identical; one lookup costs 1.7 ms (once per
wavelength).

Real export (session `2026-11-20_174644`, 4 workers, 80-cube slices of 2,080 frames, every frame with an ignore mask; "before" from a worktree
of eva a21876f, alternating, each run its own slice):

| | frames/s | reduce, busy ms per frame |
|---|---|---|
| before (slices 0.50, 0.58, 0.66) | 81.4, 88.8, 87.6 = **85.9** | 27.6, 25.7, 26.4 = **26.5** |
| after (slices 0.54, 0.62, 0.70) | 85.0, 93.0, 89.6 = **89.2 (+4 %)** | 25.3, 22.5, 22.9 = **23.6 (-2.9 ms, -11 %)** |

Every "after" run is faster than the "before" run just ahead of it. The reduction saves the predicted ~3 ms; the wall-time gain is smaller because the
readers now hide less of the read (`read_wait` 6.1 -> 8.0 ms): the scan is moving back towards read-bound. Byte identity on one slice (0.50, both
versions): mean, std, n_valid, n_nominal, n_masked of 160 ROIs x 2,080 frames **identical bytes**.

## Next candidates (not built)

* The NaN pixels come only from the export's `valid_mask` (2,510 at the ROIs, the same every frame): the drop positions (1.3 ms) could be reused
  when the NaN pattern equals the cached one (a 0.4 ms check).
