> **Status: open.** Design for approval (2026-12-23). Nothing built. From the maintainability audit, item F1 (`maintainability_audit_2026-12-22.md`).

# RoiTablePanel split: design

## Why

`panels/roi_table/panel.py` holds `RoiTablePanel`: 1,386 lines and 100 methods. Its size budget (`tests/unit/test_lspri_panel_size_budget.py`) is nearly full. Tests reach inside it 345 times, in 13 files, through private names (`panel._paste_cells`, `panel._model`, ...). So every inside change breaks tests that check behaviour, not wiring. This serves priority 3 (maintainability) and 4 (testability).

The Image panel was split the same way: owner objects that the panel builds and holds (`panel.canvas`, `panel.ribbon`, `panel.navigation`). Tests use their public names.

## Proposed parts

Each part is a plain class in `panels/roi_table/`. The panel builds it and passes in what it needs (toolbox, selection, model, tree, a few callbacks). No part holds ROI or group logic; each part turns gestures into toolbox commands, as now.

| Part (file) | Takes these methods (now in panel.py) | ~lines |
|---|---|---|
| `CellEditing` (`cell_editing.py`) | `_edit_targets`, `_on_cell_edited`, `_set_numeric_cells`, `_set_rim_cells`, `_current_roi_cell`, `_live_rows`, `_copy_cell`, `_clipboard_block`, `_on_clipboard_changed`, `_refuse_paste`, `_paste_cells`, `_paste_one_value`, `_fill_down`, `_step_cell`, `_live_edit_text` | 215 |
| `TableCommands` (`table_commands.py`) | group / colour / move / delete / reorder: `_group_selected_or_new`, `_add_selected_to_group`, `_ungroup_selected`, `_color_selected`, `_clear_color_selected`, `_recolor_group(s)`, `_on_chip_double_clicked`, `_reset_diameters_selected`, `_shift_selected`, `_reorder`, `_move_selected`, `_move_to_edge`, `_delete_selected`, `_scope_for_drop`, `_on_roi_dropped`, `_put_in_group`, `_move_groups`, `_groups_sorted_by_label`, `_set_groups_expanded`, `_move_groups_to_edge`, `_apply_group_order`, `_delete_selected_groups_with_rois`, `_delete_groups`, `_group_selected_or_new_empty` | 260 |
| `TableMenus` (`table_menus.py`) | `_show_context_menu`, `_set_label_only_highlight`, `_key_text`, `_fill_cell_menu`, `_fill_roi_menu`, `_fill_group_menu` | 170 |
| `ColumnControls` (`column_controls.py`) | header, widths, view mode: `_on_header_clicked`, `_on_section_resized`, `_apply_widths`, `_show_header_menu`, `_on_column_display_changed`, `_on_column_hidden`, `_on_linked_toggled`, `_on_view_mode_chosen`, `_sync_view_toggle`, `_toggle_view_mode`, `_show_view_columns`, `_apply_view_mode`, `_set_columns`, `title_columns` | 110 |

The panel keeps construction, theme, refresh and rebuild, selection sync with the rest of the app, notices and counts, toolbar state, and `restore_ui_state`. It would be about 600 lines and 40 methods. The size budget is then lowered to match, as for the Image panel.

Public names: `panel.model` and `panel.tree` (read-only), plus `panel.cell_editing`, `panel.commands`, `panel.menus` and `panel.columns`. The methods that tests call become public on their part (for example `panel.cell_editing.paste_cells(...)`, `panel.menus.fill_roi_menu(...)`, `panel.columns.on_header_clicked(...)`). Toolbar buttons that tests press (`up_button`, `unit_toggle`, `view_actions`, `view_menu`) become public panel attributes.

## Tests

The 13 test files are updated in the same piece of work (no aliases or shims left behind). They are renamed and stay otherwise unchanged. These names are used most: `view_actions` 26, `model` 20, `paste_cells` 19, `tree` 15, `on_header_clicked` 13, `unit_toggle` 12, `fill_group_menu` 12, `up_button` 11, `fill_roi_menu` 11.

Some tests touch timing internals (`_redraw_timer` 10, `_gate` 9, `_poll` 8). Those stay private on the panel. Where a test only waits for a redraw, a public `flush()` (run the pending refresh now) would replace it. I will decide that file by file while doing the rename.

## Speed

The split moves methods and adds nothing per row or per cell. The checks: the table refresh timing with 1,700 ROIs before and after (headless), and the full LSPRi suite.

## RoiToolbox

No split is needed for F1. Tests use only three private names there: `_rim_states` (4 uses, `test_lspri_rim_pairs.py`), `_rim_borders` (2) and `_array_groups` (1, `test_lspri_rewrite_roi_gestures.py`, to plant an array recipe). The proposal is to make `rim_states(roi)` and `rim_borders(roi)` public (they are queries) and to plant the array through the real command in that test. That is a small change, done together with the table split.

## Decisions for the maintainer

1. Are the four parts and their names right?
2. Should timing internals be replaced by a public `flush()` where tests only wait for a redraw?
3. Should the RoiToolbox rename be done in the same piece of work?
