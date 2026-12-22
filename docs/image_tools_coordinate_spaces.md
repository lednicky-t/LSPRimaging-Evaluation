# Image Tools: Coordinate Spaces and Where They Apply

> **Status: reference.** Kept up to date: the standing description of this topic. If it disagrees with the code, the code wins and this file is corrected.

What the image tools (rotation, flip, crop) touch, why, and what follows them. Rewritten 2026-12-16 for the current code (the first
version, 2026-09, described the original app's files: `main_window.py`, `gui/analysis_tasks.py`, `gui/mask_controller.py`).

## What the image tools are

`GeometrySettings` (`image_tools/geometry/model.py`) holds rotation, flip and crop; `GeometryModule` (`image_tools/geometry/module.py`)
is the only thing that changes them, one undo step per edit. `image_tools/geometry/transform.py` applies them in the order
**rotate -> flip -> crop**: rotation resamples with Lanczos4 (pixels the rotation creates are NaN), flip and crop are exact array views.
The crop rectangle is stored on the rotated + flipped canvas.

## They are not display-only (deliberate)

The rotated / flipped / cropped pixel grid ("processed space") is what every calculation reads: the analysis scan, the background
estimate, the array finder and ROI placement, the chromatic landmark detection. ROI centres are stored in processed space. Why: a
levelled array and a tight crop make automatic spot finding and chunked export work much better than a tilted, wide frame.

## What follows a geometry edit

- **ROIs** follow: `roi_geometry_sync.RoiGeometrySync` maps every ROI centre, rectangle angle, mask raster, per-wavelength position and
  timeline from the old to the new processed space (`transform.geometry_change_remapper`), inside the same undo step. Undo / redo replay
  that step and do not remap again (`UndoManager.replaying`).
- **The crop** follows a rotation or flip (2026-12-16): it keeps the same size and the same centre on the sample
  (`transform.crop_following_content`), so a flip no longer shows the mirror-image part of the frame.
- **Masks** are stored in raw pixel space and warped forward at each use (`warp_mask()`), so they never go stale.
- **Area selections** are cleared (`AreaSelectionModule.reset`).

- **The chromatic correction** follows (2026-12-16): `ChromaticModule.follow_geometry` re-expresses each fit as `G A G^-1` (the same
  physical map in the new pixel coordinates; nothing is refitted), moves the landmarks, and moves an enabled search area like the crop. Same
  undo step, called by `RoiGeometrySync`. Before, a fit kept after a flip was up to 1.9 px off (LbL, 470 nm).

- **The position correction** follows (2026-12-16): `PositionTable.following_geometry` re-expresses each cube's shift and angle for the
  new image (exact, not re-snapped), same undo step. A saved position check is marked out of date by any geometry edit and cannot build a
  table in the old space.

## Guarantees

- Source image files are never written.
- The OME-Zarr export is the only place a geometry is baked into saved pixels, and it always writes a new folder.
