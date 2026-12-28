# Plot windows: lines 1 px by default, wide lines drawn in segments (2026-12-28)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## The stall

In the timed run of 2026-12-28 (`logs/lspri-20261228-223125-39032.jsonl`), 9 mouse-wheel notches in the LbL window took 2.7 s to settle (2.1 s busy, stretches of 0.5-0.7 s). The window
showed the Sensorgram's 136 lines over 41 cycles, as Per cycle, with points 4 px, SD bars and the legend sorted by value at a step. The line width had never been changed, so it was the
windows' default of 1.5 px.

## Measured

Offscreen, with the same window, the user's remembered look and synthetic numbers (136 lines x 41 cycles, plot 640 x 470 px). One notch = `ViewBox.scaleBy` + a full paint of the plot:

| How the 136 lines are drawn | One notch |
|---|---|
| 1.5 px, antialiased, one polyline per line (before) | 574 ms |
| 2.0 px, antialiased | 579 ms |
| 1.5 px, antialiased, as separate segments (pyqtgraph `segmentedLineMode="on"`) | 349 ms |
| 1.5 px, not antialiased | 144 ms |
| 1.0 px, antialiased (now the default) | 121 ms |

Without the lines the paint took 85 ms: the points, bars and legend were never the cost. The mechanism is the one the Sensorgram met in November (it defaults to 1 px since then,
`view_settings.DEFAULT_LINE_WIDTH`): Qt's raster engine draws a 1 px antialiased line cheaply, but strokes a wider one into a filled outline first, and that is slow for a polyline.

## What was done (maintainer's choice, both options)

- **A.** `plot_look.WINDOW_LOOK_DEFAULTS` gives the windows (LbL, S_bulk, the ROI table's column plot) lines of 1 px, as the Sensorgram. Points stay 9 px. A width the user has set in
  Points & lines is kept (it is remembered per window); only the starting value changed.
- **B.** `plot_window_draw.segment_mode(pen)`: a solid line wider than 1 px is drawn as separate segments, so a chosen 1.5 px costs ~350 ms instead of ~575 ms at 136 lines. Used by
  `WindowItems.curve` (LbL, S_bulk; set on every use, because a kept item may have drawn another pen before) and by the column plot. A dashed pen (the LbL fitted curves) stays one
  polyline so its pattern runs on along the curve.

Look of B: pyqtgraph does not segment antialiased lines by itself, because the ends of two neighbouring segments overlap and their soft edge pixels are blended twice: a slightly darker
pixel at each point where two segments meet. At 1.5-2 px under a point marker this should not be visible; **not checked by eye yet** (offered to the maintainer).

## The "tickValues" stall was the same paint

While the window opened, the log has `gui.stall dur_ms=575 samples=2 where=...BrokenAxisItem.tickValues:111 others=app_rewrite.main:1191 x1`. Read it as **one** sample in
`tickValues` and one in native Qt drawing (`app_rewrite.main` = the event loop, no app frame above it): `where` is the commonest place, and with a tie the first one sampled wins. Offscreen,
the axes' whole tick work (`tickValues`, `tickStrings`, `generateDrawSpecs`, 3 calls) is ~8 ms of one paint. The 575 ms is the window's first paint after the lines arrived, at
1.5 px: the 574 ms measured above. Lesson for reading `gui.stall`: with `samples` 2 or 3, check `others` before blaming `where`.

## The opening (1.6 s), as the log and the offscreen copy show it

1. Press -> window shown: 0.14 s. The Sensorgram then computes its series again with the step numbers the window needs (`StepOverlays.stats_wanted`): 2.15 s in its worker,
   the GUI free but the window empty.
2. On the GUI thread, `sensorgram.draw` 716 ms, of which `steps_refresh` 537 ms with `bulk_inputs_ms=470`: the LbL lines built and the window's first redraw. Offscreen the first
   redraw is 391 ms (making 408 plot items, ~0.28 s of it under the profiler) and a later one, items kept, 203 ms.
3. The first paint: 575 ms at 1.5 px, ~230 ms at 1 px now.

Not changed here: the 0.2 s per redraw at 136 lines (points with hover texts, `lbl_points` per line) and the recomputation when the window opens.
