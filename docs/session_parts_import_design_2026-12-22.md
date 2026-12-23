# Import session parts (design, 2026-12-22)

> **Status: history.** Built 2026-12-22 (File > Import > Session Parts...); all decisions taken (section 9); not yet seen in the running app. Code map: section 8.

Maintainer request (2026-12-22): take chosen parts of another session (ROIs, image tools, the mask, ...) and put them into the
open session or into a new one, without copying a dataset. The parts named as most important: **ROI positions, image tools, the
mask** (the Mask tab's mask: the areas left out of the analysis).

How it differs from what exists:

| Command | Result |
|---|---|
| OME-Zarr export with Session carry (`storage/session_carry.py`) | a **new** session in the exported dataset, everything moved into its pixels |
| File > Import > Session Package (`storage/session_package.py`) | a **new** session, everything (results optional) |
| **This: File > Import > Session Parts...** | the **open** session or a **new** one, only the ticked parts; each replaces or adds |

Approved by the maintainer on 2026-12-22 as an exception to "new sessions start blank" (D1), next to the session carry and the
package import.

## 1. The parts

Grouped as the user thinks of them; each maps to fields of `SessionState` (`storage/session.py`) and one module's restore method
(`app_wiring/session.py` `apply_session`).

| Part (dialog) | `SessionState` fields | Space / key | Other dataset? | Replace / Add |
|---|---|---|---|---|
| **ROIs**: shapes, positions, groups, arrays | `rois`, `groups`, `arrays` | processed | yes (section 3) | both |
| ROIs: per-wavelength nudges | inside each `AreaRoi` | processed, per wavelength | only wavelengths present in both | with the ROIs |
| ROIs: per-cube moves (timeline) | inside each `AreaRoi` | processed, per cube | same dataset only | with the ROIs |
| ROI detection settings | `detection_settings` | none | yes | replace |
| **Rotation, flip, crop, calibration** | `geometry` | raw size | yes; crop clipped to the image | replace |
| **Chromatic correction** (models) | `chromatic_settings`, `chromatic_models` | processed, per wavelength | yes, if the wavelengths match; marked "fitted on another dataset" | replace |
| Chromatic landmarks | `chromatic_landmarks` | per frame | same dataset only | replace |
| Background removal settings | `background` | none | yes | replace |
| Position correction | `position_correction` | per cube, measured on pixels | same dataset only | replace |
| **Mask** | `mask_changes` (+ PNGs) | raw, per frame | yes (section 4) | both |
| Mask settings | `mask_settings` | none | yes | replace |
| Analysis settings | `metric_settings`, `statistics_settings` | none | yes | replace |
| Frame roles | `frame_roles` | per frame | same dataset only | replace |
| Experiment plan edits, RI table | `plan_edits`, `refractive_index` | per cube / time | same dataset only (RI table: yes) | replace |
| Plot looks | `plot_line_order`, `plot_axes` | none | yes | replace |

**Never imported**: results (`analysis/scan.h5`), mask pointers (made by Scan from the pixels), selection, undo history,
spectral correction (a file per session, measured; can be added later if wanted).

"Same dataset only" parts are greyed with the reason in the tooltip when the source belongs to another dataset. "Same dataset" is
decided by `dataset/packages.py` `dataset_identity` (already used by the package import warning).

## 2. Dialog

```text
Screen purpose: bring chosen parts of another session into the open session or a new one.
Main user actions: pick the source session; pick the target; tick parts; Preview; Import.
Layout: one dialog.

  Source  [ LbL run 3 / session "Main"  (2026-12-20, 1,243 ROIs)  v ]  [Browse...]
          Same dataset | Other dataset: 1300x900 both; 31 of 31 wavelengths match; 12 vs 40 cubes
  Into    (o) the open session "Main"     ( ) a new session  [name: Imported from LbL run 3      ]

  [x] ROIs   1,243 ROIs, 12 groups, 2 arrays      (o) Replace the 980 ROIs   ( ) Add to them
       [x] per-wavelength nudges    [ ] per-cube moves (same dataset only)   [x] detection settings
  [x] Image tools
       [x] Rotation, flip, crop, calibration    1.42 deg, crop 1200x850  (open session: 0 deg, no crop)
       [ ] Chromatic correction                 31 wavelengths
       [ ] Background removal settings
       [ ] Position correction                  (same dataset only)
  [x] Mask   first cube: 3 persistent masks     (o) Replace   ( ) Add (union)
       (o) the first cube's persistent masks, at their wavelengths
       ( ) one mask from the start: the mask in effect at [cube 0, 720 nm v]
       [ ] also the first cube's individual (one-frame) masks
       [x] mask settings
  [ ] Analysis settings   [ ] Frame roles   [ ] Plan edits + RI table   [ ] Plot looks

  Will replace: ROIs, geometry, mask. Scan results of the replaced ROIs become stale (Scan again).
  14 ROIs fall outside the image: kept, marked.

                                             [Preview]  [Import]  [Cancel]
Important states: no dataset -> menu entry greyed; a session loading or a task running -> greyed / refused (like the package import);
  nothing ticked -> Preview and Import greyed; source unreadable -> message, nothing changed; "a new session" -> Replace / Add greyed
  (a new session has nothing to add to).
Source list: like Recent Sessions (`docs/recent_and_find_sessions_2026-12-03.md`): the open dataset's other sessions first, then the
  recent ones of other datasets, each with date and ROI count; Browse = a session folder or a session package folder.
```

## 3. ROIs and rotation / crop: the prompt (correctness)

ROIs are stored in **processed** space (after rotate / flip / crop); the mask is in **raw** space
(`docs/image_tools_coordinate_spaces.md`). So copying ROI numbers is only right when both sessions have the same rotation, flip and
crop. When they differ, Import (and Preview) first asks (D3):

```text
Rotation / flip / crop differ between the two sessions (source: 1.42 deg, crop 1200x850; open session: 0 deg, no crop).
How should the imported ROIs be placed?

  [Keep them on the same camera pixels]   (recommended: they cover the same particles as in the source)
  [Copy the positions as numbers]         (same place in the displayed image; on other particles if the image is turned)
  [Cancel]
```

- Asked only when ROIs are ticked and rotation / crop are not (with both ticked the numbers mean the same thing, nothing to ask).
- **The other way round** too: rotation / crop ticked, ROIs not, and the open session has ROIs (target = open session): the same
  question for the ROIs that stay ("keep them on their pixels" moves them with the new rotation, as a rotation in the Image tools
  tab does through `RoiGeometrySync`; "keep the numbers" leaves them).
- "Same camera pixels" = source processed -> raw -> target processed. The maths is the session carry's (`session_carry.ExportTransform`,
  `_carry_roi`, `carry_affine` for the chromatic models), generalised from "export frame" to "geometry A -> geometry B" in one shared
  module that both use (not copied). Painted ROI masks are resampled with the existing nearest-neighbour warp.
- ROIs outside the target image: kept, counted and marked, never silently deleted.

## 4. The mask: first cube only (D4)

Mask changes are keyed by frame `(cube, wavelength)`; a persistent one applies from its frame on, through later cubes. In practice
the persistent mask drawn in the first cube is the one for the whole dataset, so only the **first cube of the source** is imported:

- **The first cube's persistent masks, at their wavelengths** (default): each persistent change of the source's first cube goes to
  the target's first cube at the same wavelength (`whole_cube` kept). A wavelength the target's first cube lacks: that change is left
  out and listed (no silent skip). Q4: or the nearest wavelength?
- **One mask from the start**: the mask in effect at a chosen frame of the source's first cube (default: its last wavelength, so every
  persistent change of the cube is in it) becomes one persistent `whole_cube` change at the target's first cube. Simplest when the
  wavelengths differ.
- **Individual (one-frame) masks** of the first cube: only when ticked (default off; they usually mark a passing event in that frame).

Replace = the target's mask changes of the first cube are removed first (later cubes' changes are kept and listed in the summary).
Add = union (pixel OR) with the target's mask at the same frame; raw space, so no resampling.
Raw image sizes differ: the mask is cut / padded at the top-left, with a warning (no scaling: pixels are pixels).

## 5. Replace or Add (D6)

Only ROIs and the mask can be added; every setting part replaces (adding settings has no meaning).

- **ROIs, Add**: imported ROIs get new ids after the highest existing one, so no existing ROI changes id; their arrays come along. The
  scan results of the existing ROIs **are kept** (results survive added ROIs: `scan_selection_and_carry_2026-12-04.md`); the new
  ROIs have none until Update. Q3: groups of the same name merged or kept apart; imported ROIs lying on an existing ROI (centre
  inside it) skipped or added?
- **ROIs, Replace**: the existing ROIs, groups and arrays are replaced; their results become stale through the cell hash.

## 6. Preview: apply, look, then Keep or Revert

A separate drawing of "what it would look like" would need its own renderer of image + ROIs + mask + rotation, a second copy of what
the Image panel already draws (the export renderer `panels/image/image_figure_export.py` `ImageFigure` wraps the live plot, so it
cannot draw a picture of a state that is not the open one). Instead, **Preview applies the import for real and lets the user look
at it in the whole app**, then decide:

```text
  [status bar / floating bar]  Previewing import from "LbL run 3": ROIs, rotation, mask.   [Keep]  [Revert]
```

- Applied as one undo step (section 7), so Revert is that undo; exact, no second code path.
- **Autosave is held** during the preview (`set_root(enabled=False, reason="Previewing an import: Keep or Revert")`): nothing reaches
  disk until Keep. Revert leaves the session file exactly as it was.
- Editing is paused during the preview (the session-load gate, `panels/session_prompts.SessionPrompts`), but viewing is free:
  wavelength / cube sliders, zoom, the ROI table, Spectra (with the stale marks). So the user can check the mask at several
  wavelengths and the ROIs at several cubes.
- Keep, target = open session: backup written, autosave back on, record written.
- Keep, target = new session: the previewed state is written into a new session (`session_index.create_session`, as the package import)
  and that session is opened; the open session is then restored from its own file, which the held autosave never touched.
- Closing the window or opening another dataset during a preview asks Keep / Revert first.
- Cost: as long as the parts take to apply (a rotation change re-rotates the shown plane: the same as doing it in the Image tools tab).

A lighter option for later: a "ghost" layer in the Image panel drawing the imported ROI outlines and mask over the current image
without applying anything. It cannot show a rotation change, so it is not the first choice.

## 7. Undo, backup, record (D2: all three)

- **One undo step** "Import session parts": the replaced parts are captured before; Ctrl+Z puts them back. Unlike a session load
  (which clears the undo stack), this is a user edit.
- **Backup**: on Keep into the open session, `session.json` is copied to `session_before_import_<time>.json` (atomic write). Mask PNGs
  need no copy: old versions are never deleted. Undo is lost at quit; the backup is not.
- **Record**: `imported_parts.json` in the target session folder, one entry per import: time, source dataset + session id, parts,
  Replace / Add, mask mode, placement chosen in the prompt (pixels / numbers) and the geometry mapping, counts left out / outside. Not
  in `session.json`, so the autosave can never drop it (as `derived_from.json`). Goes into `docs/format_versioning.md`.
- Results: nothing is deleted; replaced parts make the affected cells stale through the cell hash, as any edit. No change to the
  `session.json` format.

## 8. Code shape (as built)

Pure, no Qt (unit-tested in `tests/unit/test_lspri_session_parts_merge.py`):

- `storage/session_parts.py`: `Part`, `ImportChoices`, `DatasetFacts`, `part_availability` (what can be ticked, and why not),
  `placement_map` / `geometries_differ` (source processed -> raw -> target processed; the raw images share their top-left pixel),
  `merge_parts(current, source, choices, ...) -> MergedSession` (state, `ImportReport` with counts and notes, the modules touched, a
  mask to OR in), `add_mask` (the Add of one mask into every mask from the first cube on), `one_mask_candidates`.
- Shared with the existing code instead of copied: `roi/remap.py` (`remap_roi_geometry`, also used by `RoiToolbox.remap_all`),
  `roi/rasterize.py` `remap_roi_mask_by`, `image_tools/chromatic/geometry_follow.py` (the chromatic fits and landmarks following a
  geometry change, also used by `ChromaticModule.follow_geometry`), `combined_geometry_affine_xy(..., new_raw_shape=)`.
- `dataset/session_parts_source.py` (in `dataset/` because it reads the source's dataset: import layers): `read_source` (a session folder
  or a session package; the same dataset, a package's identity, or the other dataset's file list for its size and wavelengths),
  `append_record` (`imported_parts.json`), `write_new_session` (rolled back on failure).

Qt:

- `storage/session_parts_task.py`: the jobs' thread (status-bar task, Cancel).
- `app_wiring/session.py`: `apply_parts(state, parts, which)`; `apply_session` = all `MODULE_PARTS` + the selection + clear undo.
- `undo/manager.py` `hold(reason)` / `release()`: no undo or redo while a preview is on screen.
- `panels/session_prompts.py` `set_previewing(message)`: editing paused during the preview (as during a load).
- `app_wiring/session_parts_import.py` `SessionPartsImport`: read, merge, apply as preview (autosave held), Keep (backup + record, then
  saved, one undo step) / Revert; a new session: written, then opened, the open session put back as it was.
- `app_wiring/session_parts_menu.py` `SessionPartsMenu`: the menu entry, the dialog, the placement questions, the Keep / Revert strip.
- `panels/session_parts_dialog.py`, `panels/session_parts_preview_bar.py`: display only.
- Integration tests: `tests/integration/test_lspri_session_parts_import.py`, `test_lspri_session_parts_dialog.py`.

Differences from the design above:

- Opening another session or dataset during a preview **drops** the preview (nothing was saved; the status bar says so) instead of
  asking Keep / Revert. Closing the window during a preview goes through the window's usual question about unsaved edits (autosave
  is held with a reason).
- The dialog has **Import** (Keep at once) next to **Preview**.

## 9. Decisions

Taken (maintainer, 2026-12-22):

- **D1** Target: the open session **or** a new session, chosen in the dialog.
- **D2** Undo step + backup + record: all three.
- **D3** Rotation / crop differ: a prompt lets the user choose (section 3).
- **D4** Mask: the first cube only, with options (section 4).
- **D5** Source picker like Recent Sessions, plus Browse.
- **D6** Replace or Add, chosen per part (ROIs and mask; the mask's Add only with "one mask").
- **Q1** A new session holds only the imported parts.
- **Q2** Preview = apply, look, Keep / Revert (section 6); the ghost layer maybe later.
- **Q3** ROIs Add: same-name groups kept apart as "name (imported)"; imported ROIs lying on an existing ROI are skipped (counted in
  the report).
- **Q4** A mask at a wavelength the target's first cube lacks: left out and listed; in the "one mask" mode it goes to the nearest
  wavelength and the report says so.
