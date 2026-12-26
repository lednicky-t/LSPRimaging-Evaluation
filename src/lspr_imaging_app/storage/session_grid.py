"""Moving a session to another window of the dataset's stored planes: pure and Qt-free. Design record:
`docs/measured_area_reader_crop_2026-12-25.md`.

The readers hand out a dataset's **pixel grid** (`pixel_grid.py`): for a padded OME-Zarr export only its measured window, otherwise the
whole stored plane. Every position a session keeps is counted from that grid's top-left pixel, and the session records the grid it was
made in (`SessionState.pixel_grid`, schema 1.26; a file without one was made in the whole stored plane). When the session's grid is not the
dataset's, `move_session` re-expresses everything once, so the session shows and measures the same sample pixels as before.

The raw image moves by a whole number of pixels ``d`` (new window origin minus old): raw pixel ``p`` of the old grid is ``p - d`` in the
new one. What each part needs follows from the space it lives in (`docs/image_tools_coordinate_spaces.md`):

- *Raw space* (masks, mask pointers): shifted by ``-d``, cut to the new grid. Exact, nothing is resampled.
- *Processed space* (ROIs, arrays, chromatic fits and landmarks, the position correction, the measurement anchors): moved by
  ``G = A_new T(-d) A_old^-1``, where ``A`` is raw -> processed for the grid's raw size (`raw_to_processed_affine_xy`). With a rotation the
  rotated canvas changes size with the raw image, so ``G`` is a translation by a fraction of a pixel too; the algebra is the session-parts
  import's (`session_mapping.py`), exact, nothing refitted.
- *The crop* lives on the rotated canvas: it is shifted by the whole-pixel part of the same move, so it keeps framing the same sample.

Every field of `SessionState` is listed in `MOVED_FIELDS` or `UNMOVED_FIELDS` (a test checks), so a new field with a position in it cannot
be forgotten here.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace

import numpy as np

from ..image_tools.geometry.model import CropDefinition, GeometrySettings
from ..image_tools.geometry.transform import raw_to_processed_affine_xy, spatial_output_shape
from ..image_tools.mask.mask_pointers_state import MaskPointer, MaskPointersState
from ..image_tools.mask.model import MaskChange
from ..image_tools.mask.transient_detection import ContourMask
from ..pixel_grid import PixelGrid
from ..progress import StageProgress
from .session import SessionState
from .session_mapping import effective_geometry, followed_chromatic, mapped_rois, moved_position_block, point_map

logger = logging.getLogger(__name__)

MOVED_FIELDS = (
    "geometry",  # the crop and the measurement anchors
    "mask_changes",
    "chromatic_settings",  # the search area
    "chromatic_models",
    "chromatic_landmarks",
    "rois",
    "arrays",
    "mask_pointers",
    "position_correction",
    "pixel_grid",
    "mask_settings",  # the transient histogram / figure masks are dropped (recomputed from the settings)
    "mask_versions",  # emptied: every moved mask is a new file version
)
UNMOVED_FIELDS = (
    "background",
    "detection_settings",
    "metric_settings",
    "statistics_settings",
    "groups",
    "selected_cube",
    "selected_wavelength",
    "selected_roi_ids",
    "selection_locked",
    "hidden_roi_types",
    "frame_roles",
    "plan_edits",
    "refractive_index",
    "spectral_correction",
    "plot_line_order",
    "plot_axes",
    "lbl_fit",
    "file_version",
    "load_notes",
)


@dataclass(frozen=True)
class GridMove:
    """What `move_session` did: the state on the new grid, the grids, the raw shift and what the user should know."""

    state: SessionState
    source: PixelGrid
    target: PixelGrid
    notes: tuple[str, ...] = ()

    @property
    def moved(self) -> bool:
        return self.source != self.target

    @property
    def shift(self) -> tuple[int, int]:
        """How far every raw pixel moved, (x, y): negative = towards the top left."""
        return (self.source.x - self.target.x, self.source.y - self.target.y)


def source_grid(state: SessionState, plane_shape: tuple[int, int]) -> PixelGrid:
    """The grid ``state`` was made in: its recorded one, or the whole stored plane of ``plane_shape`` (height, width) for a file without one."""
    return state.pixel_grid if state.pixel_grid is not None else PixelGrid.whole(plane_shape)


def check_same_planes(source: PixelGrid, target: PixelGrid) -> None:
    """Raise ValueError when the two grids are windows of stored planes of different sizes: then the session belongs to another dataset."""
    if source.plane_shape != target.plane_shape:
        raise ValueError(
            f"The session was made on stored images of {source.plane_shape[1]} x {source.plane_shape[0]} px, this dataset's are "
            f"{target.plane_shape[1]} x {target.plane_shape[0]} px: it belongs to another dataset."
        )


def move_session(
    state: SessionState,
    target: PixelGrid,
    progress: Callable[[float, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> GridMove:
    """``state`` re-expressed on ``target`` and stamped with it. Unchanged (only stamped) when it is already there.

    Raises ValueError when the session was made on stored planes of another size: it belongs to another dataset, and no move is right."""
    source = source_grid(state, target.plane_shape)
    check_same_planes(source, target)
    if source == target:
        return GridMove(replace(state, pixel_grid=target), source, target)
    stages = StageProgress({"positions": 0.2, "masks": 0.8}, progress, cancelled)
    stages("positions", 0.0, "Moving the session's positions")
    notes: list[str] = []
    dx, dy = target.x - source.x, target.y - source.y
    old_geometry = effective_geometry(state.geometry)
    new_geometry, crop_note = _moved_crop(old_geometry, source.shape, target.shape, dx, dy)
    if crop_note:
        notes.append(crop_note)
    shift = np.array([[1.0, 0.0, -float(dx)], [0.0, 1.0, -float(dy)], [0.0, 0.0, 1.0]])
    matrix = (_as_3x3(raw_to_processed_affine_xy(target.shape, new_geometry)) @ shift
              @ np.linalg.inv(_as_3x3(raw_to_processed_affine_xy(source.shape, old_geometry))))[:2]
    processed_shape = _processed_shape(target.shape, new_geometry)

    rois, arrays, lost = mapped_rois(state.rois, state.arrays, matrix)
    if lost:
        notes.append(f"{lost} ROI pixel shape(s) fell outside the image and could not be moved.")
    position, position_note = moved_position_block(state.position_correction, matrix, processed_shape)
    if position_note:
        notes.append(position_note)
    geometry = _moved_anchors(replace(state.geometry, crop=replace(new_geometry.crop) if state.geometry.image_tools_enabled
                                      else replace(state.geometry.crop)), matrix)
    moved = replace(state, geometry=geometry, rois=rois, arrays=arrays, position_correction=position, pixel_grid=target,
                    mask_settings=replace(state.mask_settings, histogram_mask=None, figure_mask=None), mask_versions={})
    if state.chromatic_models or state.chromatic_landmarks or state.chromatic_settings.chromatic_grid_bounds.enabled:
        moved = followed_chromatic(moved, state, matrix, processed_shape)

    masks, mask_notes = _moved_masks(state.mask_changes, source.shape, target.shape, dx, dy, stages)
    notes.extend(mask_notes)
    pointers, dropped = _moved_pointers(state.mask_pointers, target.shape, dx, dy)
    if dropped:
        notes.append(f"{dropped} mask pointer(s) lay outside the measured area and were left out.")
    moved = replace(moved, mask_changes=masks, mask_pointers=pointers)
    stages("masks", 1.0, "Session moved")
    return GridMove(moved, source, target, tuple(notes))


def _as_3x3(matrix: np.ndarray) -> np.ndarray:
    out = np.eye(3)
    out[:2] = np.asarray(matrix, dtype=np.float64)[:2, :3]
    return out


def _processed_shape(raw_shape: tuple[int, int], geometry: GeometrySettings) -> tuple[int, int]:
    if not geometry.image_tools_enabled:
        return (int(raw_shape[0]), int(raw_shape[1]))
    height, width = spatial_output_shape(raw_shape, geometry)
    return (int(height), int(width))


def _moved_crop(
    geometry: GeometrySettings, old_raw: tuple[int, int], new_raw: tuple[int, int], dx: int, dy: int
) -> tuple[GeometrySettings, str | None]:
    """``geometry`` (effective) with its crop shifted on the rotated canvas by the whole-pixel part of the move, and a note when the
    shifted crop had to be cut to the new canvas."""
    crop = geometry.crop
    if not (crop.enabled and crop.width > 0 and crop.height > 0):
        return geometry, None
    canvas = replace(geometry, crop=CropDefinition())
    shift = np.array([[1.0, 0.0, -float(dx)], [0.0, 1.0, -float(dy)], [0.0, 0.0, 1.0]])
    canvas_move = (_as_3x3(raw_to_processed_affine_xy(new_raw, canvas)) @ shift
                   @ np.linalg.inv(_as_3x3(raw_to_processed_affine_xy(old_raw, canvas))))
    x = int(crop.x) + int(round(float(canvas_move[0, 2])))
    y = int(crop.y) + int(round(float(canvas_move[1, 2])))
    canvas_h, canvas_w = _processed_shape(new_raw, canvas)
    x0, y0 = min(max(x, 0), canvas_w - 1), min(max(y, 0), canvas_h - 1)
    x1, y1 = min(x + int(crop.width), canvas_w), min(y + int(crop.height), canvas_h)
    moved = CropDefinition(x=x0, y=y0, width=max(x1 - x0, 1), height=max(y1 - y0, 1), enabled=True)
    note = None
    if (moved.x, moved.y, moved.width, moved.height) != (x, y, int(crop.width), int(crop.height)):
        note = (f"The crop reached past the measured area and was cut to {moved.width} x {moved.height} px "
                f"(was {int(crop.width)} x {int(crop.height)} px).")
    return replace(geometry, crop=moved), note


def _moved_anchors(geometry: GeometrySettings, matrix: np.ndarray) -> GeometrySettings:
    remap = point_map(matrix)
    x1, y1 = remap(geometry.measurement_anchor1_x_px, geometry.measurement_anchor1_y_px)
    x2, y2 = remap(geometry.measurement_anchor2_x_px, geometry.measurement_anchor2_y_px)
    return replace(geometry, measurement_anchor1_x_px=x1, measurement_anchor1_y_px=y1,
                   measurement_anchor2_x_px=x2, measurement_anchor2_y_px=y2)


def _shifted_plane(plane: np.ndarray, shape: tuple[int, int], dx: int, dy: int) -> np.ndarray:
    """``plane`` (old grid) on a grid of ``shape`` whose (0, 0) is old pixel (dx, dy); outside the old plane is False."""
    out = np.zeros(shape, dtype=bool)
    height, width = plane.shape
    x0, y0 = max(dx, 0), max(dy, 0)
    x1, y1 = min(dx + shape[1], width), min(dy + shape[0], height)
    if x1 > x0 and y1 > y0:
        out[y0 - dy : y1 - dy, x0 - dx : x1 - dx] = plane[y0:y1, x0:x1]
    return out


def _moved_masks(
    changes: tuple[MaskChange, ...], old_shape: tuple[int, int], new_shape: tuple[int, int], dx: int, dy: int, stages: StageProgress
) -> tuple[tuple[MaskChange, ...], list[str]]:
    """Every mask change on the new grid, same frame, scope and order. One of another size than the old grid (it never fitted this
    dataset) is left out, logged and noted: the backup of the session keeps it."""
    moved: list[MaskChange] = []
    foreign = 0
    total = max(len(changes), 1)
    for index, change in enumerate(changes):
        stages("masks", index / total, f"Mask {index + 1} of {len(changes)}")
        if tuple(change.shape) != tuple(old_shape):
            foreign += 1
            continue
        plane = _shifted_plane(change.plane_uncached(), new_shape, dx, dy)
        moved.append(MaskChange(change.frame, change.scope, plane, whole_cube=change.whole_cube))
    notes = []
    if foreign:
        logger.warning("%d mask change(s) of another image size were left out of the moved session", foreign)
        notes.append(f"{foreign} mask(s) of another image size did not fit this dataset and were left out.")
    return tuple(moved), notes


def _moved_pointers(state: MaskPointersState, shape: tuple[int, int], dx: int, dy: int) -> tuple[MaskPointersState, int]:
    """The pointers on the new grid; one whose object lies outside it is left out and counted. Ids and the scan's info are kept."""
    height, width = shape
    kept: list[MaskPointer] = []
    dropped = 0
    for pointer in state.records:
        event = pointer.event
        centroid = (float(event.centroid_xy[0]) - dx, float(event.centroid_xy[1]) - dy)
        if event.contour is not None:
            contour = _moved_contour(event.contour, shape, dx, dy)
            if contour is None:
                dropped += 1
                continue
            bbox = (contour.x0, contour.y0, contour.x0 + contour.mask.shape[1], contour.y0 + contour.mask.shape[0])
            kept.append(replace(pointer, event=replace(event, centroid_xy=centroid, bbox_xyxy=bbox, contour=contour,
                                                       area_px=contour.area_px)))
            continue
        x0, y0, x1, y1 = event.bbox_xyxy
        bx0, by0 = max(int(x0) - dx, 0), max(int(y0) - dy, 0)
        bx1, by1 = min(int(x1) - dx, width), min(int(y1) - dy, height)
        if bx1 <= bx0 or by1 <= by0:
            dropped += 1
            continue
        kept.append(replace(pointer, event=replace(event, centroid_xy=centroid, bbox_xyxy=(bx0, by0, bx1, by1))))
    return MaskPointersState(info=state.info, records=tuple(kept)), dropped


def _moved_contour(contour: ContourMask, shape: tuple[int, int], dx: int, dy: int) -> ContourMask | None:
    """The contour's box shifted and cut to the new grid; ``None`` if nothing of it remains."""
    if contour.mask.size == 0:
        return None
    height, width = shape
    box_h, box_w = contour.mask.shape
    x0, y0 = contour.x0 - dx, contour.y0 - dy
    cx0, cy0 = max(x0, 0), max(y0, 0)
    cx1, cy1 = min(x0 + box_w, width), min(y0 + box_h, height)
    if cx1 <= cx0 or cy1 <= cy0:
        return None
    cut = contour.mask[cy0 - y0 : cy1 - y0, cx0 - x0 : cx1 - x0]
    rows, cols = np.flatnonzero(cut.any(axis=1)), np.flatnonzero(cut.any(axis=0))
    if rows.size == 0:
        return None
    r0, r1, c0, c1 = int(rows[0]), int(rows[-1]) + 1, int(cols[0]), int(cols[-1]) + 1
    return ContourMask(x0=cx0 + c0, y0=cy0 + r0, mask=cut[r0:r1, c0:c1].copy())
