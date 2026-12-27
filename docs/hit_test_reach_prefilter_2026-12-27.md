# Image click and hover: the exact region test only where a ROI can reach (2026-12-27)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## What the timed run showed

`logs/lspri-20261227-150045-10164.jsonl` (3,754 ROIs: 1,996 samples, 1,758 pixel-map references): GUI stalls of 375-861 ms on a click or a pointer move
over the image, at `rectangle_signed_distance` / `region_contains` / `display_point_to_source`, called from `RoiQueries.roi_at`,
`RoiQueries.selected_apertures` (its `body` tests) and `roi_gestures.hit_test`.

## Cause

`RoiQueries.roi_at` computed each ROI's reach circle and then ran the exact region test (the scan's own, ~0.25 ms in Python) for **every** rectangle and
pixel map anyway, overwriting the reach answer. `hit_test` did the same for every selected rectangle / map (body, handles, rim band); hovering calls it on
every pointer move. `region_at` (the ROI layer's wand) did it for every rim band.

## Change

- `roi_at`: the exact test only where `distance <= reach x stretch + 2` (the bound `rois_touching` already used).
- `region_at`: the rim band's exact test only within `border_reach_radius x stretch + 2`.
- `SelectedApertures.reach` (reference px; region and rim band, `_reach_with_rim`); `hit_test` asks `body` / `handles` / `borders` only of the ROIs with
  `distance <= reach + _grab_margin(...)`: the corners' `1.5 x tolerance` and the knob's offset, through the affine's smallest stretch, plus 1 px.

No answer changes. Pinned by `tests/integration/test_lspri_roi_hit_reach_prefilter.py` (every exact hit lies inside the bound; `hit_test` and `roi_at`
give the answers of the test run on every ROI, under the identity, a chromatic-like affine and a stretched, sheared one; checked to fail when the grab
margin is set to 0).

## Measured

Benchmark of 3,754 ROIs (1,996 turned rectangles with rims, 1,758 pixel-map references), 200 points, answers compared with the old code: identical.

| | Before | After |
|---|---|---|
| `roi_at` (a click) | 519 ms | 8 ms |
| `hit_test`, all selected (a pointer move) | 209 ms | 1.8 ms |
| `selected_apertures` (built on every pointer move) | 21 ms | 48 ms |

Hover with every ROI selected: ~230 -> ~50 ms per move. What is left is `selected_apertures` being built again on every move (per-ROI Python, now incl.
the reach). It is now kept (`RoiQueries._apertures`) until the selection, frame, affine, default rim, reference visibility or lock change, or any ROI
object is replaced (the ROIs are frozen, so an edit makes a new object; compared by identity, no revision counter needed): a hover move ~1.7 ms.
Pinned by `test_the_selected_apertures_are_kept_until_what_they_are_made_from_changes`.

## The mask cache (looked at, not changed)

The same run's wavelength Play (~3 fps against ~9 fps for cubes) had stalls at `resolve_external_mask`; these are one sample each, taken when a ~330 ms
frame step passed 300 ms, and `ImagePanel._redraw` draws the ROI overlay (`set_fill_outlines`, `_draw_links`) before it resolves the mask. A miss costs
~7.5 ms (docstring), so the six-entry cache is not what makes wavelength Play slow: the ROI overlay redraw is.
