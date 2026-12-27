# ROI overlay redraw: the same drawing in a quarter of the time (2026-12-27)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## What the timed run showed

`logs/lspri-20261227-150045-10164.jsonl`: Play through the wavelengths ran at ~3 fps (through the cubes ~9 fps); the GUI thread spent ~250-330 ms per
frame in `ImagePanel._redraw`. The stall samples named `set_fill_outlines`, `RoiOverlay._draw_links` and `resolve_external_mask`; the last one is only
where the ~300 ms mark fell (it runs after the overlay; a mask-cache miss costs ~7.5 ms).

The overlay layer cache (`overlay_cache.py`) keeps one picture per wavelength, so from the second pass through the 27 wavelengths on a frame needs no
redraw; in the run the wavelength Play lasted ~14 s, one pass, so every frame was a first visit (the frame rate was rising at 129 s, when the second pass
began). The first pass, and every pass after a change of selection, style or ROIs (the cache is emptied), draws the overlay: that is what got faster.

## Measured on the session (3,754 rectangles: 1,996 samples, 1,758 references, no ROI with a rim; 24,863 links)

Offscreen, `RoiOverlay.draw` alone, one wavelength step (a new affine each time):

| | Before | After |
|---|---|---|
| Whole draw | 291 ms | 65-76 ms |
| Link lines | ~140 ms (Python lists of floats per link) | ~5 ms: pairs kept while the ROIs and links hold; coordinates in one array step |
| Ring fill path | ~81 ms (one `QPolygonF` built in Python per shape, 3,754 shapes with no extent) | ~5 ms: shapes with no extent (a ROI with no ring) left out; the rest from one `QPolygonF` filled from the array, each shape added as a `mid()` slice |
| Placeholder rows (`_degenerate_rows`) | every row filled, most overwritten | only the rows with nothing to draw |

## Same drawing

Every item's data (outline curves, link curve, selection curve, the sample item's arrays) was compared with the code before the change, over six
wavelength steps on the real session: identical. The ring fill path holds fewer elements (the shapes with no extent are gone) and was compared by
rendering it: identical pixels. Pinned by `tests/integration/test_lspri_roi_overlay_draw_parts.py` (links against the plain construction, following a
change of links and of the ROI list; the fill against one polygon per shape, by pixels).

## Left

- Samples ~35 ms and rim outlines ~25 ms per draw at this size (rectangle geometry, the curve items' `setData`).
- With real rims the fill gains less: 2,000 rings (offscreen, synthetic) 19.9 -> 13.8 ms; Qt adding the 192,000 path elements is most of it.
- A layer transform instead of a redraw (all outlines are `A (c + offset) + 0.5`) would make a wavelength step almost free, but a ROI with a manual
  per-wavelength nudge breaks the single transform; not attempted.
