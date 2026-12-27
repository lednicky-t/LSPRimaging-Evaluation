# ROI table: scrolling draws only what comes into view; Ctrl+A no longer waits on the LbL step list (2026-12-27)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## What the timed run showed

Timed run `logs/lspri-20261227-150045-10164.jsonl` (LbL session, 3,374 ROIs, step columns shown):

- **Wheel scrolling** in the ROI / Groups table: response p50 ~230 ms, bursts of 1.7-2.1 s in which the table kept scrolling after the wheel stopped. Every
  notch drew the **whole viewport again** (`roi_table.slow_paint` 35-60 ms each, usually two per notch, one 668 ms).
- **Ctrl+A**: 2.0 s to respond. 1.6 s of it was `plan.state.measured_ref` under `LblFitModule.summary` (the LbL fit note refreshed after the selection changed).

## Why every notch redrew everything

1. `QTreeView.scrollContentsBy` draws the whole viewport again when the scroll in **pixels** is larger than the number of **rows** on screen (it compares the
   two; with `ScrollPerPixel` a notch is 3 rows, ~69 px, against ~27 rows). Smaller scrolls move the pixels.
2. Moving pixels needs an **opaque** viewport; the table's background comes from its style sheet, which leaves the viewport see-through (and switches auto-fill
   off again when it is applied), so even a move drew everything.
3. The row hover (`_set_hover`) drew the whole viewport whenever the row under the pointer changed, which a notch always does: the second full paint.

## What changed (`panels/roi_table/view.py`)

- The viewport is opaque (`WA_OpaquePaintEvent`) and `paintEvent` fills its background with the colour the style sheet puts in the palette (follows the theme).
- `scrollContentsBy`, vertical scrolls shorter than the viewport: QTreeView's own part with nothing to move (stops a pending scroll to a clicked row),
  `scrollDirtyRegion`, `viewport.scroll` (moves an open editor too), then two rows drawn again: the one across the inner edge of the strip that came into view
  and the one now cut by the opposite edge. A shape drawn across the viewport's edge is smoothed a little differently (one or two pixel lines of a dot or
  Type pictogram); without these two rows the moved pixels kept such fringes (found by comparing the screen with a full repaint after random scrolls).
  Qt's own small-scroll path has the same fringes; they are now gone for those scrolls too. Horizontal scrolls and scrolls of a viewport or more: unchanged.
- `_set_hover` draws only the row the hover left and the row it came to (`QPersistentModelIndex`, full-width row rectangles).

## LbL steps (`selection/experiment_plan_module.py`, `selection/lbl_fit_module.py`)

`ExperimentPlanModule.lbl_steps` made a ref for every plan step and searched them on every call; the LbL fits call it once per ROI (`roi_fit`: the fit
summary, the ROI table's S0 cells, the LbL plot). It is now kept per applied plan and series (the applied plan is replaced on every plan or edit change), and
`LblFitModule._refs` keeps the refs per that tuple.

## Numbers (offscreen, timing tool's table: 3,374 ROIs, 40 step columns, viewport 552 x 633)

| | before | after |
|---|---|---|
| one wheel notch, pointer over the table | 45-55 ms, whole viewport | ~18 ms (strip + 2 edge rows + 2 hover rows) |
| `lbl_steps` asked 3,374 times, 241 plan steps | 418 ms | 16 ms |

Same pixels: the timing tool's seven pixel hashes are unchanged; `tests/integration/test_lspri_roi_table_scroll_paint.py` compares the screen with a full
repaint after random scrolls (plain, and frozen columns scrolled sideways with the selection locked) and after hover changes, and fails without the edge
rows, with the whole-viewport hover, or with QTreeView's scroll. Not seen in the app yet.

Left: drawing a row still costs ~2 ms in Python (`RoiTableDelegate._paint_roi`, ~200 µs per cell); a full repaint (sort, resize, theme) is still ~45 ms.
