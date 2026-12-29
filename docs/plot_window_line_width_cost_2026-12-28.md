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

The recomputation when the window opens is not changed here; it was the next day (below, "The step numbers on demand").

## The LbL redraw: 207 -> 131 ms (later the same day)

A redraw with its items kept (every look change, every new Sensorgram draw while the window is open), 136 lines x 41 cycles, 1 px, offscreen, unprofiled. Each part timed by
leaving it out:

| Part | Before |
|---|---|
| point items (`ScatterPlotItem.setData`) | ~82 ms |
| `lbl_points` (the shifts, plain Python per point) | ~50 ms |
| stacking (`setZValue` on ~400 items) and legend | ~32 ms |
| curves / error bars | ~27 / ~16 ms |

Two changes, no number changed:

- **The same pen and brush objects for the point items** (first `WindowItems._shared`, then `panels/plot_style_objects.py` for every plot, below). pyqtgraph keeps the picture of an item's marker in a store keyed on an id it stamps on the pen
  and brush *objects* (`SymbolAtlas._keys`). The window made new ones at every redraw, so every item drew its marker again and kept one more picture, copying its growing store;
  pyqtgraph empties it only past 1,000 pictures per item. Now each item keeps one picture however often it is drawn (pinned by a test).
- **A line's points are taken from the last redraw when its numbers are the same** (`LblPlotWindow._line_points`): the key is the step numbers themselves (n, mean, SD as bytes),
  the steps and the spread, not the object, because the Sensorgram hands new objects with the same numbers. The points are the ones `lbl_points` gives, to the last bit; only the
  current lines are kept.

Result: 207 -> 131 ms per redraw (points ~57 ms of it, of which ~36 ms is pyqtgraph's own `setData` floor for 136 items). Moving `lbl_points` to numpy was not done: `math.hypot`
and `np.hypot` can differ in the last bit, and with the cache it runs only when numbers change.

## The same for the Sensorgram and Spectra points (later the same day, maintainer's go-ahead)

The Sensorgram's dots, out-of-date marks, mask marks and baseline anchors, and the Spectra points and metric markers, were handed new pen / brush objects at every redraw
too (``None`` included: pyqtgraph makes a new "no pen" object of it). The helper moved to `panels/plot_style_objects.py` (`shared_pen` / `shared_brush`, the arguments of
`pg.mkPen` / `pg.mkBrush`, one object per look, at most 4,096 kept) and every point item of the three plots takes its pen and brush from it. Offscreen, 10 redraws each:

| Plot | Pictures per item after 10 redraws, before -> after | Redraw, before -> after |
|---|---|---|
| Sensorgram, 10 lines x 400 cubes, dots + out-of-date marks (20 point items) | 10 -> 1 | 33.8 -> 25.6 ms |
| Spectra, 40 ROIs (per ROI; 40 point items + the marker item) | 11 (points), 400 (markers) -> 1, 3 | 65.0 -> 50.5 ms |
| Spectra, 2,000 ROIs (merged; 3 point items + the marker item) | 11, 30 -> 1, 3 | 101.8 -> 106.0 ms (noise: few items) |

Pinned by `tests/integration/test_lspri_plot_style_objects.py`.

## The step numbers on demand (2026-12-29, maintainer's choice "On demand")

Opening the LbL or S_bulk window, or switching the step table on, made the Sensorgram compute all its lines again only to give them their mean +/- SD per step (2.15 s
in its worker on the LbL session, the window empty meanwhile, then a full Sensorgram draw). Those numbers come from the lines **as drawn** (`scan_trace.add_step_values`: one
`step_statistics` over all lines; the step membership changes nothing else in a line), and the drawn lines are already there.

Now `panels/sensorgram/step_numbers.py` `StepNumbers` works them out for the lines drawn, on a thread (`scan_trace.step_values_of`, the function `add_step_values` itself
uses), puts them on the lines when those are still the ones drawn (a newer result's lines get their own) and calls `StepOverlays.refresh`, which updates the table and tells the
windows. `StepOverlays` calls `ensure()` when a window opens, when the table is switched on and at every refresh (covers a computation that was already running when the window
opened). A failure is logged and not tried again for the same lines. A moved step boundary while the numbers are wanted still computes the lines again (the smoothing pieces
and the Range baseline's anchors are the steps).

Measured (`step_values_of`, 240 steps x 1,973 cubes, the LbL session's size; median of 5):

| Lines | Before: whole computation | Now: step numbers only |
|---|---|---|
| 136 (LbL session) | 2.15 s (log), then the Sensorgram's own draw | ~95 ms off the GUI thread, no Sensorgram draw |
| 1,996 (every ROI on its own) | not measured | ~0.9 s |

The numbers are the same to the bit as a full computation's: the bench compared the old inline code with the new one (136 and 1,996 lines, with a gap), and
`tests/integration/test_lspri_sensorgram_step_stats.py` compares the numbers added on demand with those of a following full computation (table switched on; LbL window opened).
The job has no progress or cancel: under ~1 s at the sizes seen; with many more lines it would need them (and the panel's task indicator).
