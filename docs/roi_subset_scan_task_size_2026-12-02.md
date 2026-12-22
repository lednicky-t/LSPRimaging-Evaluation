# Why a 1-ROI scan of 2,655 cubes took 2 min, not ~1 min: tasks too small (2026-12-02)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Follow-up to `roi_subset_scan_bottlenecks_2026-10-28.md`. Question from the maintainer: a Scan of all 160 ROIs takes ~11.5 min, a 1-ROI refresh 2:20; is the
chunked / subset reading working, and what is the bottleneck?

## Data

`05_LbL_..._1279x879_2655x27_c80IZ_u16.ome.zarr`, session `2026-11-20_174644`: 2,655 cubes x 26 wavelengths = 69,030 frames, 160 ROIs, 4 workers
(4 cores / 8 threads), Performance mode. Numbers from the app log (`analysis.scan_done`) and `tools/scan_subset_lab/bench_end_to_end.py` on a scratch copy of `scan.h5`.

## Findings

* **Chunked reads and the subset path work.** Full scan (Scan button, `only_stale=False`, all 424,800 cells): 689 s, 101 frames/s, reduce 29 ms and read 33 ms per
  frame busy. One ROI moved + Fast scan: `rois_scanned=1`, all 69,030 frames read as chunks, reduce 1.15 ms, read 3.3 ms per frame busy.
* **Selecting ROIs does not narrow a scan.** The Scan button runs every cell; Fast scan runs stale cells only. A "scan the selected ROIs" scope is not built.
* **The workers were idle about half the time in the 1-ROI run.** 4 workers x 129 s = 516 worker-seconds, of which the logged stages account for 236 s. In the full
  scan the same gap is ~10 %.
* **Cause: the work is handed out in tasks of 4 cubes** (`scan_cubes(cubes_per_task=4)`). With 160 ROIs a task is ~8 s of work; with 1 ROI it is ~0.4 s, so the parent
  process (collector + writer thread, one interpreter lock) has to turn a task around every ~0.1 s per worker, and the workers wait for it.

## Measurements (1 ROI moved by 1 px, Fast scan, 69,030 frames; trials of the same run agree within ~2 s)

| variant | wall (scan proper) | frames/s | writer busy |
|---|---|---|---|
| as built (4 cubes per task, writer on) | 118-120 s | 612-623 | ~100 s |
| scan-file writes turned into no-ops | 109-112 s | 652-670 | 0 |
| **16 cubes per task, writer on** | **65-73 s** | **1040-1180** | 36-40 s |

Larger tasks, same setup (3 trials each; `perf` sometimes ran 5 workers instead of 4, which is part of the spread):

| cubes per task | scan proper per trial | first cube back after | writer busy |
|---|---|---|---|
| 4 (as built) | 118, 119, 120 s | 0.5-1.1 s | ~100 s |
| 16 | 65, 73 s | 1.4-2.7 s | 36-40 s |
| 32 | 79 (first trial), 63, 63 s | 2.6-3.9 s | 22-24 s |
| 64 | 56, 62, 54 s | 4.8-6.2 s | 16-17 s |

Most of the gain is in 4 -> 16 (-50 s); 16 -> 64 adds ~10 s. At 64 the workers are ~94 % busy by the logged stages, so what is left is reading (read wait ~125 of
~200 worker-seconds). 64 cubes also means ~5 s to the first result (progress and Cancel are coarse) and a tail of up to one task (~5 s) where other workers are idle.

* The writer is **not** the main limit (no writes: only ~8 s saved). With bigger tasks it also works in bigger batches (100 s -> 38 s busy).
* A cold file cache is not the explanation: three trials in a row, same read-wait.
* Results identical: the bench's check against a full-layout whole-plane scan (2 cubes) says ALL IDENTICAL; the grouping of cubes into tasks cannot change a number.
* Left after the change (unmeasured guess): read wait is now ~137 of ~230 accounted worker-seconds, i.e. disk reads (shard index 31 s, chunk decode) become the limit.

## Current design: tasks sized by measured time (replaces the fixed 64 / `256 // ROIs` rule of "do 64", same day)

**Why replaced.** The ROI-count rule knew nothing about what a cube costs. On a dataset read as whole planes (TIFF, background removal, rotation) a cube
costs many times more, and 64 of them in one task would stall progress and Cancel for minutes (Cancel is checked when a task comes back). Reasoned from the
code, not measured on such a dataset.

**Sweep** (frames/s; real `ScanTask`, 4 workers fixed, a block of 768 cubes per run, fresh scratch `scan.h5`, one run per cell, so about +-15 % scatter):

| ROIs per cube | 2 | 4 | 8 | 16 | 32 | 64 cubes per task |
|---|---|---|---|---|---|---|
| 1 | | 580 | 909 | 1118 | 940 | 1254 |
| 2 | | 457 | 759 | 944 | 990 | 955 |
| 4 | | 461 | 534 | 629 | 729 | 610 |
| 8 | | 455 | 506 | 527 | 563 | 592 |
| 16 | | 405 | 423 | 509 | 475 | 579 |
| 32 | | 326 | 353 | 396 | 430 | |
| 64 | 182 | 209 | 217 | 214 | | |
| 160 (whole cubes) | 92 | 109 | 115 | | | |

**Relation.** A cube costs one worker about `0.08 + 0.005 * ROIs` seconds here (26 wavelengths, 4 workers on 4 cores; fitted by eye to the saturated rows), and
throughput levels off once a task lasts 3-5 s. So the size is not a function of the ROI count: `cubes = 4 s / measured seconds per cube`.

**Built.** `scan.next_task_cubes` + `scan_cubes(task_seconds=...)`; `ScanTask` passes `SCAN_TASK_SECONDS = 4.0`. First tasks: 4 cubes; then from the busy time
of the finished tasks (layout + read wait + prepare + reduce, averaged with the previous estimate); at most 64; near the end shrinking to half a fair share of
the remaining cubes but never below a quarter of the timed size (a first version without that floor gave 900 instead of 1220 frames/s at 1 ROI). The worker-count
tuner's unit stays 4 cubes.

| ROIs per cube | 4 cubes (original) | best fixed size in the sweep | time-based (built) |
|---|---|---|---|
| 1 | 580 | 1254 | 1220, 1226 |
| 4 | 461 | 729 | 603 |
| 16 | 405 | 579 | 542 |
| 32 | 326 | 430 | 411 |
| 160 | 109 | 115 | 122 |

Full 1-ROI Fast scan, 2,655 cubes, 4 workers: 68, 64, 64 s wall (original 4 cubes: 118-120 s with 4-5 workers). Bench check against a full-layout whole-plane
scan (8 cubes): all identical. With the automatic worker count and 3.7 GB free memory `lspr_core.perf` gave only 2 workers: 91-97 s. A full 160-ROI scan was not
run end to end (block figure: +12 %). Tests: `tests/unit/test_lspri_scan_task_size.py`, `test_lspri_rewrite_scan.py`.

## History: the fixed rule ("do 64")

`scan_task.cubes_per_task(jobs)`: 64 when the jobs compute one ROI per cube, `256 // average ROIs per cube` in between, clamped to 4..64 (a whole-cube run stays at 4, so a
full scan is unchanged by construction). Passed to `scan_cubes` in `ScanTask._compute`. Tests: `tests/unit/test_lspri_scan_task_size.py`.
Real code, same 1-ROI Fast scan, bench check ALL IDENTICAL (8 cubes): 77, 73, 73 s with 4, 3, 3 workers (1000-1076 frames/s; first result after 5 s, 12.8 s in the first
trial). Slower than the 54-62 s of the wrapper runs because `lspr_core.perf` gave only 3 workers in two of the trials (the 64-cube wrapper runs had 4-5); not investigated.
The 4-cube baseline was 118-120 s with 4-5 workers. The full 160-ROI scan was not re-run (same task size as before).

## Was open before it was built (kept for the reasoning)

`scan_task.py` calls `scan_cubes` without `cubes_per_task`, so the default 4 applies to every scan. Proposed rule, not built: 32 (64 is ~5 s faster still, within the spread, but coarser) when the jobs have a
small `roi_subset`, 4 otherwise. Trade-offs: progress and cancel are checked once per task (16 cubes of a 1-ROI refresh is ~1 s, fine); a larger last task
leaves workers idle at the end for a moment. The full 160-ROI scan should not change (task time is already seconds): not measured.

Reproduce: wrappers used were scratchpad scripts that patch `ScanStore.write_batch` / `scan_task.scan_cubes` in the parent process only, inside `if __name__ == "__main__"`
(Windows worker processes re-import the main script: without the guard each one re-runs the bench).
