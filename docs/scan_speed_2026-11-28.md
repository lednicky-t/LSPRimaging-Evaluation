# Scan speed: where the 13 minutes go, and the reduction fast path (2026-11-28)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Question: the last full scan (80 GB, 2,655 cubes x 26 wavelengths x 160 ROIs, 69,030 frames) took 796 s. Can each frame be made cheaper?
Log: `logs/lspri-20261128-115553-21972.jsonl` (`analysis.scan_done`, 2,655 `analysis.scan_cube` lines). Engineering priority served: **performance (5)**,
with **correctness (1)** pinned by tests: every stored number is bit for bit what it was.

## What the log says

| | per frame | share of worker busy time (3,097 s over 4 workers) |
|---|---|---|
| read (chunks from disk + decode) | 17.7 ms | 39 % |
| reduce (`reduce_frame`: mean + std of 160 ROIs) | 26 ms | 58 % |
| shard index (part of read) | 1.2 ms | 3 % |

Steady from cube 5 to the end (read 0.40-0.53 s, reduce 0.55-0.77 s per cube; the six slow reads are start-up). Writing (103 s) runs on its own thread and is
never waited for (`write_wait_s` 0.02). Start-up (check, prepare, first cube) is ~15 s of 796.

## Why reduce was 26 ms when a single process does it in 14 ms

Reproduced on this laptop (synthetic 879 x 1279 frame, 160 circles of 60 px: 596,388 pixels): `reduce_frame` takes **14 ms alone and 27 ms with four
processes running** (the log says 26). It is **memory-bound, not compute-bound**: four processes give 2x the throughput of one, six give nothing more.
So every array that is allocated, copied or gathered per frame costs more with four workers than its single-process time shows. Measured per 600 k pixels:
a fresh float64 array 1.1 ms vs the same work in an existing one 0.27 ms (page faults); `np.bincount` for a count 0.95 ms; `mean[roi]` gather 1.5-2.3 ms.

## What changed (`analysis/frame_reduce.py`, `_reduce_mean_from_layout`)

Used when `processed is None` (the scan: values at `layout.needed_flat`) and `methods == ("mean",)`. Every other call (a whole frame, median / trimmed mean /
plane fit, tools, tuning) takes the old code unchanged.

* ignored and non-finite pixels are looked up **once over the pixels any ROI reads** (`needed_flat`), not once per aperture pixel; when none is dropped the
  counts are the layout's own and nothing is re-counted or filtered;
* when some are dropped, they are not removed from the arrays: their value and squared deviation are set to 0.0, and adding +0.0 to a float64 sum changes
  nothing, so each bin sum is the one the filtered arrays gave, added in the same order. The counts come from the few dropped positions;
* per-thread work arrays kept between frames (`_scratch_array`; dropped by `release_scratch()` when a warm pool is trimmed);
* the squared deviations are built in place; the mean comes off block by block for ROIs of >= 256 pixels, by one gather for smaller ones.

## Verification

* `tests/unit/test_lspri_frame_reduce_mean_fast_path.py` (14 tests): both paths on the same pixels, **bytes compared**, for nothing dropped, a mask that
  touches no ROI, a mask over ROIs, NaN pixels, ROIs with no / one valid pixel, reference ROIs, small and large ROIs, float64 input, work arrays reused
  from a bigger frame, four threads at once. Checked that they catch damage: a 1-ulp nudge of the std fails 16 checks, dropping the ignore mask fails 5.
* End to end (`scan_cubes` on a synthetic OME-Zarr export, 3 cubes x 27 wavelengths, 160 ROIs of 60 px, per-wavelength affines, ignore masks on two
  wavelengths in three, 553,194 masked pixels, two reference ROIs): mean (25,920 values), std, `n_valid`, `n_nominal`, `n_masked` **byte-identical** to the
  old path. So **`SCAN_ALGORITHM_VERSION` is not bumped**: existing `scan.h5` files stay current.
* Existing scan / reduce tests (circle golden pins, local mask keys, reference ROIs, ROI independence, partial reads, scan integration) pass unchanged.

## Measured (interleaved, best of two; ms per frame of 160 ROIs, 596 k pixels)

| | 1 process before -> after | 4 processes before -> after |
|---|---|---|
| no ignore mask | 14.4 -> 9.4 (1.5x) | 28.1 -> 16.4 (1.7x) |
| mask that touches no ROI | 18.9 -> 10.1 (1.9x) | 37.6 -> 20.5 (1.8x) |
| mask over some ROIs | 22.8 -> 13.1 (1.8x) | 42.5 -> 25.8 (1.5x) |

Run-to-run noise on this laptop is about 10 %. **Expected effect on the 80 GB scan: reduce 26 -> ~15 ms per frame, the run ~24 % shorter (13.3 -> ~10 min).**
Not measured on the real dataset (its drive was not attached). **Compare the next real scan with `busy_reduce_s` (1,791 s before) and `frames_per_s` (86.9
before) in `analysis.scan_done`.**

Assumption to check: the 596 k pixels per frame come from the code comment in `_assemble_layout` and from matching the log (27 ms measured here with four
processes vs 26 ms logged), not from the real ROI layout. If the real ROIs are smaller the saving is proportionally smaller in milliseconds.

## Looked at and left alone

* **Read (39 %) is already near its CPU floor.** Warm, 176 chunks of 80 px, lz4: file read 0.3 ms, **decode 2.6 ms** (13.5 us per 12.8 KB chunk; calling
  `numcodecs.blosc.decompress` directly saves only 0.25 ms), paste 0.4, gather 0.7, float32 0.6, canvas allocation 0.4; ~8 ms in total, 13 ms with four
  processes. A reusable canvas / `np.take` variant was **slower** (`np.take` on uint16 is slower than fancy indexing). The logged 17.7 ms leaves ~4-5 ms per
  frame that is disk wait (cold files): a prefetch thread per worker could hide part of it. Not built: needs measuring on the real drive.
* **More workers do not help the reduction** (4 -> 6 processes: 146 -> 144 frames/s aggregate). Worth trying 5 workers or *Tune automatically* on a real scan,
  since read waits on disk and another worker could use that time.
* **`np.add.reduceat` for the mean's sums** is 9x faster than `bincount` (0.17 vs 1.55 ms) and would save ~1.9 ms per frame more. Not used: it is bit-identical
  only while every partial sum is exact in float64, which holds for raw 16-bit counts but is not guaranteed for background-divided values near zero. Could be
  used behind a "values are whole numbers" check if a further 15 % of reduce is wanted.
* The standard deviation's second `bincount` has to stay: its float64 sum is not exact, so its order (which `bincount` fixes) is part of the number.
