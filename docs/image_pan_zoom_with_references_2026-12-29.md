# Image panel: pan and zoom on the LbL session with references shown (2026-12-29)

> **Status: open.** A and D built 2026-12-29 (maintainer's choice; unseen in the app); C and E not chosen; the app's single 0.7-1.5 s moves unexplained. All open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## What the log showed

Timed run of 2026-12-28 (`logs/lspri-20261228-223125-39032.jsonl`), LbL session (3,754 ROIs, all rectangles, 1,996 selected): with the reference ROIs shown
(switched on at 122 s, off at 155 s) drags on the image had stretches of mostly ~0.2 s and single moves of 0.67, 1.08 and 1.55 s; a wheel zoom 0.82 s before the first answer;
Play ~0.33 s stalls in `RoiOverlay._draw_references` and the label items. With references hidden (87-92 s) the same gestures took ~36 ms (wheel) and 0.34 s (slowest drag move).
The stall watchdog wrote **no** `gui.stall` for the slow image drags (they are only in the report's DRAGS section): its cause is not looked at here.

## Why a pan or zoom is slow

`overlay_cache.LayerCacheEffect` keeps one picture of the ROI overlay per view; while the view moves (pan, zoom, resize) it deliberately keeps none (a picture is good for
one view only) and every overlay item paints directly, every step. At rest a repaint is ~4 ms (the picture); a step of the view is the whole overlay.

Measured offscreen (scratch benches `bench_refs_pan.py`, `bench_refs_items.py`, `bench_refs_fixes.py`): the real ROIs from a copy of session `2026-12-23_163051`, the
maintainer's UI state, a synthetic 1144 x 865 image, view 1852 x 1079, one paint per step as in the app (ms per step):

| Item | Pan, scale 1 | Pan, scale 2 | Zoom, scale 1 | Zoom, scale 2 |
|---|---|---|---|---|
| ROI outlines + fills (`SampleCirclesItem`, 1.5 px) | 53 | 165 | 39 | 92 |
| handles of the 1,996 selected rectangles (`RectangleHandlesItem`, antialiased) | 63 | 70 | 33 | 38 |
| selection outline (`SELECTED_WIDTH` 3.5 px, 97,803 points) | 24 | 26 | 18 | 20 |
| reference curve (367,891 points: every ROI's two rim rows) | 18 | 18 | **88** | **88** |
| **whole step** | **160-170** | **~290** | **~190-200** | **~235** |

References hidden: pan 124 ms, zoom 78 ms (scale 1). The reference curve's zoom cost is pyqtgraph's `PlotDataItem.dynamicRangeLimit` (default 1e6): any change of the
vertical range rebuilds the curve's whole path (`arrayToQPath`, ~70 ms for 367,891 points), though the limit can never act on image coordinates.

The app's single 0.7-1.5 s moves are not reproduced (scale 2 gives ~0.3 s per step); larger window, the cache making a picture at each pause of the drag, or more paints
per move are candidates, unmeasured.

## Options (prototyped as patches in the bench; pictures compared at one fixed view, overlay painted directly)

| | Change | Pan (scale 1 / 2) | Zoom (scale 1 / 2) | Picture |
|---|---|---|---|---|
| today | | 160 / 291 | 191 / 235 | |
| **A** | overlay curves without `dynamicRangeLimit` | 160 / 290 | **106 / 162** | identical (0 pixels) |
| C | handles without antialiasing (with A) | 120 / 248 | 102 / 148 | 338k pixels differ (crisper squares, shifted up to a pixel) |
| **D** | ROI outlines 1 px while the view moves, 1.5 px at rest (as Play's thin-outline switch) (with A) | **142 / 183** | **77 / 121** | identical at rest |
| B | one path per colour instead of a call per shape | no gain | no gain | dropped: the cost is Qt filling pixels, not the calls |

Not prototyped, **E**: while the view moves, show the last picture moved / scaled (as map viewers do) and paint the exact overlay once the view has held for
`SETTLE_MS`; a step would cost a blit (~5-10 ms) whatever the ROI count. During the gesture a newly uncovered edge has no overlay and a zoomed picture is blurred until the
view rests. Larger change to `overlay_cache.py`.

## Built: A and D (2026-12-29)

- **A**: `roi_overlay.add_curve` makes its `PlotDataItem`s with `dynamicRangeLimit=None` (reference, link and selection curves).
- **D**: `OverlayLayers.on_view_motion` tells the overlay when the view starts moving and when it has held for `SETTLE_MS` (never inside `drawn_plainly`, so a
  figure export that resizes the view keeps the full width); `RoiOverlay._on_view_motion` draws the ROI outlines at `SAMPLE_WIDTH_FAST` (1 px) meanwhile.
  The chosen width (`set_sample_width`: normal, or Play's thin-outline option) stays in `appearance_key`, so a move is not a change of look (no redraw,
  the cache epoch holds). Always on, not tied to Play's switch (which is off by default); only the ROI outlines (`SampleCirclesItem`), as Play's option.
  Once the view holds, the width goes back and the next paint makes the cached picture at that width: one full paint after each gesture, the same paint
  that the missing picture would cost at the next repaint anyway.

Measured after (real code, `bench_refs_items.py`, ms per step):

| | Before | After |
|---|---|---|
| Pan, scale 1 / 2 | 162 / 291 | 153 / 183 |
| Wheel notch, scale 1 / 2 | 186 / 235 | 81 / 122 |

Pinned by `tests/integration/test_lspri_rewrite_overlay_layer_cache.py` `MotionTests`: thin while moving, the picture at rest pixel-identical to before the
move, Play's option kept, an export at full width, no path rebuilt by a zoom. Left: the handles of the selected rectangles (~70 ms a pan step) and the
3.5 px selection outline (~25 ms), C / E above.
