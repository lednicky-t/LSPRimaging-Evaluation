# Histogram: update when ready, faster counting, "Calm histogram" removed (2026-12-17)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## The bug

Maintainer's report: during Play at ~7 frames/s the Histogram followed the image. Faster than that, it froze and only
updated when Play stopped.

Cause: `HistogramPanel._schedule_redraw` **restarted** a 100 ms single-shot timer on every trigger (a debounce). With
frames arriving every < 100 ms (above 10 frames/s), the timer was reset before it could fire, so it never fired until
the frames stopped. 7 frames/s is a frame every 143 ms, so it still fired. Only the "Calm histogram" option (1 s
throttle) avoided this, and the code comment there already named the problem.

## The fix: update when ready

`panels/histogram/panel.py`:

- A trigger (new frame, ROI change, bin width, selection, ...) sets `_dirty`. If no count is in flight, a 0 ms
  single-shot timer starts the count in the same pass of the event loop (0 ms only merges triggers that arrive
  together, such as a frame and its ROI masks). A running timer is never restarted.
- While a count is in flight (`_in_flight`), triggers only set `_dirty`. When the result arrives (`_on_counts_ready`),
  the newest state is captured and counted first, then the result is drawn, so the worker counts while the GUI thread
  draws.
- So the plot follows as fast as it can count and draw, skips the frames it cannot keep up with, and never makes the
  Image panel wait. Inputs are captured only when a count starts, so skipped frames cost the GUI thread nothing.
- `_redraw_now` itself refuses to start a second job while one is in flight (it would otherwise block the GUI thread
  joining the worker).

"Calm histogram" was removed: the `chart-histogram` toggle in the Slideshow settings pop-out ("Faster" row),
`SlideshowSettings.calm_histogram`, `ImagePanel.calm_histogram_changed`, `HistogramPanel.set_calm`, the
`image/slideshow_calm_histogram` UI-state key and the `c_calm` playback-stats field. An old saved value of the key is
simply no longer read.

## Faster counting (`panels/histogram/compute.py`)

`np.histogram` with an array of edges sorts the pixels, and every curve (ignore mask, ROI curves, Everything-view
regions) sorted its own pixels again. The edges are evenly spaced whole numbers (`histogram_edges`, the bin width is a
whole number: `snap_bin_width`, integer spin box), so a pixel's bin is `floor((value - first edge) / width)`.

- `bin_codes(image, edges)`: one pass gives every pixel a code: its bin `0..n-1`, `n` = finite but outside the edges,
  `n+1` = NaN / infinite. Each curve is then `np.bincount` of the codes it covers (`_code_counts`).
- Done in blocks of 32 768 pixels so the temporaries stay in the CPU cache (whole-frame at once was about 2x slower).
  The code array is `intp`, because `np.bincount` copies any other integer type first.
- With an area selection, only its bounding box is coded.
- **Exact, not approximate**: same counts as `np.histogram`, bin for bin, for float32 or 8/16-bit integer frames and
  whole-number edges below 2**24 (reasoning in the `bin_codes` docstring). Anything else (float64 frames, fractional
  widths, uneven edges) returns `None` and falls back to the old sorting path, `_redraw_counts_by_sorting`.
  Pinned by `tests/unit/test_lspri_histogram_redraw_counts.py` `BinCodesTest`: bin widths 1 to 65535, values exactly
  on edges and one float32 step either side, the last edge, below / above the range, NaN, +/-inf, uint16 frames,
  edges not starting at 0, and small, irregular and empty selections.
- `RedrawCounts.image` was dropped (nothing read it).

Worker time per redraw, ms, best of 9 (synthetic float32 frames, two populations, 3 % NaN; `bench_final.py` in the
session scratchpad, not kept):

| Case | 1.2 MP bw 512 | 1.2 MP bw 1 | 4 MP bw 512 | 4 MP bw 1 |
|---|---|---|---|---|
| plain | 15.7 -> 7.2 | 40.3 -> 7.7 | 54.8 -> 25.9 | 132.4 -> 26.7 |
| + ignore mask | 17.8 -> 10.7 | 42.7 -> 9.8 | 62.6 -> 31.1 | 147.2 -> 33.7 |
| selection (centre quarter) | 6.7 -> 3.4 | 12.5 -> 3.4 | 21.3 -> 10.1 | 41.4 -> 10.7 |
| Everything + 2 regions | 32.9 -> 16.1 | 77.5 -> 17.3 | 115.9 -> 56.0 | 259.7 -> 58.3 |
| ignore + 2 ROI curves | 24.7 -> 13.8 | 53.7 -> 15.0 | 86.0 -> 49.0 | 186.6 -> 51.7 |

Tried and not kept:

- Threads over blocks (2, 4, 8): at most ~10 % gain, because `np.bincount` holds the GIL. Not worth a pool.
- `np.clip` + `np.nan_to_num` instead of the masked assignments: slower (9.2 vs 7.4 ms).
- Per-block `np.bincount` instead of one over the whole code array: fine at large bin widths, much slower at bin
  width 1 (65 537 counts allocated per block).

## Left open

- Each mask curve still gathers its codes with a whole-frame boolean map (~1.5-3 ms per curve at 1.2 MP). Counting
  them inside the block loop (cache-resident) could roughly halve that; not done yet.
- GUI-thread drawing is unchanged: ~2-6 ms per draw at the usual bin widths, ~21 ms at bin width 1 (thinned,
  `step_decimation.py`), from the 2026-12-16 audit. The plot now draws once per completed count, which is at most once
  per frame. If bin width 1 feels jerky during Play, limit the draw rate (measure first).
- Not measured on real data or in the running app.

## Same bug in Spectra and the ROI table (fixed the same day)

Spectra redraws on `cube_changed`, and the ROI table rebuilds on it when a ROI has a per-cube timeline, both through a
restarting 100 ms timer: during Play through cubes faster than 10 cubes/s they stood still until Play stopped. Now
the cube step passes `follow=True` (`panels/spectra/panel.py` `_schedule_redraw`, `panels/roi_table/panel.py`
`_schedule_refresh`) and never restarts a running timer, so they update at most every 100 ms while Play runs. Every
other trigger (edits: spin-box scrolling, arrow-key nudges) still restarts it, on purpose: one ROI table rebuild can
take ~0.5 s on a large dataset, so a burst of edits must end in one rebuild. Spectra computes on its own thread
(newest request wins), so it adds GUI time only for drawing. Not measured during Play on real data. The Image panel
already throttled while playing; Sensorgram only moves its cursor per cube.
