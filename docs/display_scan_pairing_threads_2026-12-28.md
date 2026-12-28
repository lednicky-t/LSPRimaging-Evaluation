# Start-up reference pairing: one plan per file, read and pair side by side (2026-12-28)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## The problem

Opening the LbL session (1,973 cubes x 3,754 ROIs x 27 wavelengths, 1,996 sample ROIs with 4-16 linked reference ROIs each) spent 24-35 s
building the display view (`analysis.scan_paired` in the logs: read 9-12 s, pair 15-19 s, one after the other on one thread). It does not
freeze the window, but the Spectra and Sensorgram stay empty until it ends. The maintainer chose making the pairing faster (option B) over
storing the paired view between sessions (option A: a derived-data store, a decision of its own).

## Where the time went (synthetic block of the LbL shape: 39 cubes, ~310 ms per block x 51 blocks)

| Part | ms per block |
|------|------|
| `_Parts.put`: `(n_masked > 0).any(axis=-1)` | 70 |
| `_pool_into`: copying the sample rows | 30 |
| `_pool_into`: pooling `n_masked` over every reference ROI | 40 |
| `_pool_into`: the two sparse sums, masks, divide | ~80 |
| `pair_scan`'s ROI bookkeeping (Python over 3,754 ROIs) | ~30 |

## What was built

1. **Exact trims** (`analysis/reference_pairing.py`, `analysis/display_scan.py`):
   - `plan_pairing` does the ROI bookkeeping (which rows are samples, which references each pools, the sparse matrix, the notes) once per
     file; `apply_pairing` applies it to each block. `pair_scan` is now `apply_pairing(stored, plan_pairing(...))`, so every other caller is
     unchanged. A plan is refused for a file with other rows (`ValueError`); its arrays are read-only (threads share it).
   - The masked-pixel counts are pooled over only the reference ROIs with a count above 0 in the block (most are 0): whole numbers, so the
     same sums.
   - `mask_touched` as `(side 0 > 0) | (side 1 > 0)` instead of `.any(axis=-1)` over the two sides: the same array, 70 -> 7 ms per block.
2. **Threads**: the reading thread reads block after block (the file's lock allows one reader); each block is paired on a small pool while
   the next is read. A block writes only its own cubes of the view and the plan is only read, so the view is the same at any thread count
   (`tests/unit/test_lspri_display_scan.py` pins 1, 3 and automatic). At most `threads` blocks are paired at once, so memory stays bounded.
   Pool size from `lspr_core.perf` `pool_threads(PAIR_THREADS_CAP)` (registered in `tests/unit/test_parallel_work_follows_perf_rules.py`).

## Measured on the real file (E: drive, `scan.h5` 1.6 GB, separate process per run)

| Code | total | read_ms | pair_ms (threads added up) | wait_ms |
|------|------|------|------|------|
| before (committed `HEAD`), run 1 / 2 | 28.4 / 25.7 s | 10.8 / 10.5 s | 17.5 / 15.1 s | - |
| after, 1 thread | 14.3 s | 11.8 s | 13.4 s | 2.2 s |
| after, 2 threads | 13.0 s | 12.6 s | 14.6 s | 0.15 s |
| after, 4 threads, run 1 / 2 | 12.8 / 12.9 s | 12.3 / 12.5 s | 14.6 / 14.7 s | 0.17 s |
| after, 8 threads | 12.9 s | 12.6 s | 14.8 s | 0.17 s |

**Correctness**: the view is bit for bit the same before and after (SHA-256 of `mean`, `has_pixels`, `sample_pixels`, `mask_touched`,
`cell_hash`, the file's cell hashes, the row list, sources and notes, the content key, and one cube's `cube_detail`), at every thread count.
No stored number changes; the scan file is only read.

**Reading**: most of the gain is reading and pairing side by side. The exact trims cut the pairing ~15-20 % (13.4 s against 15-17.5 s on one
thread). From 2 threads on, the read (~12 s, slightly slower than alone because the pairing shares the cores with the chunk inflation of
`scan_chunks`) sets the time and the reading thread waits only ~0.2 s in all. So the cap is **2**: more threads only hold more blocks in
memory (~250 MB each). 2 threads keep up with a read down to ~7 s (14.7 s of pairing / 2).

## What is left

The read itself, ~12 s for 1.6 GB from the external drive. Storing the paired view (option A) would skip both read and pairing on a reopen;
it is a derived-data store and needs the maintainer's decision.
