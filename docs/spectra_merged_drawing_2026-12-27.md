# Spectra with many ROIs: one item per colour on screen, one object per ROI in an SVG (2026-12-27)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## Why

The maintainer's timed run of 2026-12-27 (`logs/lspri-20261227-150045-10164.jsonl`, read with `python -m lspr_imaging_app.applog report`)
had one freeze that stood out: the Spectra panel with 1,996 ROIs held the GUI thread for **15.2 s**, almost all in
`PlotItemPool.take` -> pyqtgraph `PlotItem.addItem` (three items per ROI: points and line, error bars, fitted curve), and every later
redraw cost 1.2-1.4 s in `setData`. The fits themselves (7.4 s) and the spectra (22 s) were computed off the GUI thread as they should be.

## What was built

Decided with the maintainer: above **50 ROIs** (`MERGE_ABOVE_ROIS`, `panels/spectra/plot.py`) the screen draws **one item per colour**
(and dimming) for the points and lines, one for the error bars and one for the fitted curves (`SpectraPlot._draw_merged`). The ROIs of
one colour are put end to end with a NaN between two and drawn with `connect="finite"`, so nothing joins them; that is also what
pyqtgraph does by itself at a missing value inside one spectrum. Every ROI keeps its colour, its points, its curve and its clickable metric
marker (the markers were already one item). Up to 50 ROIs nothing changed (the legend appears up to 6). What can differ: where two
lines of different colours cross, which one is on top now goes by colour, not by ROI.

**SVG export keeps one object per ROI** (maintainer's choice: "one object per ROI; each ROI does not have to be a separate layer"). The
export button opens `SpectraPlot.drawn_per_roi` around an SVG only (new `PlotExportButton(svg_scope=...)`; a PNG or a copy draws
what the screen draws, which looks the same). Inside it every ROI gets its own items again, in the shared layers "Spectra", "Error bars",
"Fits"; the view is not touched. The per-ROI items hang from one container item that is taken out of the scene in one step
afterwards: removing 6,000 items one by one through pyqtgraph took ~15 s (it re-checks its lists and the auto-range per item), and
leaving them in the plot hidden was no option either, since a hidden pyqtgraph item still recomputes on every zoom (6,000 hidden items:
~1.5 s per zoom step, ~60 ms even with `dynamicRangeLimit` off).

**The layered SVG writer was quadratic** (`panels/svg_layers.py`): for every part it made every other item transparent and back,
so parts x items opacity changes, each with a Python call in pyqtgraph. Now every item is made transparent once and each part gives
back only its own items' (and parents') opacity. The part's own setup (an axis drawn as its grid only) runs after that, so what it
changes wins. Same document as before (compared element by element, attribute order aside, at 160 and 500 ROIs).

## Measured (offscreen, 27 wavelengths, 400-point fits; scripts in the session scratchpad)

| ROIs, colours | first draw before / after | redraw before / after | paint before / after |
|---|---|---|---|
| 160, 9 | 630 / 76 ms | 438 / 36 ms | 560 / 102 ms |
| 500, 9 | 2,094 / 152 ms | 610 / 92 ms | 817 / 235 ms |
| 2,000, 9 | 11,709 / 526 ms | 2,491 / 202 ms (shared marker brushes) | 3,154 / 791 ms |
| 2,000, 60 | 11,774 / 937 ms | 2,477 / 393 ms | 3,092 / 914 ms |

Error bars on: about the same after (2,000 ROIs: 13.5 s -> 0.56 s first draw).

Moving the wavelength cursor (slider, Play) repaints every curve the cursor line crosses: 2,000 ROIs **903 -> 147 ms** per step, 500
ROIs 226 -> 42 ms, 160 ROIs 73 -> 18 ms.

SVG export: 160 ROIs 8.7 -> 1.3 s, 500 ROIs 72 -> 3.9 s; 2,000 ROIs now ~23 s in all (4.7 s drawing per ROI, 17.8 s writing,
35.6 MB), still on the GUI thread.

## Left open

- The cursor still repaints all curves on every wavelength step (147 ms at 2,000 ROIs). Keeping the curves as one cached picture
  while only the cursor moves would make a step cost about nothing; not built (memory per cached item and the shared `AxisCursor` to
  weigh first).
- An SVG of 2,000 ROIs takes ~23 s on the GUI thread without progress.
- The first redraw after the plot is first shown costs ~0.6 s at 2,000 ROIs (pyqtgraph's point-symbol bookkeeping), later ones ~0.2 s.
