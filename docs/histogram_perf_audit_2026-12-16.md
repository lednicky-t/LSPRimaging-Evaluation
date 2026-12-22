# Histogram panel: performance and responsiveness audit (2026-12-16)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Scope: `panels/histogram/` (panel, plot, compute, roi_masks, settings), plus close dependencies: `roi/rasterize.union_roi_masks`,
`CorrectionsModule.affine_for`, `ImagePanel.image_rendered`, the highlight tint (`panels/image/tint_overlays.py`, `overlay_tint.py`).
Nothing was changed. Numbers come from synthetic frames (1024 x 1200 float32: two populations, 3 % NaN) and the real functions;
the app logs hold no `histogram.compute` / `histogram.draw` records, so these are **not real-data measurements**.

## What is already good

- The whole-frame counting (`compute.redraw_counts`) runs on an `AnalysisWorker` thread; newest job wins; stale results are dropped.
  GUI time for the hand-off: 0.1-0.5 ms (`histogram.redraw` in 20 logs).
- Hidden panel does nothing (`HiddenPanelGate`); "calm" playback throttles to 1/s.
- Binning is already at numpy's best: for the same counts, `np.histogram(bins=n, range=...)` (sort-free path) took 15-25 ms, a
  `bincount` version 37-40 ms, against 15-16 ms now (bin width 1 is the exception: 40 ms now vs 18-21 ms). All gave identical counts.

| Worker job (1.2 MP) | ms | at 2048 x 2048 |
|---|---|---|
| plain | 15.7 | 54 |
| + ignore mask | 17.2 | 62 |
| narrowed to a selection | 7.3 | 15 |
| "Everything" + 2 region curves | 26.2 | 71 |

## Findings, most important first

1. **ROI curves are counted on the GUI thread.** `_apply_roi_curves` / `_apply_selected_curves` -> `compute.population_counts(image[mask])`,
   up to 4 curves (sample, reference, selected sample, selected reference) per redraw, i.e. per frame step and per ROI edit.
   Cost per curve at 1.2 MP: 0.4 ms (mask covers 0.4 % of the frame), 2.0 ms (4 %), 5.1 ms (12 %), 11.8 ms (22 %); about 3-4x at 4 MP
   (33 ms at 25 %). Fix: count them in the same worker job (pass the masks in when they are cached).
2. **Mask cache holds one entry, and its key contains the ROI affine** (`RoiMaskProvider.request`). With chromatic correction on, every
   wavelength has its own affine (`ChromaticModule.affine_for`), so every wavelength step rebuilds the union: ~5 ms inline at <= 40 ROIs,
   56 ms (500 ROIs) / 104 ms (1000 ROIs) in the background. During Play each new request cancels the running one, so above 40 ROIs the
   ROI curves may never update while playing. Fix: a small cache bounded by bytes (2.4 MB per entry at 1.2 MP, 8.4 MB at 4 MP), or keep the
   masks as flat pixel-index arrays (smaller, and faster to count).
3. **Stale ROI curves (display correctness).** While the masks of a new frame are being built, `_apply_counts` leaves the previous frame's
   sample / reference curves drawn over the new All-pixels curve. Fix: clear (or deliver all curves together, which 1 gives for free).
4. **A Y-mode change recomputes everything** (`_apply_y_mode` -> `_redraw`) although only the scaling changes. Rescaling the last
   `RedrawCounts` would make it instant.
5. **Reset range / first seed** use `image[np.isfinite(image)]` then min / max: 5.5 ms vs 0.2 ms for `np.nanmin` / `np.nanmax`
   (an all-NaN frame needs its own guard). Once per click, so minor.
6. **To verify: cosmetic re-renders.** A Display-range edit re-renders the frame (`ImagePanel._on_display_range_edited` -> `_schedule_redraw`),
   which re-emits `image_rendered` with the same pixels in a new array: the histogram recomputes fully (and does finding 1 again).
   Skipping needs the Image panel to say whether the pixels changed.
7. **Not measured: bin width 1.** 65 536 bins x up to 8 step curves; every cursor move over the image moves the value tick, which repaints
   the plot. Measuring needs a headless Qt run.
8. **Minor:** `set_excluded_text` calls `setTitle` on every redraw even when the text is the same (a relayout of the plot item).

## Built (2026-12-16, same day; uncommitted, not yet seen in the app)

- 1 + 3: `compute.redraw_counts(roi_masks=...)` counts the four ROI curves on the worker with the frame; `_apply_counts`
  only draws. Masks are looked up when the job is made (`HistogramPanel._roi_masks_for`); a union still being built gives
  an empty curve, and its `ready` schedules a redraw. Counts are bit-identical to the old GUI-thread path (unit test).
- 2: `RoiMaskProvider` keeps unions most-recently-used first up to `CACHE_BYTES` (64 MB per provider, two providers).
  A newer request no longer cancels the running build (only `invalidate()` does); it queues, latest wins.
- 4: `_apply_y_mode` redraws the last `RedrawCounts` in the new units (`_last_drawn`), no worker round trip.
- 5: `compute.finite_min_max` (NaN-skipping min / max; falls back to the copy when a value is infinite).
- Tests: 9 new across `test_lspri_histogram_redraw_counts.py`, `test_lspri_rewrite_histogram_roi_masks.py`,
  `test_lspri_rewrite_histogram_panel.py`. Committed eva 305fa7b, umbrella 411e13e.

## Built second (2026-12-16, items 6-8)

- 6, render thread: `ImageRenderer._reuse_if_unchanged` hands back the previous processed array object when the same
  (cube, wavelength) is rendered again bit for bit (`render.same_pixels`: raw bits compared as unsigned ints, 0.8 ms at
  1.2 MP, 2.7 ms at 4 MP, render thread only, never during Play). `render.frame` logs `unchanged=`.
- 6, Histogram: a redraw whose inputs are all the same objects as the last submitted job (`panel._same_inputs`) is
  skipped. Same pixels with a new ignore mask / ROI union still recounts (every input is compared, by `is`).
- 6, Image panel: the highlight tint remembers (image object, range, colour, alpha) it last painted
  (`TintOverlays._highlight_painted`, same pattern as `_mask_painted`) and only re-shows it. The no-data overlay was
  left alone: the background-estimate view hides it without resetting `_no_data_shown`, so a skip there needs more care.
- 7, measured offscreen (6 curves, 645 px plot, one repaint): bin width 512 1.7 ms, 64 6.1 ms, 8 41 ms, **1 421 ms**.
  Every cursor move over the image repaints the plot (value tick). Fix: `step_decimation.decimate_steps` draws a curve
  with >= 4 bins per pixel from one-pixel blocks (each block's lowest and highest bin, real bin edges, curve bounds
  unchanged); the exact bins stay in `HistogramPlot._exact` for export and the cursor readout. After: bin width 8
  ~11 ms, bin width 1 ~21 ms. pyqtgraph's own downsampling is not step-aware (edges vs values), so not used.
- 8: `set_excluded_text` skips `setTitle` when (text, colour) is unchanged.

## Not worth doing

- Another binning method (measured above: no gain at normal bin widths).
- Splitting the frame across threads: only shortens a worker job (16 -> ~5 ms) that the GUI does not wait for; would need the
  `lspr_core.perf` rules and a test registration.
- The highlight-drag tint (`update_highlight`) was already optimised (min/max shortcut, dense / sparse paint); left as is.

Benchmark scripts were throwaway (scratchpad), not kept.
