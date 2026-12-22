# ROIs tab audit (2026-12-16)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Third ribbon-tab audit, after `image_tools_tab_audit_2026-12-16.md` and `mask_tab_audit_2026-12-16.md`. This audit changed no code. The
probes are in the session scratchpad.

**Scope.** The ROIs ribbon tab and the commands behind it:

- Tab and Scope toggle: `panels/image/roi_tab.py`, `roi_scope_toggle.py`, `scope_binding.RoiScopeBinding`, `roi/scope.py`.
- Selection section (lock, Link / Unlink): `roi/link_actions.py`.
- Group section: `panels/image/group_actions.py`.
- Array section: Array (`array.py`, `roi/array_layout.py`, `roi/array_stamp.py`, `array_ghosts.py`), Find* (`array_find.py`, controller only)
  and Reorder (`array_reorder.py`).
- The right-click ROI menu (`roi_context_menu.py`) and its commands (`roi_creation.py`).
- The `RoiToolbox` commands they call: links and roles, add / paste / stamp, rims, the layout timeline, delete, renumber and groups.

**Not read line by line:** `roi/array_finder.py`, `array_lattice.py` and `array_detection.py` (the Find* method), `array_find_panel.py`,
`array_panel.py`, `group_label_*`, the hidden Display group's widgets (`roi_overlay_controls.py`, `label_placement_picker.py`), and the
toolbox's resize / rim-size / cell-edit commands (they belong to the ROI table audit).

**Checked and fine:**

- Link / Unlink: selection meaning, refusals, one undo step, no step when nothing changes.
- Role change drops the links of a ROI that becomes a reference.
- Rim on / off is kept on every state of the timeline.
- Rim → linked reference is one batch and is taken at the cube on screen.
- The Scope toggle shows what the cube has, and converting it is one undo step.
- `_write_geometry`'s layout rule.
- `rois_for_cubes` sharing.
- Reorder and Group by rows / columns use the same `grid_lines`.
- The Array preview and Apply both use `array_layout`, so they cannot disagree. The ghosts are vectorised.
- Find*: search and build run on threads, the newest result wins, Apply refuses while a build is pending, and the search key includes the
  mask hash.
- Copy / Paste keep links only between ROIs that were copied together.

## Bugs

**B1. Adding a ROI after an undo / redo sequence can silently overwrite an existing ROI (data loss).** New ids come from a stateful
counter, `RoiToolbox._roi_id_counter`. Paste and the array commands reset that counter in their `apply` / `revert` closures. Add ROI, Add
from selection and Rim → reference never reset it, either on undo or on redo.

Probe: 4 ROIs, then Paste (id 5), Add ROI (id 6), Undo, Undo, Redo, Redo, Add ROI. The new ROI gets **id 6 and replaces the ROI at
x=200**. Afterwards the table still shows 6 ROIs; the first ROI 6 is gone without a message, and the undo stack holds closures for an id that
now means another ROI.

Fix: drop the counter. Every new id is `max(self._rois) + 1`, taken when the command runs; redo re-inserts the same objects. Undo is
linear, so those ids are free again at redo time. `paste_rois` and `_next_array_slot` already work this way.

**B2. Undo of Add ROI / Add from selection / Rim → reference leaves a gap in the ROI numbers.** This has the same cause as B1. Probe: 4
ROIs, then Add (5), Undo, Add → **id 6**, giving ROIs 1 to 4 and 6. This breaks the "ids contiguous 1..N" promise in the module docstring.
It heals at the next delete or session load. The same fix as B1 covers it.

**B3. Undo of Delete puts the restored ROIs at the end of the list.** `delete_rois.revert` builds `restored` in the survivors' order and
then appends the deleted ROIs (`restored.update(removed_rois)`). Probe: delete 2 of 1 to 5, then Undo gives the order `[1, 3, 4, 5, 2]`.
`rois()` order feeds the ROI table rows (`build_roi_rows`), so ROI 2 shows up last. It also feeds the session file, the overlay and the scan's
`RoiSet` order. The numbers do not change, because each ROI is reduced on its own. Fix: `self._rois = dict(sorted(restored.items()))`, as
`_remap_ids` already does.

**B4. Deleting any ROI removes every empty group.** `delete_rois.apply` drops all groups without members, not only the ones that the
delete emptied. An empty group is made on purpose by Group with nothing selected (`GroupActions._on_create` → `create_group`, status
"(empty)"). It disappears at the next unrelated delete (probe: `False`). Undo brings it back. Fix: prune only the groups that the delete
emptied, which is the rule `_join_group` already follows.

## Performance

**P1. Find* with an area selection as guide does whole-image work on the GUI thread on every slider move.** `_recompute`, which runs 30 ms
after each slider or switch change, calls `_gather_guide` → `_area_blobs`. That function warps the selection plane, labels it, and then for
each blob allocates a full-frame plane and runs `guess_shape`. `guess_shape` calls `fit_circle` and `fit_rectangle`, and each of those labels
and `nonzero`s the whole frame again.

Measured at 2048² (`probe_blobs.py`): the warp took 4 ms and the labelling 22 ms. Fitting 1 blob took 55 ms, and fitting 20 blobs (the
allowed maximum) took **1,128 ms**. So the window freezes for 80 ms to 1.15 s on each slider step.

Fix (two parts):

- Compute the guide only when its inputs change: the ROI selection, the area selection, the frame affine and the ROI geometry. Slider
  moves reuse it.
- Fit each blob in its own box plus a margin (`region.mask` is already cropped), then add the offset back.

Expected result: well under 10 ms for 20 blobs, with identical shapes.

**P2. Opening the right-click ROI menu with a large selection takes ~0.25 s.** The cost is in the per-ROI predicates that decide which
entries are shown. Measured with 1,600 samples, each linked to its own reference (3,200 ROIs, 40 row groups), all selected:

| predicate | time |
|---|---|
| `can_add_rim` (scans all ROIs for every reference) | 169 ms |
| `can_link` | 34 ms |
| `can_unlink` | 34 ms |
| `any_selected_grouped` with only references selected (list scans) | 28 ms |

Fix: build the set "references in use" once, and look up group members in a set. Optional; it matters only with thousands of ROIs.

## Behaviour worth a decision

**D1. Array / Find* / Paste copy the seed as it is on the cube on screen, and the copy has no timeline.** If the seed ROI was moved on a
later cube (persistent), the copies' base position comes from that later position. On the cubes before the move, the seed sits at its old
place but the copies keep the offset. Paste documents this ("as they are at the cube on screen"); Array and Find* do not say it.

Options:

- (a) Keep it, and add one line to the status message when a seed has a timeline.
- (b) Copies take the seed's timeline, shifted by their offset.
- (c) Refuse while a seed has a timeline.

**D2. A copy of a sample linked to an unselected reference has no reference.** Links are kept only within the copied set. A rim-less
sample (for example after Rim → reference) that is copied alone therefore makes copies with "No reference: its results are missing" (amber
Type icon), without saying so. A one-line note in the status message ("N copies have no reference: select their reference ROIs too, or
add a rim") would catch it.

**D3. Group by rows / columns and Reorder include reference ROIs.** A linked rim reference sits on its sample's centre. It joins the same
row group (and gets a tint), and Reorder interleaves it with the samples: sample 1, reference 2, sample 3, and so on. Groups are analysis
units of samples (`sample_ids`). Should these two commands work on samples only, or keep each linked reference next to its sample?

**D4. Reorder that changes nothing says it renumbered.** `reorder_subset` pushes no step when the order is already the asked one, but
`reorder_roi_numbers` still reports "numbered ... (Ctrl+Z undoes it)". It should say "already in this order".

## Code refinement

- `roi_scope_toggle._TIP`: "(move, resize, Array refine)". Array refine was retired on 2026-11-25.
- `roi_tab.py` docstring layout line still shows `[position tuning]` / "Tuning" and `[Array, Find*, Reorder]` after Group. Tuning is no
  longer attached (`tuning_tab.py` says so); `add_tuning` is kept for its return.
- Right-click "Add rim" tooltip says "a sample without a rim gets the default one". `add_rim` actually restores the remembered offset and
  thickness, which the "Turn rim off" tooltip says correctly.
- `toolbox.py` module docstring: "The old app's spatial array-reordering feature ... is not ported here either". Reorder (`reorder_subset`
  + `array_reorder.py`) exists now. "Geometry-type switching ... isn't built" is also stale: rectangles and pixel maps exist. The orphan
  string literal after `_restore` ("Geometry types whose only remapped field ...") is a leftover with no owner.
- `RoiRemapReport.unsupported_shapes_skipped` is always `()`: every shape is remapped now. Keep the field (callers read it) or drop it
  together with its readers.
- `GroupActions._on_create` default name `f"Group {len(groups) + 1}"` can repeat an existing name after a group is deleted. This is cosmetic
  (ids are unique).
- Dead since the "Rectangle size..." menu entry was removed (2026-11-19): `RoiCreation.resize_rectangles`, `rectangles_among`, and the
  whole `panels/image/rectangle_size_dialog.py` (only `roi_creation` imports it, and nothing calls `resize_rectangles` on it). The
  toolbox's `resize_rectangles` stays: the table and the handles use it.

## Built (same day)

Maintainer's answers: D1 (a), D2 yes, D3 undecided (left as it is), D4 ok. B1 / B2 were to be tested against the other ROI tools.

| item | where | result |
|---|---|---|
| B1, B2 | `RoiToolbox._next_roi_id()` (highest id + 1, asked when a command runs) replaces `_roi_id_counter` in Add ROI, Add from selection, Paste, Array, Find*, Rim → reference, Delete | Paste, Add, Undo ×2, Redo ×2, Add gives id 7 and ROI 6 stays; Add, Undo, Add gives 5 (no gap) |
| B3 | `delete_rois.revert` sorts the restored ROIs by id | Undo of a delete gives `[1, 2, 3, 4, 5]` again |
| B4 | `delete_rois.apply` removes only the groups this delete emptied | a group created empty on purpose stays; one emptied by the delete goes, and Undo brings it back |
| P1 | `shape_guess.guess_region_shape` (fits a blob in its own box); `ArrayFindController` caches the area guide until the area selection, the ROIs or the frame's transform change | per blob 55 → 1.3 ms; 20 blobs 1,128 → 22 ms (2048², same shapes to 1e-9); a slider move does not fit again |
| P2 | `roi_links.used_reference_ids` once per menu / Add rim (`can_add_rim(..., used_references=)`); the grouped check is a set lookup | `can_add_rim` no longer does one pass over all ROIs per selected reference |
| D1 (a) | `roi/copy_notes.timeline_note` in Copy, Array and Find* | "ROI n changes between cubes: the copies take its place and size on cube c and keep it on every cube." |
| D2 | `copy_notes.no_reference_note` in Paste, Array and Find* | "N new ROIs have no reference, so their results are missing: ..." |
| D4 | `array_reorder.reorder_roi_numbers` | "already numbered ... nothing changed", and no undo step |
| clean-up | Scope tip, `roi_tab` layout docstring, Add rim tip, stale `toolbox.py` docstrings and orphan string; `rectangle_size_dialog.py`, `RoiCreation.resize_rectangles` / `rectangles_among` and their dialog test removed | |

Not done: `RoiRemapReport.unsupported_shapes_skipped` (kept: readers still use it); the Group dialog's default name (cosmetic).

**Tests.**

- `tests/unit/test_lspri_roi_ids_undo_redo.py` covers the reported cases. It also runs six fixed-seed random walks of 220 steps each over
  Add, rectangle, Add from selection, Paste, Array, Find*'s `place_found_array`, Rim → reference, Delete, Reorder (all, subset, move in
  order), groups, roles, links, rims and moves (base and on a cube), mixed with Undo and Redo. After every step it checks that:
  - the ids run 1..N in `rois()` order;
  - no ROI is stored twice;
  - links and groups point at ROIs that exist;
  - every Undo / Redo gives back exactly the recorded state;
  - Undo all gives the start back and Redo all gives the end back.

  Run against the old toolbox it fails in all of these; with the fix it passes.
- `tests/unit/test_lspri_roi_copy_notes.py` (D1, D2, D4).
- `test_lspri_shape_guess.GuessRegionShapeTest`.
- `test_lspri_array_find.test_a_slider_move_reuses_the_area_guide_and_a_new_selection_fits_again`.
