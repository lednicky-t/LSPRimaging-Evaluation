# Image tools tab audit (2026-12-16)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

First of the ribbon-tab audits that follow the image panel audit (`image_panel_perf_audit_2026-12-16.md`). Scope: the Image tools tab (Rotation, Flip,
Crop, Calibrate) and what sits behind it: `panels/image/transforms_settings.py`, `crop_tool.py`, `rotate_line_tool.py`, `measure_line_tool.py`,
`measure_controls.py`, `crop_measure_controls.py`, `crop_size_controls.py`, `length_field.py`, `auto_transforms.py`, `image_tools/geometry/*`,
`roi_geometry_sync.py`, and the undo manager where it meets them. Nothing was changed; numbers come from probes in the session scratchpad.

## Bugs

**B1. Undo / redo of a rotation, flip or crop moves the ROIs twice.** The batch holds the geometry command and the ROI remap command. Replaying it re-emits
`geometry_changed`, and `RoiGeometrySync._on_geometry_changed` remaps the ROIs a second time and pushes a new "Reposition ROI" step. Probe, real rotate tool,
1.91° two-click rotation, ROI at (20, 30):

| step | angle | ROI centre | undo stack |
|---|---|---|---|
| rotated | 1.91 | (20.961, 32.151) | Add ROI, Aligned |
| undo | 0 | (20.0, 30.0) | Add ROI, **Reposition ROI** (stray) |
| redo | 1.91 | **(21.993, 34.268)**, 2.3 px off | + Reposition ROI, Aligned |
| undo, undo | 0 | (21.993, 34.268): ROIs moved, image did not | |

The error grows with the angle and the distance from the image centre. `test_rotating_with_an_existing_roi_undoes_both_in_one_step` misses it: it keeps the live
ROI object (`roi_by_id`) and compares it with itself after redo.
Fix: `UndoManager` exposes that it is replaying (a flag set around `command.undo()` / `redo()`); `RoiGeometrySync` then only updates its baseline and does not
remap. Test: copy the coordinates and check the undo stack depth after undo.

**B2. Five geometry commands are not batched with their ROI remap**, so they leave two undo steps: Reset rotation, Reset crop, Flip H / V
(`transforms_settings.py`), Auto rotate (`auto_transforms.py:276`), Auto crop (`:369`). Only the rotate tool and the crop tool batch. Fix in one place:
`GeometryModule`'s commands open a batch themselves when none is open (needs a nesting-safe batch helper in `UndoManager`), so every caller gets it.

**B3. The Measure calibration fields round to whole micrometers** (`measure_controls.py:155`, `setDecimals(0)`). Typing *d* on a slanted line fills dx and dy
rounded, and Apply calibrates x and y from those rounded values. Example: dx 30 px, dy 400 px, d = 100 µm: x becomes 7/30 = 0.233 µm/px, y 100/400 = 0.250
µm/px, 7 % apart instead of equal. The x / y pixel size goes into the OME-Zarr export (`dataset/io.py:906`) and every µm readout. Fix: 2 to 3 decimals, and
Apply sends the unrounded values.

**B4. Flipping or rotating an already-cropped image shows a different part of the sample.** The crop rectangle is stored in rotated and flipped canvas
coordinates and stays where it is. Probe on a 1300 x 900 frame with a 300 x 200 crop at (100, 100): Flip H moves a ROI at the crop centre from x = 150 to x = 949,
far outside the crop. A 2° rotation moves it about 37 px (the canvas grows). Decision needed: should the crop follow the image content (same centre on the
sample, mirrored for a flip)? That changes behaviour, not the saved format.

**B5 (small).** `LengthField._refresh` decides "micrometers" with `factor != 1.0` (`length_field.py:65`), so a calibration of exactly 1.000 µm/px is shown as px.

**B6 (small).** `CropTool._clamp_resize` rounds the left edge and the width separately, so the fixed right edge can move 1 px when the dragged edge lands
exactly on .5. Rounding the edges, then taking the width from them, avoids it.

## Performance

**P1. ROI remap per geometry edit, GUI thread: about 210 ms for 1000 circle ROIs per 0.1° arrow-key step** (2048² dataset). `remap_point_for_geometry_change`
rebuilds the same old -> new affine for every point (0.27 ms each; ROI timelines and per-wavelength positions add more points). Computing the matrix once per
change in `RoiGeometrySync` gives the same numbers, bit for bit, for about 1 ms of matrix work. Holding an arrow key currently queues steps.

**P2. Measure: every mouse move broadcasts a geometry `cosmetic_changed`** (`set_measurement_anchors`, while placing point 2 and while dragging a point).
Listeners: the panel's full redraw (a pixel re-render on the render thread: 163 ms at 2048² with a rotation), the ROI table refresh, every `LengthField`
(restyles with `setStyleSheet`), the unit toggles, the scale bar, the Find pop-out stats. Nobody displays the anchors except the tool itself. Fix: those
listeners ignore `reason == "measurement_anchors"`. Wider: a cosmetic geometry change (units, scale bar, calibration) needs the overlays redrawn, not the pixels.

**P3. `_outside_source_mask` is rebuilt for every rotated frame**: 24.5 of 163 ms (15 %) at 2048². The export already caches it per shape and geometry
(`_export_plan`). The same small cache in `_cv2_affine` helps slider stepping and Play with a rotation. Render thread: latency, not a freeze.

**P4. (small)** `TransformsSection._refresh_from_settings` renders four SVG icons on every geometry change: 1.5 ms per arrow step. An icon cache per
(name, colour) like `frame_tools._cached_icon` removes it.

**P5. (question)** Each arrow press is its own undo step (50 presses = 50 Ctrl+Z). Consecutive nudges could merge into one step (`merge_key`).

## Code refinement

- `transforms_settings.py` docstring (90 lines) describes a second `TransformsSection` in the Workflow panel. Only `ribbon_build.py:64` creates one now.
- `docs/image_tools_coordinate_spaces.md` names removed files (`main_window.py`, `gui/analysis_tasks.py`, `mask_controller.py`) and still lists the "known gap"
  that `RoiGeometrySync` closed.
- `transform.py`: `_combined_export_transform` and `combined_transform_for_box` repeat the rotate / flip / crop-origin code. The first docstring says "GUI paths
  untouched", which is no longer true (the display path uses it).
- `getattr(settings, "image_tools_enabled", True)` in three places, `False` in `raw_to_processed_affine_xy`: the field always exists, so a plain attribute.
- `spatial_output_shape` and `spatial_coordinate_maps` allocate a full-size probe array only to choose a code path from the shape.
- (unverified) The Play preview's bilinear warp (`fast=True`) uses a NaN border, which can make the NaN edge up to 1 px wider than the exact path. The docstring
  says "same NaN pixels". Display only.

## Built (same day, maintainer: "do all")

Decisions taken with the recommended answers: the crop follows the sample (B4), 3 µm decimals with exact values sent (B3), arrow nudges
less than 1.5 s apart are one undo step (P5).

| item | where | result |
|---|---|---|
| B1 | `UndoManager.replaying`; `RoiGeometrySync` re-baselines and returns while it is True | undo / redo restore the ROI exactly, no stray steps |
| B2 | `UndoManager.step()` (joins an open batch); every `GeometryModule` command runs in one (`_command`) | Reset rotation / crop, Flip, Auto rotate, Auto crop: one step each |
| B3 | `measure_controls.py`: `_UM_DECIMALS = 3`, exact values in `_um`, Apply takes an unconfirmed typed value first | audit example: x = y µm/px |
| B4 | `transform.crop_following_content`; `GeometryModule.set_raw_shape_source` (wired in `app_rewrite`); `CropTool` adopts a crop change of any reason | flip exact (`x' = W - x - w`); rotation keeps the crop centre within 0.5 px |
| B5 | `LengthField._in_um` | 1.000 µm/px shows µm |
| B6 | `CropTool._clamp_resize` rounds edges, then sizes | |
| P1 | `transform.geometry_change_remapper` (bit-identical) | 0.1° step, 1000 ROIs: **210 -> 16 ms** GUI |
| P2 | `GeometryModule.display_changed` (no anchors); 8 display listeners moved to it; the panel redraws scale bar + overlays, not pixels | ruler moves: no image / ROI table / field redraws |
| P3 | `transform._cached_outside_source_mask` (4 entries, locked, read-only) | rotated frame 136 -> 125 ms (2048²), 39 -> 34 ms (1300 x 900), interleaved medians |
| P4 | `transforms_settings._cached_icon` (key includes theme brightness) | 1.54 -> 0.03 ms per geometry change |
| P5 | `begin_batch(merge_key=, merge_window_s=)`, `_RunCommand`; `RotateLineTool` nudges | |
| refinement | `_combined_export_transform` = `combined_transform_for_box`; shape-only path checks; docstrings; `image_tools_coordinate_spaces.md` rewritten | `transform.py` bit-identical to before over 240 geometry combinations |

The fast (Play) warp's NaN edge: measured, 1 extra NaN pixel of 33,070 at 0.7°, none at 1.4 / -7.3 / 33°; docstring corrected, no code change.
Left as is: `getattr(settings, "image_tools_enabled", ...)` (`dataset/io.py` passes other settings objects).

**New open question:** the fitted chromatic correction is not re-expressed after a rotate / flip / crop (ROIs are). Auto crop even
asks for the chromatic fit before it crops. See `image_tools_coordinate_spaces.md`, "Known gap".

Tests: `tests/unit/test_lspri_image_tools_tab_fixes.py`, `tests/integration/test_lspri_image_tools_tab_widgets.py`; the ROI geometry
sync undo test now copies the coordinates.

## Chromatic fit after a geometry edit, measured (2026-12-16)

`tools/chromatic_fit_after_geometry_edit.py` (run from `apps/LSPRi/eva`). The three sessions with a fit, all fitted with no rotation /
flip / crop. For each edit: how far each ROI is drawn and read at the fitted wavelengths when the old fit is kept (what the app does now),
against the fit re-expressed for the new geometry (`G A G^-1`). Error = |A(Gp) - G(Ap)| in pixels; worst fitted wavelength shown.

| edit | Bulk (161 ROIs, scale up to 1.0125) | LbL (160 ROIs, up to 1.0081) | Tomas (170 ROIs, up to 1.0010) |
|---|---|---|---|
| Auto crop (as it would crop) | 0.04 px (origin 3, 1) | **0.63 px** (origin 1, 78) | 0.04 px (origin 11, 10) |
| rotate by the measured lattice tilt | 0.00 (+0.019°) | 0.01 (-0.045°) | 0.00 (-0.005°) |
| rotate 1° | 0.17 | 0.12 | 0.03 |
| flip H | 0.48 | 0.58 | 1.30 |
| flip V | 1.03 | **1.86** | 1.27 |

ROIs are 34-41 px across; fit RMSE 0.0-0.23 px (Tomas up to 1.21). A crop moves the ROIs by (scale - 1) x the crop origin: small for these
arrays, but a crop deep into the frame (100s of px) would reach 1-3 px at 470 nm. A flip is the largest (the fit's scale centre jumps to
the mirrored side). Re-expressing the fit is exact affine algebra (`G A G^-1`, G = rotation / flip / shift), the same map
`RoiGeometrySync` uses for the ROIs. The landmarks would move the same way.

**Built (maintainer chose option 1, 2026-12-16):** `ChromaticModule.follow_geometry(change_xy, processed_shape)` re-expresses every fit
(`G A G^-1`, `global_shift_*` = the new translation, nothing refitted, the switch untouched), moves the landmarks like points, and moves an
enabled search area like the crop (same size, centre follows). `RoiGeometrySync(..., chromatic=)` calls it after the ROI remap, so it is in the
geometry edit's undo step and is skipped on undo / redo replay. Checked on the real sessions (all ROIs x 26 wavelengths, the ROI's spot at each
wavelength carried back to the raw frame): flip V 1.86 -> 3e-13 px (LbL), crop 300 px in 4.52 -> 5e-13 px (Bulk), rotate 1° 0.17 -> 7e-13 px.
Tests: `tests/unit/test_lspri_chromatic_follows_geometry.py`.

**Position correction, built the same way (maintainer, 2026-12-16):** `PositionTable.following_geometry(change_xy, processed_shape)`
writes each cube's motion `G P G^-1` again as "rotate about the new image centre, then shift": the angle changes sign under a flip, the shift
turns with the image plus `(R' - I)(o' - G o)` for the moved rotation centre; `shape` becomes the new processed shape. Not snapped again to
`q_px` (that would move cubes by up to `q_px / 2`); equal cubes stay equal, so `distinct_matrices` (the scan's shared ROI layouts) is
unchanged. `CorrectionsModule.follow_geometry` stores it as one undo entry inside the geometry step (`RoiGeometrySync(..., corrections=)`); the
switch stays as it was. A saved position *check* already records its geometry and is out of date after any edit
(`PositionCheckModule.stale_reason`), so it cannot rebuild a table in the old space. Checked through the full transform (`affine_for`,
chromatic then position) over flips, rotations and crops: same physical spot to < 1e-9 px; and against `G P G^-1` directly to 1e-12.
No saved session holds a table, so there are no real-data numbers.
