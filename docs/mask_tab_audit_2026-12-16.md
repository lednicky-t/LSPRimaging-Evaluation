# Mask tab audit (2026-12-16)

Second ribbon-tab audit, after `image_tools_tab_audit_2026-12-16.md`. Scope: the ignore mask and what edits it: `image_tools/mask/module.py`,
`model.py`, `io.py`, `transient_scan.py`, `image_tools/mask_auto_task.py`, `panels/mask_selection_editor.py`, `panels/mask_edit_common.py`,
`panels/image/mask_file_actions.py`, `mask_menu_actions.py`, `mask_rows.py` (menus), `scope_binding.py`, `panels/feature_map_task.py`
(lifecycle only), `preprocess.area_selection_to_raw`. Not read line by line: `feature_map.py` (the method), `transient_detection.py`,
`mask_tab.py`, `mask_overlay_controls.py`, `mask_scan_panels.py` (beyond the Auto mask hookup), `mask_edit_panels.py`. Nothing was changed;
probes in the session scratchpad.

Checked and fine: `MaskModule` timeline, version-token undo guard, compressed storage; every mask consumer (scan source, Histogram, image
overlay, Mask tab, Scope buttons, Auto mask) warps through `CorrectionsModule` (chromatic + position), passed in under the parameter name
`chromatic`; Auto mask plans on the GUI thread, works on a thread, refuses to commit if the mask moved; the particle Scan's pools, read-ahead,
Cancel and perf share; Feature map result dropped on any geometry or correction change (`panel.py:791-792`).

## Bugs

**B1. Save PNG writes the mask in the geometry of the frame it was drawn at, not the frame on screen.** `mask_file_actions._on_save` writes
`resolve_mask_source(frame)[1]` (as authored) but names the file after the frame on screen; `_on_load` stores the pixels as drawn at the frame
on screen. Save then Load at a frame that inherits an earlier persistent mask shifts the mask by the chromatic + position map between the two
frames (estimate: chromatic scale up to 1.0125 on Bulk, ~650 px from the centre, so up to ~8 px at the image edge). Fix: save
`resolve_mask_edit_base(...)` (the mask as it applies at this frame, the same path every edit uses); pass the `CorrectionsModule` in.

**B2. Add selection / Replace / Remove blob / Feature map leave 1-pixel holes under a rotation** (`area_selection_to_raw` and
`histogram_highlight_mask_to_raw` push each displayed pixel to its nearest raw pixel; some raw pixels are never hit). Known and documented in
the docstring, but measured now at the angles actually used (900 x 1300, whole-image selection):

| angle | holes | where |
|---|---|---|
| 0.005°, 0.019° | 0 | canvas does not grow |
| 0.045° (LbL tilt) | 165 px (0.02 %) | 68 rows / 99 cols: seams where the canvas grows by 1 px |
| 1.0° | 294 (0.03 %) | |
| 1.91° | 1,025 (0.10 %) | |
| 5.0° | 7,701 (0.70 %) | |

Rare overall, but bunched on seams: one 12 px particle at 0.05° got 22 holes (~5 % of its pixels). A hole is an *unmasked* pixel inside a
masked particle, so its light reaches the ROI sums. Remove blob leaves the same pixels behind as specks. Proposed fix: **pull** instead of
push (each raw pixel mapped to the displayed image and tested against the region): no holes by construction, edge accuracy unchanged
(~0.5 px). Changes how masks are authored (not the file format): maintainer decision. Feature map's raw pixels use the same function.

**B3 (latent).** The particle Scan orders frames by ascending wavelength in each cube (`transient_scan.py:114`), the masks by recording order
(`frame_order.py`). The 22 `mask.frame_order` log records (every real dataset load so far) all say ascending, so they agree today. A
dataset recorded in another order would link passages across the wrong neighbours. Fix: pass the same order in.

## Behaviour worth a decision

**D1. A persistent edit does not reach frames with their own individual mask** (Auto mask makes hundreds). Documented and intended
(`auto_transient_scan_and_mask_plan_2026-10-16.md:77`), but silent: dirt added at cube 0 afterwards is not masked in the auto-masked frames.
Cheap option: the status message after a persistent edit says "N later frames have their own mask and do not get this edit".

**D2. Load PNG replaces the frame's mask without undo and without asking.** Kept not-undoable on purpose (rule: check in first). Making it
undoable is now one line (`_commit_edit` instead of `set_mask_change`). Also: a 0/1 PNG (not 0/255) loads as an empty mask with "Loaded
mask" in the status bar; saying the pixel count, and refusing or reading `max <= 1` files as 0/1, would catch it.

## Performance

**P1. Add selection at 2048² with a rotation: ~85 ms on the GUI thread**, 72 ms of it `area_selection_to_raw` working on the whole image
for a 60 px selection (16 ms without rotation; 21 ms at 900 x 1300). Limiting it to the selection's bounding box (plus a margin) makes it
a few ms; it fits with the B2 fix. Warp of the base 5 ms, merge 1 ms, compress 2 ms.

## Code refinement

- `MaskModule.apply_morphology` and `paint_brush` have no caller in the app (editing goes through the area selection: Modify selection,
  brush selection); `raster_tools.apply_brush_stamp` and `create_histogram_mask`, `MaskModule.set_histogram_highlight_range` are unused.
  `MaskSettings.histogram_enabled` / `figure_enabled` / `histogram_mask` / `figure_mask` are dead but are session fields: leave the fields.
- `module.py` docstring: "Mostly not wired through `undo_manager`", "Still not built" (file load / save, HDF5 persistence exist), "The brush
  has no canvas stroke yet"; `mask_file_actions.py` docstring still describes Clear (moved 2026-11-23) and "no undo for any Mask command".
- The Mask tab's `chromatic: ChromaticModule` parameters receive a `CorrectionsModule` (`MaskTab`, `MaskSelectionEditor`,
  `resolve_mask_edit_base`, `plan_mask_edit_base`): correct objects, misleading type hints and names.
- `MaskModule.set_mask_change` (PNG load) at a persistent scope keeps an individual mask of the same frame, unlike `_commit_edit`, which
  removes it. Unreachable from the UI today (the Scope shows "individual" on such a frame).
- `mask_rows._individual_entry` greys "Make it individual" when the frame already has an individual mask; the menu rule says leave it out.

## Built (same day, maintainer: "fix all, also look at speed-up those selection and do clean up")

Decisions: B2 fixed (no holes), D1 status note, D2 Load undoable plus pixel count and 0/1 files.

| item | where | result |
|---|---|---|
| B1 | `MaskPngActions._on_save` saves `resolve_mask_edit_base(...)` (the `CorrectionsModule` passed in as `corrections`) | Save then Load at a frame that inherits a mask gives it back unchanged |
| B2 + P1 | `preprocess.area_selection_to_raw` rewritten; `transform.raw_pixels_drawn` (cached per geometry) | see below |
| Remove blob | `raster_tools.blob_in_mask` in `MaskSelectionEditor.remove_region` | the whole blob, also its edge pixels no displayed pixel draws |
| B3 | `scan_transients(in_given_order=)`, the Scan panel passes `frame_order.acquisition_order` | the Scan links passages along the recording order, as the masks use |
| D1 | `MaskModule.individual_masks_after`; Add / Subtract / Replace / Remove blob / Load say "N later frames have an individual mask ... did not get this edit" | |
| D2 | `MaskModule.load_mask` (one undo step, `_commit_edit`); `io.read_mask_image` reads a 0/1 file as a mask; Load says the pixel count, warns at 0 | |
| menu | `mask_rows._individual_entry` leaves the entry out | |
| clean-up | removed `MaskModule.apply_morphology` / `paint_brush` / `set_histogram_highlight_range`, `raster_tools.create_histogram_mask` / `brush_stamp_bounds` / `apply_brush_stamp` / `morphology_changed_pixels` (and its test file), `preprocess.histogram_highlight_mask_to_raw` (Feature map uses `area_selection_to_raw`); docstrings of `module.py`, `mask_file_actions.py`, `raster_tools.py`; `chromatic:` hints in the Mask tab say `CorrectionsModule` | |

**Selection -> raw pixels, how.** A raw pixel the display draws (`raw_pixels_drawn`: the display's own nearest warp run on an image of
pixel indices, so the same rounding) is selected when a displayed pixel drawn from it is: what is shown is what is stored. A raw pixel no
displayed pixel draws takes the value of the displayed pixel it lands on (OpenCV inverse warp, nearest). Without a rotation both are the
plain flip / crop, bit-identical to before (checked over every flip / crop combination with random selections). Only the selection's
bounding box is computed. Probe (scratchpad `pull_check.py`, 300 x 410 unless noted):

| | before | after |
|---|---|---|
| holes in a filled selection, 0.3 / 1.91 / -5 / 33 deg | 4 / 109 / 822 / 17,819 | 0 |
| Selection from mask -> back, raw px changed, 1.91 / 5 deg (only undrawn pixels can change) | 9 / 52 | 5 / 29 |
| Remove blob: raw px left, ~290 blobs, up to 5 deg | up to 52 | 0 (none taken from another blob) |
| 60 px selection, 2048^2, 1.4 deg | 72-84 ms | 1.4 ms |
| near-full selection, 2048^2, 1.4 deg / 0 deg | 172 / 91 ms | 38 / 4 ms |
| first edit after a geometry change (builds the drawn-pixel map), 2048^2 / 900 x 1300 | | 44 / 11 ms |

A pure pull (every raw pixel from the displayed pixel it lands on) was tried first: no holes and ~1 ms, but "Selection from mask" then
Replace changed ~1 % of the edge pixels at 1.91 deg (81 px), because the display's rounding and the pull's disagree at edges. The mixed
rule above keeps the display's answer wherever there is one.

Tests: `tests/unit/test_lspri_area_selection_to_raw.py` (no holes, seam particle, round trip, corners, flip / crop exact),
`tests/unit/test_lspri_mask_tab_audit_fixes.py`, `tests/integration/test_lspri_mask_png_and_editor_fixes.py`; updated
`test_lspri_selection_wand_panel.py`, `test_lspri_rewrite_nan_handling.py`, `test_lspri_rewrite_mask_rows.py`.
