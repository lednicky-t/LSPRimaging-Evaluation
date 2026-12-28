# Sensorgram redraw with 136 lines: plan-bar levels, legend rows, LbL / S_bulk window items (2026-12-28)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## What the timed run showed

The maintainer's timed run (`logs/lspri-20261227-150045-10164.jsonl`, LbL session, 136 Sensorgram lines, 240 plan steps) had `sensorgram.draw`
records of 0.98-1.34 s on the GUI thread: `prepare` ~470 ms, `show_series` 200-237 ms, `steps_refresh` 260-656 ms (`build_bars` ~200 ms,
`bulk_inputs` up to 447 ms = the open LbL window redrawing).

`prepare` was the per-line out-of-date question, fixed later that day ([`roi_staleness_lookups_2026-12-27.md`](roi_staleness_lookups_2026-12-27.md));
the next timed run confirms it.

## Offscreen breakdown (synthetic lines: 136 x 2,921 cubes, 240 steps, 40 LbL cycles)

- **Plan bar** `build_bars`: `section_levels_per_step` 117 ms, one slice per line per step and then one percentile per step.
- **Sensorgram** `show_series` 236 ms, of which ~150 ms wrote the legend's 136 rows again (Legend: Show; one pyqtgraph `LabelItem` and
  layout pass each). Painting the 136 lines afterwards is ~180 ms and is not in the record.
- **LbL window** redraw 767 ms: `PlotItem.clear()` and `addItem` of ~400 items ~330 ms (pyqtgraph's bookkeeping per item), new
  `ScatterPlotItem`s ~135 ms, `lbl_points` ~140 ms.

## What changed

- **Levels only where read.** The levels (2nd / 50th / 98th percentile of the points in a step) are read only when the step text sits on the
  data (`ALIGN_DATA`) and for the S_bulk chips' grey (their median). `build_bar_steps(data_levels=False)` gives the other steps None; the
  Sensorgram passes `settings.text_align == ALIGN_DATA`, and a change of the alignment comes back through `refresh`. With the levels needed,
  lines that share one x are sliced as one block (`_lines_by_shared_x`): 117 -> ~60 ms; the rest is numpy's percentile, one call per step.
  Same numbers to the last bit (the same set of values per step; `SectionLevelsPerStepTest` compares with the one-step version).
- **Legend rows kept.** `SensorgramPlot._keep_legend_rows`: when the rows would say the same texts in the same order with the same text size
  and row gap, they stay and each row's marker is pointed at its line's new item (the marker paints from that item's pen). `show_series`
  236 -> 62 ms. A new size or gap writes the rows again: kept rows laid out once more come out 22 -> 20 px high (`_tighten_legend`'s margin
  reaches the layout only on a later size pass), so rewriting keeps the look the same whichever path is taken.
- **Window items kept.** `plot_window_draw.WindowItems` (a `PlotItemPool`, as the Sensorgram plot has had since 2026-11-02): the LbL and
  S_bulk windows take their curves, bars, points and bands from it, a redraw hides what it did not use. `stack_lines` now gives each item of
  a line its own small z step in the order the line drew it, so the stacking no longer depends on the order the scene got the items (a kept
  item may be older than its neighbours). LbL redraw 767 -> 463 ms (before painting). Hidden items are not drawn, not in the auto-range and
  not in an SVG export (pyqtgraph skips invisible items).

## Left

- `lbl_points` ~1 ms per line (arithmetic per step, already indexed): left as it is.
- Point items: setting pen / brush / size before the data was no faster (80 vs 82 ms for 136 items).
- Painting 136 antialiased lines (~180 ms) and a recompute's `prepare`: to be read in the next timed run.

Tests: `test_lspri_plan_bar_model.py` (levels only for S_bulk steps), `test_lspri_plan_bar.py` (no levels with the text in the bar; switching
to "Aligned to the data" makes the bar again with them), `test_lspri_sensorgram_view_tab.py` (rows kept, markers follow, a new
look rewrites), `test_lspri_lbl_series.py` (items reused, per-line stacking), `test_lspri_plot_window_look.py` (counts only drawn items).
