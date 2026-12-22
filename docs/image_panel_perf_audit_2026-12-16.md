# Image panel: display, overlays and rendering - performance audit (2026-12-16)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Scope: the canvas only (ribbon tabs come later, one by one): `render.py`, `display_picture.py`, `panel.py` (`_redraw`, `_on_rendered`,
`_draw_roi_overlay`), `overlay_cache.py`, `roi_overlay.py`, `sample_circles_item.py`, `roi_label_overlay.py`, `group_label_overlay.py`,
`tint_overlays.py` / `overlay_tint.py`, `edit_preview_layer.py`, `lock_layer.py`, `decoration_overlays.py`, `selection_outlines.py`,
`canvas_build.py`, `interaction.on_scene_moved`, `roi_queries`, `panels/cursor_overlay.py`. Nothing was changed.

Numbers: the real `ImagePanel` built offscreen (raster painting = the CPU drawing that is the default since 2026-11-11), its own items
filled directly (1024 x 1200 float32 frame, ROIs on a grid, each its own colour, labels on), `viewport().repaint()` timed, median of 15.
Two view sizes: 1852 x 1079 (laptop-sized) and 3752 x 2079 (the 4K DELL at full resolution). Offscreen numbers leave out the hand-over to
the screen (`docs/play_diagnosis_2026-11-11.md`), so real repaints cost **more**, not less. Not real-data measurements: the app logs hold
no per-repaint records outside Play. Bench scripts were throwaway (scratchpad).

## What is already good (not re-investigated)

- Play: one repaint per frame, overlay cache with tiles, render-thread picture, no-data checker on the render thread, opaque viewport
  (`play_pixmap_cache_2026-11-11.md`, `play_diagnosis_2026-11-11.md`). Play sets `NoViewportUpdate`, so the findings below about
  repaint frequency do **not** apply during Play.
- Frame stepping: the overlay is skipped when nothing it draws changed (`_roi_draw_key`); tints remember what they painted (mask, highlight,
  edit preview, lock); decorations only touch their items on a change; ROI edits re-render pixels only when the background estimate uses
  the ROIs (`_rois_change_pixels`); same-pixels re-renders hand back the same array (`_reuse_if_unchanged`).
- Per-step bookkeeping is small: `rois_at` + `geometry_segment` + `view_centers` 0.17 ms (160 ROIs) / 0.9 ms (1000); prefetch plan and
  frame text are trivial.

## Baseline: what one full repaint of the view costs

| Full repaint, overlay painted directly (cache off) | 1852 x 1079 | 3752 x 2079 |
|---|---|---|
| image only | 2.6 ms | 8.6 ms |
| + no-data checker | 3.2 | 10.6 |
| + mask, highlight, lock-dim tints | 6.1 | 19.0 |
| + 160 ROIs, rings, labels | 14.5 | 31.8 |
| + 1000 ROIs, rings, labels | 56 | 88 |
| + 1000 ROIs + 40 group labels | 64 | 95 |
| **same, overlay cache hit** (picture blitted) | **7.6** | **22.8** |

Without tints: 160 ROIs 10.8 -> 3.4 ms (cache off -> hit), 21.7 -> 11.2 ms at 4K; 1000 ROIs 53.8 -> 3.7 ms, 80.8 -> 11.8 ms at 4K.
With a cache hit the overlay costs almost nothing and the repaint is the image plus tints. At 1000 ROIs, the parts of a direct
paint (1852 px view): sample circles ~25 ms, ring fill ~13 ms, group labels ~8 ms, labels ~3 ms, ring curve ~3 ms.

## Findings, most important first

1. **At rest the overlay cache is off exactly when it is needed.** Any forced overlay redraw (clicking a ROI, any ROI edit, Undo, a style or
   label change: `_draw_roi_overlay()` -> `layers.invalidate()`) switches the cache effects off. They come back only after **two frame
   steps** (`begin` with `_stable >= 1`). Until then every repaint paints all circles, rings and labels directly: 14.5 vs 7.6 ms (160 ROIs),
   32 vs 23 ms at 4K, and 56-95 ms vs 8-23 ms at 1000 ROIs. While you are looking at a frame and working, repaints come from the
   things in finding 2.
   Fix: after a forced redraw, re-arm the cache once the overlay has been quiet for ~250 ms (a timer restarted by every edit, so a drag
   still caches nothing). **Decision needed:** the cached picture is not pixel-identical for **group labels** (about 23 % less ink,
   ~1 px shift: accepted for Play on 2026-10-18). At rest you would then see the cached look too. Circles, rings and ROI labels are
   identical.
2. **The view repaints the whole canvas for every small change** (`canvas_build`: `FullViewportUpdate`, chosen 2026-10-03 because the
   crosshair lines left ghost copies). What triggers repaints at rest:
   - the selection's marching ants: ~6 repaints/s for as long as an area selection with a visible border exists (`selection_outlines`;
     its docstring assumes only the outline's box repaints, which is not true in this mode);
   - the cursor readout: up to 60 repaints/s while the mouse moves (`CursorOverlay`, `SignalProxy(rateLimit=60)`);
   - the brush ring, the combine badge, Rotate / Measure rubber lines: one repaint per mouse move.
   Cost per second at 4K with three tints and 160 ROIs: ants 6 x 19-32 ms = 11-19 % of the GUI thread while idle. The readout
   **saturates the GUI thread** (60 x 19-32 ms > 1 s/s), so the readout and the cursor lag on a 4K screen, more so with many ROIs.
   For comparison, a 3 px strip (what a partial update would repaint) costs 0.4-0.6 ms with a cache hit.
   Options, in order of risk:
   a. readout rate 60 -> 30 Hz (halves it; one number; the readout still feels live);
   b. finding 1 (every repaint becomes a cache hit: removes the ROI share, leaves image + tints);
   c. go back to partial updates (`MinimalViewportUpdate` or `SmartViewportUpdate`) and fix the ghosting at its cause (the crosshair
      `InfiniteLine`s' bounding box, probably the cosmetic pen width). This is the large win: strip repaints are ~0.5 ms. It needs
      finding 3 and an eye check for ghost lines (crosshair, ants, brush ring, rubber lines).
3. **Overlay items paint everything whatever part of the view is exposed.** A 3 px strip repaint with the cache off costs 5-6 ms (160 ROIs)
   and 31-44 ms (1000 ROIs). The circles item loops over every circle, the label items over every label, and group labels lay out
   every group. Culling the circles to the exposed rectangle (vectorised bounding-box test, `ItemUsesExtendedStyleOption`) halved the
   strip: 31.4 -> 16.2 ms at 1000 ROIs, 5.2 -> 2.7 at 160. The same culling also helps every full repaint **while zoomed in**, where
   most circles are off screen. Same for the label items (they already cull to the view, not to the exposed area) and the ring fill.
4. **Panning / zooming makes a cache picture at every step and throws it away.** The cache keys pictures by exact view range; while the
   view moves, every paint is a miss with `admit` still on, so both layers are rendered offscreen (view-sized: 31 MB each at 4K), then
   blitted, then dropped at the next step. Pan step at 1000 ROIs: 73 ms with the cache vs 67 ms without (1852 px), **124 vs 99 ms** at 4K.
   Fix: no admit while the view is moving; re-arm after it settles (the same quiet timer as finding 1).
5. **Group labels lay out their text at every paint** (`GroupLabelItem.paint` -> `_fit`: a shrink loop with a new `QFontMetricsF` per
   half-point step, word wrapping by measuring; two `mapFromView` calls and 5 `drawText`s per line per label). ~8 ms per direct paint at
   40 groups. Fix: remember the fit per (text, box width rounded to a pixel, min size) and the label bitmap the way `RoiLabelItem` does.
   Small win once finding 1 is in; matters most for pan / zoom (box width changes with zoom: the memo still helps within a zoom level).
6. **Highlight tint on the GUI thread per drag event** (`TintOverlays.update_highlight`: threshold, `rgba_layer`, `setImage`): 3.5 ms at
   1.2 MP, **12.5 ms at 4 MP**, per Histogram highlight drag step, plus the repaint. Fine at 1.2 MP. At 4 MP frames: coalesce to the
   repaint rate (one update per ~30 ms) or compute it on a worker (keep the old tint until the new one is ready).
7. **To verify by eye: the overlay leads the image by one render at rest.** `_redraw` draws the overlay for the new frame right after the
   request goes out (2026-10-14 order, for Play), and Qt paints it over the old image until the render arrives (tens of ms; 60-90 ms when
   the plane is read from disk). With chromatic correction on, the circles jump to the new wavelength's position one picture before the
   image does. Not a stored-data issue; Play is unaffected (one repaint, after the frame is shown). Fix if visible: at rest, draw the
   overlay when the result arrives (`_on_rendered`) and keep the submit-first order for Play only.
8. **A selection click re-draws the whole overlay** (`RoiOverlay.draw`: 2.4 ms at 160 ROIs, 15 ms at 1000), although only the white
   selection ring and the rectangle handles change. Fix: a selection-only path that rebuilds `selection_curve` / `mask_selection` /
   `rect_handles`. Low.
9. **Minor, measured:**
   - hover over a selection with every ROI selected: `selected_apertures()` 0.4 ms (160) / 2.1 ms (1000) per mouse move, not rate-limited;
     `roi_at` 0.2 / 1.1 ms (signal-map hover). Cache per frame + selection if many-ROI sessions become normal.
   - frames without NaN are converted to 8 bit by pyqtgraph on the GUI thread: 2.5 ms (1.2 MP) / 8.8 ms (4 MP) per frame. Only
     worth moving to the render thread for 4 MP Play (`display_picture.py` already explains why it is not done at 1.2 MP).
   - a Display-range edit re-runs the whole render (plane load, preprocessing incl. background flatten, picture) although only the
     levels change. Edits are typed, so it is one wait per edit; a levels-only path is possible (the render thread holds the last
     processed frame).
   - `LockLayer.refresh` runs `lock.all()` (a full-frame pass) on every redraw; `EditPreviewLayer.refresh` runs `np.any` before its
     "already painted" check. Sub-millisecond at 1.2 MP.
   - (open from the Histogram audit) the no-data overlay could skip an unchanged frame; needs `_no_data_shown` reset when the
     background-estimate view hides it.

## Built (2026-12-16, same day; uncommitted, not yet seen in the app)

- **Finding 1.** The maintainer chose "the faster way": the cached look of group labels (lighter text) is accepted at rest too.
  `OverlayLayers.settle_later(epoch, state)`: after a forced re-draw (`panel._draw_roi_overlay()` without `only_if_changed`), a
  single-shot timer (`SETTLE_MS` = 250 ms) announces the state and allows the picture to be kept. Any `invalidate` or frame step
  (`begin`) cancels it, and every forced re-draw restarts it, so a drag (one re-draw per mouse step) caches nothing. It is also
  skipped when the items no longer hold that state. Measured on the panel (offscreen, labels on, no tints), repaint right after a
  ROI click -> after it settled: 160 ROIs 10.8 -> 3.4 ms (20.5 -> 11.7 at 4K); 1000 ROIs 54.5 -> 3.6 ms (75.9 -> 11.4 at 4K).
- **Found while building it (latent bug, fixed):** the Array Reorder preview hid the real ROI labels with
  `RoiLabelItem.set_muted` without telling the cache. With the cache on at rest (already true after two frame steps, before this
  change), a cached picture could keep showing the hidden labels under the preview's numbers. Now `RoiOverlay.set_label_muted` ->
  `OverlayLayers.forget_pictures()` (drop the pictures, keep caching). The label place and size changes use the same call instead
  of switching the cache off.
- Tests: 8 in `test_lspri_rewrite_overlay_layer_cache.py` (`SettleTests`), 1 in `test_lspri_rewrite_image_panel.py`.

## Built second (2026-12-16, findings 2a, 3, 4, 5; uncommitted, unseen)

- **4, no picture while the view moves.** `OverlayLayers._on_view_changed` marks the view as moving; the effects paint directly (no
  offscreen render) until it has held for `SETTLE_MS`, and the next paint after that makes the picture. Pan step, cache on, 1000 ROIs:
  73 -> 66 ms (124 -> 98 ms at 4K), the same as with the cache off. The two timers are children of the data layer (a parentless timer
  fired after the panel was gone and touched deleted effects: seen in a test run). Tests that step frames right after loading or
  setting a range now say the view is still (`_view_settled`); one test panel is never shown, so its first `grab` resizes the view.
- **2a, readout 60 -> 30 updates/s** (`cursor_overlay.READOUT_RATE_HZ`; Image and Histogram share the class).
- **3, culling.** `SampleCirclesItem` paints only circles whose box meets `option.exposedRect` (`ItemUsesExtendedStyleOption`).
  `RoiLabelItem` keeps its centre / radius arrays from `set_labels` instead of building them per paint; it is **not** culled to the
  exposed area: a label anchored outside a repainted strip can reach into it. 3 px strip: 160 ROIs 6.2 -> 3.2 ms, 1000 ROIs 31.5 -> 15.1 ms,
  1000 ROIs + 40 groups 40.8 -> 15.4 ms. What is left in a strip at 1000 ROIs is the ring fill (`QGraphicsPathItem`, all rings in one path)
  and the labels.
- **5, group labels.** The fit (shrink loop, line breaks, widths) is remembered per exact (text, box width px, smallest size), so it
  is the result `_fit` gives; the anchor goes through `childTransform` (no `mapFromView` calls); a label whose own drawn box (plus 2 px
  halo) misses the exposed area is skipped. Group labels' share of a direct repaint (40 groups): ~8 -> ~4 ms.
- Tests: `test_lspri_overlay_exposed_culling.py` (new): culled painting gives the **same bytes** as painting everything under the same
  clip, on strips placed through painted circles / label text (checked non-empty); the fit memo gives the same picture.

## Built third (2026-12-16, finding 6; uncommitted, unseen)

- **Highlight tint built on a worker while its range is dragged, on frames of 2 MP or more** (`highlight_tint_worker.py`,
  `ASYNC_MIN_PIXELS`). `TintOverlays.on_highlight_range_changed` hands the threshold + RGBA layer to a plain thread (`AnalysisWorker`),
  one at a time, newest waiting job wins; the old tint stays until the new one is shown. Everything else (a new frame during Play,
  colour, opacity, show / hide) and every frame under 2 MP stays synchronous, so the tint never trails the picture there. A generation
  number drops a build that finishes after a synchronous change (hide, new frame, `clear`); builds handed over one after another in a
  drag keep it, so each is shown as it arrives (the tint moves during the drag, not only at its end). `tint_layer` is the one function
  both paths use: same bytes (test).
- GUI-thread time per drag step (offscreen, 60 steps at 60/s): 4.2 MP 11.6 -> 2.9 ms (what is left is the `setImage` upload);
  1.2 MP unchanged at ~3.4 ms (synchronous on purpose). All 60 steps showed their tint.
- Not changed: a Play frame of 4 MP still builds its tint on the GUI thread (~12 ms), so it matches the frame shown.
- Tests: `HighlightBuiltInBackgroundTests` in `test_lspri_tint_and_decoration_overlays.py` (same bytes with known / unknown min-max and NaN,
  old tint kept until ready, a drag ends on its last range, a change made meanwhile wins, small frames and other changes stay synchronous);
  the panel's min / max test now watches `OverlayTint.show_layer`.

## 2c not done: partial updates put seams into the image

Checked offscreen (the platform keeps the real window image: after many partial updates it is compared with a fresh full render). With
`MinimalViewportUpdate` / `SmartViewportUpdate`, 60 crosshair moves left a 1-px full-height column; `BoundingRectViewportUpdate` and every
partial mode left a sliver after the brush ring. The column is **not** a stale crosshair: it is the image's own pixels one screen pixel off
(the neighbouring data pixel's grey, 72 instead of 91). Qt rounds the edges between image pixels of a zoomed `drawImage` differently when only
part of it is repainted, so every partial-update boundary is a 1-px seam in the picture. That is almost certainly what the 2026-10-03
"ghost copies" were. With the cache now on at rest and the readout at 30/s, the full repaint stays; a partial-update scheme would need the
image drawn independently of the clip (not attempted).

## Not done, and why

- 7 (overlay one render ahead of the image at rest): to see by eye first; moving the overlay draw to `_on_rendered` changes many tests.
- 8 (selection-only overlay path): 2.4 ms per click at 160 ROIs; with finding 1 the settled overlay is cached anyway.
- 9 (minor items): sub-millisecond at 1.2 MP.

## Suggested order

1 + 4 together (one quiet timer re-arms the cache, nothing cached while the view moves): small change in `overlay_cache.py` +
`panel._draw_roi_overlay`, needs the group-label decision. Then 2a (one number). Then 3 (culling, exact, no look change). 2c is the
large one and has visual risk; do it last and check it by eye. 5-9 as time allows.

## Not worth doing

- Batching the circles into fewer draw calls: each ROI has its own colour, so it stays one call per circle; culling (3) is the lever.
- Antialiasing changes: pyqtgraph antialias is already off (default).
