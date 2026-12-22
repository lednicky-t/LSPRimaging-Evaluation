# ROI / Groups table: plot the selected column(s) (2026-12-03; stage 1 built, not yet seen by eye)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Request: a toolbar button that graphs any selected column(s), type = histogram or point-line. Replaces the idea of a dedicated step-difference histogram.
Maintainer: the window follows the column selection and the ROI selection; no extra "value across steps" view (differences are table columns already).

## Built (stage 1)

| Part | Where (`panels/roi_table/`) |
|---|---|
| Numbers per row and column, series, histogram bins (no widgets, no new calculation) | `column_plot_data.py` |
| The floating window, one panel per quantity | `column_plot_window.py` (its docstring has the layout) |
| Following the table, click-to-select, Calculate, wiring | `column_plot_link.py` (`wire_column_plot`, called from `app_rewrite`) |
| The table toolbar's chart button; keeps a hidden table current before it is read | `column_plot_source.py` (a helper object: `RoiTablePanel` is at its 100-method budget) |

Decisions:

- **Rows**: Selected (default) / All (selected ones ringed yellow) / Groups. Order = the table's, so sorting the table sorts the plot.
- A value is `step_columns.sort_value(cell, mode)`: the number the column shows and sorts by.
- **Quantity = axis label** (`column_plot_data.step_quantity`, `geometry_quantity`): a step mean is "Shift" with Subtract on, "Peak position" with it off; each quantity has its own panel.
- Colour by group (ROIs in no group: their own colour) or by column; point shape tells columns apart. At most 12 columns drawn (`MAX_COLUMNS`), said in the status line.
- Missing values are left out and counted; out-of-date values are hollow (histogram: included, counted).
- Click a point / bar selects its ROIs (Ctrl toggles); the selection lock applies. Bars of several columns lie over each other: a click takes the ROIs of every bar under it.
- Histogram bins: auto = Freedman-Diaconis, 5-60; or typed. A row of each panel's Axes menu (X axis block, `AxisControls(x_rows=...)`), one value per quantity.
- Controls (2026-12-03, after the first look: "two rows"): one row of icon menus (**Plot** = type / rows / colour, Points & lines, Uncertainty, Legend); Axes, Guides and export are in that row too (maintainer, after seeing them beside the plots). They belong to one panel each: with several panels a pick button in front of them names it (pick there or click in a plot). The line above a plot is shown for the histogram only (its statistics).
- `ColumnSelectionController.shown_changed` (new): `changed` is not sent when the Sensorgram's plan bar changes the selection.
- **Session schema 1.20**: plot id `columns` in the `plot_axes` and `plot_line_order` blocks. Additive; no migration.
- Window options (type, rows, colour, bins per quantity, look, geometry) are remembered UI state, keys `roi_table/column_plot_*`.

Tests: umbrella `tests/integration/test_lspri_column_plot.py`.

Not checked: appearance (legend size with many groups, group names under the axis, histogram patterns), speed on a large dataset.

## Not built (only if wanted)

- X = another column (scatter).
- Colour by a third column, straight-line fit on the scatter, box plot per group.
