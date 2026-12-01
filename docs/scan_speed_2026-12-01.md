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

## Next candidates (not built)

* **Ignore-mask lookups once per wavelength, not per frame.** Every frame's ignore mask has the same key in every cube (one per wavelength), but the
  reduction gathers it at the ROI pixels (1.0 ms) and finds the masked ones (1.9 ms) again for each of the 69 k frames: ~3 ms of the ~17 ms
  reduction, cacheable per (layout, `FrameJob.ignore_key`) in the worker. Same bytes by construction.
* The NaN pixels come only from the export's `valid_mask` (2,510 at the ROIs, the same every frame): the drop positions (1.3 ms) could be reused
  when the NaN pattern equals the cached one (a 0.4 ms check).
