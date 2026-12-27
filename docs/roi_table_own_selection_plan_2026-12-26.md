# ROI table: the table keeps its own row selection (fix 2a)

> **Status: open.** Plan approved 2026-12-26 with every proposal of D1-D5 as written. Step 0 done 2026-12-27 (baseline, plus a separate per-click fix: see the end of
> this doc). Steps 1-7 built 2026-12-27 (results at the end). Left: the maintainer tries the table by hand (gesture table), and the next real start-up of the LbL
> session shows the in-app `select_ms`.

## Pick up here

- Decided (2026-12-26): **D1-D5 as proposed** below (screen readers lose the selection; Ctrl+A = all listed ROIs; fill down in table order; type-ahead moves the current
  row only; drag-select over a collapsed group picks its header). Build steps 0-7 in order; the maintainer tries the table by hand after step 3.
- Step 0 needs a fresh benchmark: the scratch `bench_selection.py` (3,754 ROIs / 136 groups / 243 step columns, offscreen; select all, re-apply, paint with none / all
  selected) lived in the session scratchpad and may be gone; rebuild it as `tools/roi_table_selection_bench.py` so before and after use the same script. Pixel hashes:
  `tools/roi_table_timing.py`.
- Code lands in the eva submodule (`panels/roi_table/`, `shortcuts.py`, docs); tests in the umbrella `tests/`; then "bump LSPRi/eva submodule".
- Read first: this doc's table of call sites, `panels/roi_table/view.py` docstring (frozen columns, `drawRow`), `.claude/rules/lspri-roi-table.md`,
  `column_selection_controller.py` (the pattern `RowSelection` follows).

Context: `gui_stalls_lbl_session_2026-12-26.md`, finding 2. On the LbL session (3,754 ROIs, all selected and locked, 136 groups, 243 step columns) putting the
selection back into the ROI table took 12-18 s twice during start-up (`roi_table.rebuild` `select_ms`), inside `RoiTablePanel._apply_selection_to_view` ->
`QItemSelectionModel.select`. Offscreen the same call takes 71 ms (re-apply) to 618 ms (first select). The likely cause is Qt telling a screen reader about every selected
cell (~940,000 here); that is inferred, not proven (PyQt6 has no `QAccessible`).

Priority served: 5 (performance) on the way to 3 (maintainability): one owner of the selection instead of two copies kept in step.

## The idea in one paragraph

Today the selection exists twice: the app's own `SelectionModule` (the one shared truth: image, Spectra, Sensorgram, column plot all read it) and Qt's `QItemSelectionModel`
inside the table, which the panel copies to and from (`_apply_selection_to_view`, `_on_view_selection_changed`, the `_syncing` flag, the locked-selection bounce-back). Qt's copy
is what costs: every change to it is handed to Qt's per-cell machinery. In 2a **Qt's selection model holds no selection at all**, only the *current cell* (the keyboard
cursor, which the editor, copy and fill-down need). The table paints "selected" from a small set it keeps (the ROI ids from `SelectionModule`, plus which group headers are
picked), and handles the selection gestures (clicks, Shift / Ctrl, keys, drag) in its own code. A change of selection then costs one set update and one repaint of the
visible rows, whatever the number of ROIs.

What the user sees should not change (except D1-D5, each a choice made on purpose, not a side effect).

## What reads or writes the selection today (all to be moved)

| Where | What it does with Qt's selection | In 2a |
|---|---|---|
| `panel.py` `_view_selection` (601), `_view_selected_ids` (623) | reads the ranges | `RowSelection.rois` / `.headers` |
| `panel.py` `_select_group_headers` (634), `_reselect_groups` (577) | selects headers after a group move | `RowSelection.pick_headers(...)` |
| `panel.py` `_on_view_selection_changed` (657) | view -> `SelectionModule`, bounce-back when locked | the gesture asks `SelectionModule`; no bounce needed |
| `panel.py` `_on_selection_changed_elsewhere` (680), `_apply_selection_to_view` (691) | `SelectionModule` -> Qt ranges, reveal | set update + repaint; reveal / scroll kept |
| `panel.py` rebuild `select` stage (575-584) | re-applies the selection after a reset | set update only (the 12-18 s go) |
| `panel.py` `_fill_down` (1103) | `selectedRows()` sorted by screen position | selected ROIs in table order (D3) |
| `panel.py` context menu (1370-1373) | click selects, `setCurrentIndex(NoUpdate)` | unchanged in meaning; current index stays Qt's |
| `panel.py` `_update_toolbar_state`, group menu (902, 1167-1176, 1252, 1350, 1474) | read headers / group ids | `RowSelection.headers` |
| `view.py` `drawRow` -> `_draw_pinned_cells`, `_draw_label_focus`, `_draw_locked_selection_frame` (790-877) | `isSelected` per pinned cell | `is_row_selected(index)` (a set lookup) |
| `view.py` `_begin_cell_range` (984, 989) | `isSelected`, `selectedRows()` | `is_row_selected`, the module's ids |
| `view.py` `wheel_steps` (1206) | `isSelected` | `is_row_selected` |
| `view.py` drag and drop (`setDragEnabled`, 540-543) | Qt starts the drag from the selected indexes | the view starts the drag itself (see Gestures) |
| `delegate.py` 374-377 | `option.state & State_Selected`, `ALL_SELECTED_ROLE` | the same: the view sets `State_Selected` in the option it hands on |
| `model.py` `set_selected_ids` (727), `ALL_SELECTED_ROLE` (938) | knows the ROI ids for header painting | also answers "is this row selected" in O(1) |

Outside the table nothing changes: `SelectionModule.set_roi_selection` / `selected_roi_ids` / the lock / the Show filter stay as they are, and every other panel keeps reading
the module.

## Design

### 1. `RowSelection`: the table's selection as plain data (new, no Qt)

`panels/roi_table/row_selection.py`, a pure module (unit-testable without a window), in the spirit of `column_selection_controller.py`:

- **state**: `rois: frozenset[int]` (a mirror of `SelectionModule`, never edited on its own), `headers: frozenset[str]` (group ids whose header row is picked; panel-local,
  as today), `anchor: RowKey | None` (where a Shift range starts), where `RowKey` is `("roi", id)` or `("group", group_id)`.
- **gesture functions**, each `(state, order, target, ...) -> wanted ROI ids + headers + anchor`, where `order` is the rows on screen top to bottom (`RoiTreeView._shown_roi_ids`
  grown to include headers): `click`, `ctrl_click`, `shift_click`, `ctrl_shift_click`, `extend_to` (drag or Shift+arrow), `select_all`, `toggle` (Ctrl+Space).
- **one rule for headers**, as today: a picked header means all its members; a range that crosses a header picks the header and so its members (also in a collapsed group).
  When the ROI selection changes from outside the table, headers whose members are no longer all selected are dropped (today's `ClearAndSelect` of ROI rows does the same).

The functions only *propose*. The panel hands the ROI ids to `SelectionModule.set_roi_selection`, which may refuse (locked: it says so in the status bar, as today) or drop hidden
ROIs (Show filter); the table then shows what the module holds. No bounce-back, no `_syncing` flag.

### 2. Painting

- `RoiTreeModel` already keeps `_selected` (for `ALL_SELECTED_ROLE`). It gains the picked headers and an `is_selected(index)` that is two set lookups.
- `RoiTreeView.drawRow` (already overridden) adds `State_Selected` to the option when the row is selected, before Qt draws the row. Qt's `drawRow` adds the flag only from its
  own (now empty) selection model, so the row background, the delegate (`delegate.py:374`) and the pinned cells all see the same flag. To check at build time: that Qt's `drawRow`
  keeps a flag it is given (its source ORs it in; verified by the pixel hashes below, not assumed).
- A selection change repaints the viewport (`viewport().update()`), not `dataChanged` per header.
- The keyboard focus frame stays Qt's (it follows the current index, which stays in Qt).

**Check:** `tools/roi_table_timing.py` pixel hashes identical before and after for: nothing selected, some selected, all selected, locked, headers picked, frozen columns
scrolled sideways.

### 3. Gestures (the table's own code; the behaviour copies Qt's extended selection)

The view's selection mode becomes `NoSelection` so Qt never selects; `mousePressEvent`, `mouseMoveEvent`, `mouseReleaseEvent` and `keyPressEvent` (all already overridden)
call `RowSelection`. Qt still moves the current index and still opens / closes groups and editors.

| Gesture | Behaviour (same as today unless a D says otherwise) |
|---|---|
| Click a row | only that row; anchor there |
| Click a row that is already selected | nothing on press (so several rows can be dragged); on release without a drag, only that row (Qt's rule) |
| Ctrl+click | add or remove that row; anchor there |
| Shift+click | anchor to the row, replacing the selection |
| Ctrl+Shift+click | anchor to the row, added to the selection |
| Press and drag (from a row not selected) | extends from the press row to the row under the pointer, with auto-scroll at the edges (the existing `_autoscroll` timer) |
| Press and drag from a selected row | drag and drop of the selected ROIs into a group (the view starts `QDrag` itself with `model.mimeData` of the selected ROIs; the drop side stays Qt's) |
| Press on a number of a selected row and drag | picking cells, as today (`_begin_cell_range`) |
| Click a group header | the header (so all its members); Ctrl / Shift as for rows |
| Chevron click | open / close only, no selection change (as today) |
| Up / Down / PgUp / PgDn / Home / End | the current row moves (`moveCursor`, Qt's tree navigation) and becomes the only selected row |
| Shift + those | extends from the anchor to the new current row |
| Ctrl + those | moves the current row only (Qt's rule), unless the key is bound to `roi_table.move` (that binding wins, as today) |
| Ctrl+Space | adds or removes the current row |
| Ctrl+A in the table | all ROIs shown (D2) |
| Right / Left | open / close a group (Qt's, unchanged) |
| Typing letters (type-ahead) | moves the current row only (D4) |
| Right-click | as today: a row not selected becomes the selection unless locked; the menu acts on the selection |
| Esc | lets go of picked cells (unchanged); does not clear the selection (unchanged) |

Locked selection: every gesture above goes through `set_roi_selection`, which refuses with its status-bar message; the current row still moves, so the keyboard keeps working.

Every key or mouse gesture the table now handles itself gets a row in `shortcuts.py` (the rule: a new key or gesture is a row there first; F1 then lists them).

### 4. The panel

- `panel.py` loses `_view_selection`, `_view_selected_ids`, `_select_group_headers`, `_on_view_selection_changed`, the `_syncing` flag and the Qt part of
  `_apply_selection_to_view` (reveal and scroll stay, as `_reveal(roi_ids)`). The selection code moves into `panels/roi_table/row_selection_wiring.py` (the panel file is
  size-gated; this also makes it smaller).
- The rebuild's `select` stage becomes "hand the model the ids, repaint": the stage name and its log field stay so the before/after shows in the logs.
- `_fill_down`, `_update_toolbar_state`, the group menu and group move read `RowSelection`.

## Decisions for the maintainer

- **D1 Screen readers.** With Qt's selection empty, a screen reader (Narrator) no longer hears which rows are selected. Nobody uses one with this app as far as I know.
  Recommendation: accept, and note it in `TESTING.md`. (A later step could report the selection through `QAccessible` from C++ only; PyQt6 does not offer it.)
- **D2 Ctrl+A in the table.** Today, with the table focused, Qt's Ctrl+A selects every row of the table; `roi.select_all` (Ctrl+A) in the image view selects all ROIs. Proposal:
  Ctrl+A in the table = all ROIs the table lists (hidden types left out, as the Show filter says), and headers not picked. Same result as today in practice, but written down.
- **D3 Fill down order.** Today "top" means the row highest on screen (`visualRect`), so a selected ROI inside a collapsed group (no place on screen, top 0) can count as
  the top row. Proposal: table order (what the user sees when the group is open). This can change which value is copied in that one case.
- **D4 Type-ahead.** Qt's type-ahead (typing the start of a label) also *selects* the row it finds. Proposal: it moves the current row only, as Ctrl+arrow does; selecting
  stays a click or Space. Alternative: keep Qt's way (select the found row).
- **D5 Drag-select across a collapsed group.** Qt's drag selects only visible rows, so a drag over a collapsed group's header picks the header, which already means its members.
  Proposal: keep that (no change); stated here because it is now our rule, not Qt's.

## Order of work (each step leaves the suite green; one commit each in the eva submodule, tests in the umbrella)

0. **Baseline**: `bench_selection.py` numbers (select all 618 ms, re-apply 71 ms, paint 125 / 145-173 ms), `tools/roi_table_timing.py` pixel hashes for the states in §2, and
   the in-app `select_ms` from the user's next run of the LbL session (logs already record it).
1. **`RowSelection` + unit tests** (pure; every row of the gesture table, the header rule, locked and hidden cases).
2. **Painting from the table's own set** while Qt's selection is still kept in step (both agree; pixel hashes identical). This step can ship alone.
3. **Gestures move to the view**, selection mode `NoSelection`, drag and drop started by the view; Qt's selection model is empty from here on. Integration tests with real
   `QTest` clicks and keys (modifiers, drag, auto-scroll, locked, Show filter).
4. **Panel cleanup**: the panel code listed in §4 removed, callers updated, `row_selection_wiring.py`.
5. **Tests migrated**: ~64 places in 6 files drive Qt's selection model directly (`test_lspri_rewrite_roi_table_panel.py` 47 via `select_in_view`,
   `test_lspri_roi_selection_lock.py`, `test_lspri_roi_table_performance.py`, `test_lspri_roi_table_label_highlight.py`, `test_lspri_roi_table_hide_columns.py`,
   `test_lspri_step_tint.py`). They move to the view's public selection call or to real clicks. A tripwire test: after every gesture Qt's `selectionModel().selection()` is
   empty, so a later change cannot bring the second copy back unnoticed. A speed test: selecting 3,754 ROIs from `SelectionModule` stays under a fixed bound offscreen.
6. **Docs and rules**: `.claude/rules/lspri-roi-table.md` (the "never call `selectedRows()`" line becomes "Qt's selection model holds no selection; the table's is
   `RowSelection`"), the view's docstring, this doc to reference, `gui_stalls_lbl_session_2026-12-26.md` finding 2 closed with the measured result.
7. **After**: bench numbers again, pixel hashes again, and the in-app `select_ms` from a real start-up (the only measurement that shows the 12-18 s are gone).

Size: about 400-600 lines of new code (half of it tests), ~150 lines removed from the panel. Two to three working sessions.

## Risks

- **Qt behaviour we did not list** (some small gesture Qt did for free) disappears silently. Mitigation: the gesture table above is the specification; the integration tests
  click through it; the maintainer tries the table by hand after step 3 (I don't drive the GUI).
- **The hypothesis is wrong** (the 12-18 s are not Qt's selection bookkeeping). 2a removes Qt's selection calls whatever their inner cost, and the stall stacks point at that
  call, so the gain does not depend on the accessibility explanation; step 7 measures it.
- **Drag and drop** start rules are the subtlest part of Qt's mouse handling (press on a selected row must not drop the other rows). Covered by tests in step 3.
- **Two selections disagreeing** during step 2 only; step 3 removes Qt's.

## Step 0 result: the baseline (2026-12-27)

Tool: `tools/roi_table_selection_bench.py` (3,754 ROIs, 136 groups, 243 step columns, offscreen; run it unchanged after each step). Machine on mains power, other Python
processes open (the editor's), so the numbers are ±10 %.

Pixel hashes (845 x 1218), which the painting step must keep:

| State | Hash |
|---|---|
| nothing selected | `b97015db34d6` |
| some selected (two groups) | `a0b16e760b32` |
| all selected | `a83502866d43` |
| all selected, locked | `f49cc8e20b36` |
| some selected, locked | `d8c38df960a5` |
| two group headers picked | `ef45697d4ddf` |
| some selected, scrolled sideways (frozen columns) | `5d6e71d15a2d` |
| some selected, scrolled sideways and down | `c74d415d3469` |

Timings (median of 5, paints of 9):

| Operation | ms |
|---|---|
| select all (`SelectionModule` -> table), from none | 597 |
| select 1, from all | 509 |
| select 1, from 1 other | 488 |
| select none, from all | 500 |
| pick 2 group headers | 0.1 |
| rebuild with view reset, all selected + locked | 3,212 (its `select_ms` stage: 76) |
| paint, all selected + locked / nothing / some | 143 / 121 / 127 |

**New finding: offscreen, a selection change does not spend its time in Qt's selection.** Selecting 1 ROI when 1 other was selected costs as much as selecting all
3,754. cProfile of "select 1, from 1 other" (740 ms each under the profiler): `_apply_selection_to_view` (Qt's selection) 4 ms; `RoiTreeModel.set_selected_ids` 735 ms.
That method sends one `dataChanged(ALL_SELECTED_ROLE)` per group header (137), and Qt's `QTreeView.dataChanged` handler then asks the delegate's `sizeHint` for every
column of that row (254 per header, ~35,000 per selection change) to see whether the row height changed. `ALL_SELECTED_ROLE` changes only how a header looks, never its
size. So every selection change on this session (a click in the image, in the table, Ctrl+A) pays ~0.5 s here, whatever its size. In the app it is probably the same or more.

What this means for the plan: the in-app 12-18 s at start-up was measured in the rebuild's `select` stage, which is `_apply_selection_to_view` (Qt's selection, 76 ms
here), so 2a is still the fix for that stall. The half second per click is a separate cost. Step 2 removes it anyway ("a selection change repaints the viewport, not
`dataChanged` per header"), but it can also be fixed alone now: `RoiTreeView.dataChanged` handles `ALL_SELECTED_ROLE` as it already handles `VALUES_ONLY_ROLE`
(repaint the rows, skip Qt's size checks). The rest of the 3.2 s view-reset rebuild is `expandAll` and the spans, not selection. It is outside this plan.

**Fixed alone first (2026-12-27, maintainer's choice):** `RoiTreeView.dataChanged` treats `ALL_SELECTED_ROLE` like `VALUES_ONLY_ROLE`. All eight pixel hashes are the same.
Pinned by `test_lspri_roi_table_performance.py::test_a_selection_change_asks_the_delegate_for_no_row_height`, which fails without the fix. The bench, same machine:

| Operation | before ms | after ms |
|---|---|---|
| select all, from none | 597 | 104 |
| select 1, from all | 509 | 23 |
| select 1, from 1 other | 488 | 9 |
| select none, from all | 500 | 21 |
| rebuild with view reset (its `select_ms`) | 3,212 (76) | 2,772 (86) |
| paints | 143 / 121 / 127 | 137 / 117 / 124 |

These "after" numbers are the baseline the plan's step 7 compares with. The hashes come from `grab()`, which draws the whole table. That on screen only the rows named
are drawn again (`values_changed_rect`, full width, so frozen columns too) is unseen by eye.

## Step 1 result: `RowSelection` (2026-12-27)

`panels/roi_table/row_selection.py` (pure) and `tests/unit/test_lspri_roi_table_row_selection.py` (24 tests). Two points that differ from §1 as written:

- **A row is `(header key, ROI id)`, not `("roi", id)`.** In the Linked view a reference ROI is listed under every sample it is linked to, so the id alone does not say
  which row was clicked (the anchor, the end of a range). The header key is the one the collapsed set already uses (`RoiTablePanel._group_key_of`). A header row is
  `(key, None)`. Every listing of a selected ROI is drawn selected.
- **Ctrl+click on a member of a picked group takes that ROI out and un-picks the header.** In Qt the member row was not itself selected (only the header was), so
  Ctrl+click *added* the row, and the selection did not change at all. This case is not in the gesture table. The new rule is the one the gesture table's "Ctrl+click: add or
  remove that row" implies.

## Steps 2-7 result (2026-12-27)

Steps 2 to 5 are one change: step 2 alone (painting from the table's set while Qt still selected) cannot be checked, since Qt's own selection would paint the rows anyway.

- **View** (`view.py`): selection mode `NoSelection`; `RowSelection` held by the view; `drawRow` adds `State_Selected` before Qt draws the row (Qt starts each cell from
  the state it is handed: confirmed by the hashes below); the pinned cells, label focus, locked frame, cell picking and wheel steps ask `is_row_selected`. Mouse press /
  move / release, keys (navigation, Ctrl+A, Ctrl+Space, Space) and `startDrag` as in the gesture table. Model helpers: `header_key`, `row_key`, `header_members`,
  `index_of_row`; `roi_index_runs` (only for Qt's ranges) removed.
- **Panel**: `row_selection_wiring.py` keeps the view and `SelectionModule` in step (no `_syncing`, no bounce-back); `_view_selection`, `_view_selected_ids`,
  `_select_group_headers`, `_on_view_selection_changed`, `_apply_selection_to_view` removed. "Only group headers picked" (`headers_only`) replaces "no ROI row selected".
  Fill down takes table order (D3). `panel.py` 1,531 -> 1,422 lines.
- **Shortcuts**: rows for Ctrl+A, Ctrl+Space, Space, the arrow keys, the row clicks and the drag of selected rows.
- **Tests**: 6 files moved off Qt's selection model to `select_rows` / `row_selection()`; new `test_lspri_roi_table_row_gestures.py` (19 tests, real `QTest` clicks,
  drags and keys, every one ending with the tripwire "Qt's selection model holds nothing"). The planned speed test is the structural one instead (no `sizeHint` on a
  selection change, no Qt selection): a time bound offscreen would be flaky on CI.
- **Docs**: `.claude/rules/lspri-roi-table.md`, the view's docstring, `TESTING.md` (D1, screen readers), `gui_stalls_lbl_session_2026-12-26.md` finding 2.

**One visible change, not in the gesture table:** clicking a group header now also highlights its member rows. Qt's selection held only the header row, so the members
of a clicked header were not drawn selected, though `SelectionModule` held them (and a selection made on the image did draw them). Now the table draws what the module holds,
however it was selected.

**Step 7, the after numbers** (`tools/roi_table_selection_bench.py`, same machine, median):

| Operation | before (step 0) | after the per-click fix | after 2a |
|---|---|---|---|
| select all, from none | 597 | 104 | 19 |
| select 1, from all | 509 | 23 | 9 |
| select 1, from 1 other | 488 | 9 | 10 |
| select none, from all | 500 | 21 | 9 |
| pick 2 group headers | (Qt only) | (Qt only) | 10 |
| rebuild's `select_ms` (view reset, all selected + locked) | 76 | 86 | 9 |
| paints | 143 / 121 / 127 | 137 / 117 / 124 | 127 / 122 / 121 |

Pixel hashes: seven of eight identical to step 0. The eighth, "two group headers picked", is now `a83502866d43`, the same as "all selected": the two groups' members
are drawn selected too (above), and with two full groups on screen every row on screen is selected. The bench's header pick goes through `select_rows` now (the line its
docstring said would change).

The rest of a view-reset rebuild (2.8 s here) is `expandAll` and the spans: outside this plan.
