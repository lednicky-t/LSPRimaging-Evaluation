# ROI / Groups table: arrangement, ROI labels, Group column (design, 2026-12-20)

> **Status: open.** Design only, nothing built; four decisions open. All open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

**Status: design only. Nothing is built.** Written down so the design can be picked up again; the four decisions in section 5 are still open.

## 1. What the maintainer asked

- The table has a "Groups-only" switch. Is it the same as switching between an ROI view and a Group view? (No, see 2.)
- There is no way to work with the ROIs alone: sorting a column in the table keeps the ROIs inside their groups. Wanted: a view that takes the groups out of the
  **view and the calculations** (without ungrouping: the groups stay in the data), so all ROIs can be ordered by any column. Hidden things should not be recalculated or ordered.
- Maintainer's follow-up: only a group has a label today; a ROI could have one too ("even though it would not be used that often"). Inspect this properly and design it as architecture,
  not as one more switch.

## 2. How it works today (read in the code, not run)

- **"Groups-only view"** (list icon, `RoiTablePanel.set_group_only`, `panel.py`) only **collapses every group** and keeps them collapsed (the groups the user had open are remembered for the way back).
  It also greys the Simple / Geometry toggle. It is not a mode that shows ROIs without groups; there is no such mode.
- **Grouped or not is derived from the data**: `RoiTreeModel._rebuild` (`model.py`) sets `self._grouped = bool(self._groups) or self._linked`. With at least one group the table is grouped, and
  there is no way to say "do not group". The table is a flat list only when there are no groups at all. The **Linked view** is a third arrangement (each sample with its references).
- **Sorting** (`rows.build_sections`): rows are sorted inside each group. The groups keep the user's order, except that the Label column orders the groups by name and a step column orders them by their
  value in that step; the ROIs of a group are then by `#` (Label) or by their own value (step column). A flat list is sorted by `rows.sort_rows`, which already exists and works for any column.
- **Move up / down** (`rows.movement_scope`): grouped = only inside one group; flat = across all ROIs (a ROI's number is its position, so moving renumbers).
- **Calculation**: the step columns are calculated **only for the rows on screen, and only when the user asks** (`StepTableModule.recalculate`). A group row needs the fits of *all* its members, shown or
  not; the fits are shared with the ROI rows and cached, so a group row adds only the averaging and the statistics. A table with no group rows asks for no group numbers.
- **Show filter** (eye button, `roi_view_filter_2026-12-19.md`): a **view-only** filter by ROI type. A hidden ROI stays in `rows()`, in the group numbers and in every calculation. Only **Ignore ROI**
  (`roi_ignore_design_2026-12-19.md`) takes a ROI out of the numbers.
- **Labels**: a group has a name (its Label cell, editable, drawn on the image). A ROI **already has a `label`** in the model:
  - `AreaRoi.label` (`domain/roi_model.py`), saved in the session (every field of `AreaRoi` is written, `storage/session.py` `_encode_area_roi`): **no format change is needed**;
  - `RoiToolbox.set_roi_label` (`roi/toolbox.py`): undoable ("Rename ROI"), emits a cosmetic change;
  - the image labels draw it: `"12 spot A"`, `"R12 dark patch"` (`roi_label_overlay.label_text`);
  - the table panel already routes an edit of a ROI's Label cell to it (`RoiTablePanel._on_cell_edited`), and `rows` already has a sort key for it (`COLUMN_NAME`: unlabelled last);
  - but the table switches it off: `RoiTreeModel._cell_value` returns blank for a ROI's Label cell (comment: "labels belong to groups; a ROI has its id"), `COLUMN_NAME` is not in
    `rows.EDITABLE_COLUMNS`, and the column's tooltip says "Empty for ROIs" (since the commit that added the Label column, `84931e8`; the reason is not recorded beyond that comment).
  - Nothing in the app sets a ROI label today, so every existing ROI label is empty: turning it on migrates nothing.
- **Columns**: the fixed columns are numbered 0 to 11 (`rows.COLUMN_COUNT` = 12); the step columns are counted after them (`COLUMN_COUNT + n`, about 68 uses over `panels/roi_table/`). A fixed column is saved by its
  number in the hide / freeze / display settings (`column_keys.py`); a step column by its step reference. There is **no column that says which group a ROI is in**: the header says it.

## 3. The problem, in one sentence

Three things are tangled in the table: *how the rows are arranged* (derived from "are there groups"), *what a row is called* (Label means a group's name only), and *what is shown for a row*
(group membership is visible only through the header).

## 4. Proposed architecture

Keep the three apart.

1. **Arrangement is a setting, not a derived fact.** One value: **Grouped** (the default; still flat automatically when there are no groups), **ROIs only** (flat: every ROI in one list,
   sorted by any column, whatever groups exist), **Linked** (as today). "Groups only" stays what it is: the collapsed state of Grouped. It replaces the two flags the model derives (`_grouped`, `_linked`) with one
   value, set from the header's right-click menu next to the Linked view entry and remembered as UI state. In ROIs only, the groups stay in the data, in the sensorgram and everywhere else; they are just
   not listed, so **no group row is asked for and no group number is calculated** (the existing "rows on screen" rule gives this for free; no new mechanism, no new kind of exclusion).
2. **Label = the name of what is on the row.** A ROI row's Label cell shows and edits the ROI's own label (the existing field and command); a group header's shows the group's name. In the ROIs-only arrangement every row is a ROI.
   Sorting by Label sorts the groups by name and the ROIs of each group by their label (today the ROIs stay by `#`): one rule, "every level is sorted by the clicked column; a level that has no such column keeps its order".
3. **A Group column** (name, with the group's colour), derived from `RoiRow.group_id`, never stored. A normal hide-able column, appended after the last fixed column (number 12) so every saved fixed-column setting stays valid;
   shown by default only in the ROIs-only arrangement (in Grouped the header already says it). It makes "sort by group, then by position" possible there.

What stays as it is: the Show filter (view only), Ignore ROI (out of the numbers), the Sensorgram's "average by group" setting (a separate question: whether the *plots* should ignore groups is not part of this design).

## 5. Open decisions (the maintainer's answers go here)

1. Sort by Label: ROIs by label inside each group (proposed), or keep ROIs by `#`?
2. Group column: after the last fixed column, shown by default only in ROIs only (proposed)?
3. Where the arrangement choice lives: the header's right-click menu next to Linked view, with the toolbar button kept for Groups only (proposed), or all three in one toolbar control?
4. Move up / down in ROIs only: allowed across the whole list (as for a table with no groups today; proposed), or disabled there?

## 6. Build order (when the decisions are made)

1. **Arrangement** (model + header menu + remembered setting; group-only interplay; no group rows asked for in ROIs only).
2. **ROI label** in the table (show, edit, sort; tooltip text; the Simple view has it already as a column).
3. **Group column** (new fixed column 12: `rows`, `column_keys`, `freeze`, `hide_columns`, `view.refresh_column_visibility` (the only code that shows or hides columns), the delegate's column constants).

Each step ships with tests and a note in `docs/roi_table_*`; the third touches `COLUMN_COUNT`, so run the whole `test_lspri_*roi_table*` set and the step-column ones. Update `GLOSSARY.md` if "label" is redefined (one meaning per word).

## 7. Risks and things not known

- The reason a ROI's Label cell was left blank is not written down: ask before reversing it.
- `COLUMN_COUNT` is used about 68 times in `panels/roi_table/`: adding a fixed column at the end is safe for saved settings, but every place that assumes "step columns start at 12" has to be found by a test, not by eye.
- Sorting ROIs by label inside groups changes what a saved "sort by Label" shows after the change.
- Nothing here was run or seen in the app; the counts and behaviour above come from reading the code.
