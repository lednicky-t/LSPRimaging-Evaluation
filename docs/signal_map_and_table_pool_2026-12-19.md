# Signal map and the ROI table: one pool of columns (2026-12-19)

> **Status: open.** Step 1 built; option B (one catalogue of table quantities) is work list item 16. All open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Maintainer's request: the Analysis tab's Signal map "Show" menu had no S_bulk entry. It should follow the ROI table: a column added there is available in the map, same for
other functions, one pool. "Link it now first, then analyse; maybe a shared tool is needed."

## Step 1, built (the link)

- `analysis/signal_map.py`: `TABLE_SHOWS` / `TABLE_SHOW_OP`: the table columns the map can show (today `SHOW_BULK` = the S_bulk column).
- `StepTableModule.compare_ref(op)`: the `ref` of the table's column of a kind, or None while the table has none.
- `SignalMapModule`: a table-column Show reads the table's own cell (`roi_cell` / `group_cell`, so per ROI and by group, **no second fit**): value = the cell's mean (S_bulk: the
  slope, nm/RIU), spread = its SD, "current" = the cell's. Without the column, or without a refractive index in the S_bulk set, the map is grey and the status line says what to
  do. It listens to `columns_changed`.
- `SignalMapGroup.set_table_shows(keys)`: the Show drop-down (and the legend's right-click Show menu, built from it) has the entry only while the table has the column; it sits after
  the fixed entries so nothing moves; removing the column while it is shown drops back to "Shift S - B". `app_rewrite._wire_signal_map` follows `columns_changed`.
- Not remembered across launches while the column is absent at start (the table's columns come back with the session, after the controls are restored): choose it again.

## Step 2, the analysis: is a shared tool needed?

What exists now: three hand-kept lists of "the same quantities".

| Place | List | Kinds |
|---|---|---|
| ROI / Groups table | `StepTableModule.columns()` | step columns; comparison columns (S - B, S/N, S_bulk); display modes of a cell (value, excess, excess / u) |
| Signal map | `SHOWS` + `TABLE_SHOWS` + the Pair and Step controls | shift = the S - B column, S/N = the S/N column, one step = a step column, S_bulk = its column, cube signal = a line (no column) |
| Plots (ROI-table column plot, S_bulk plot, exports) | each its own reading | the same cells |

The map's Shift, S/N and One step's mean are *re-implementations* of table columns, chosen by pair / step instead of by column. So today a new kind of column costs: `OP_*` and
`compare_values` (analysis), `_compare_column` (table), an entry in `TABLE_SHOWS` + `TABLE_SHOW_OP` (map), and the table's own menus. Two hand-kept lists = the kind of miss this
request was about. Still not shared: the table's display modes (mu - mu*, (mu - mu*) / u) cannot be mapped.

**Option A, stay as built (now).** Cheap, behaviour unchanged. Each new column kind still needs one line in `TABLE_SHOWS`.

**Option B, a shared "quantity" catalogue (recommended when the next column kind is planned).** One small pure module (`analysis/`, next to `step_table.py`) that names a
quantity by a *stable key* (kind + pair or step, not the table's `uid`), with title, unit, decimals, whether it has a spread and the display mode. The table builds its
columns from it, the map's Show offers exactly the table's columns (plus Cube signal), every reader gets one `value_of(row, key)`. The map's Pair and Step controls, `SHOWS`
and `TABLE_SHOWS` go. Cost and risks: the map would show only columns the table has (to map a shift you add the S - B column first; or the map adds it, a decision), the
remembered "signal_map/show" and the saved column list need a migration (session format: `docs/format_versioning.md`), the table's menus and tests change. Medium size; touches
the table, the map and the plots, so it needs approval and a before/after check that every number is unchanged.

**Decision (maintainer, 2026-12-19): stay on A now; B is planned for later.** It is work-list item 16 (`unfinished_ideas_plan_2026-12-04.md`). Start when a third kind of
column, or the excess display modes in the map, is wanted.

**Finding the places when B starts:** search the code for `TODO(item 16, quantity catalogue)`. Marked: `TABLE_SHOWS` / `TABLE_SHOW_OP` (`analysis/signal_map.py`), the table-column
branch of `SignalMapModule._reader` and `_table_column_blocked`, `StepTableModule.compare_ref`, `StepTableModule._compare_column` / `_bulk_column`, `SignalMapGroup.set_table_shows`
and `app_rewrite._wire_signal_map` (`follow_table_columns`). B removes `SHOWS`' pair / step entries, `TABLE_SHOWS` and the Pair / Step controls.
