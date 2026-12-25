"""Moving the processed-space parts of a session through a 2x3 map (old processed pixel -> new processed pixel): pure and Qt-free.

Shared by the session-parts import (`session_parts.py`: another session's parts placed on this one's pixels, or this session following a
new rotation / flip / crop) and the session move to another window of the dataset's stored planes (`session_grid.py`). The algebra is the
live app's (`RoiGeometrySync`, `ChromaticModule.follow_geometry`, `CorrectionsModule.follow_geometry`): ROIs move like points (a pixel-map
shape is re-warped), a chromatic fit ``A`` becomes ``G A G^-1``, the position table follows (`PositionTable.following_geometry`). Exact,
nothing is resampled or refitted.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import replace

import numpy as np

from ..domain.roi_model import AreaRoi, RoiArrayGroup
from ..image_tools.chromatic.geometry_follow import as_3x3, conjugated_model, grid_following, moved_landmark
from ..image_tools.corrections.position_table import PositionTable
from ..image_tools.geometry.model import CropDefinition, GeometrySettings
from ..roi.rasterize import remap_roi_mask_by
from ..roi.remap import remap_roi_geometry
from .session import SessionState

logger = logging.getLogger(__name__)

IDENTITY_2X3 = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
IDENTITY_2X3.setflags(write=False)
_IDENTITY_TOLERANCE = 1e-9


def effective_geometry(geometry: GeometrySettings) -> GeometrySettings:
    """The geometry the processed image follows: with the image tools off, processed = raw."""
    if geometry.image_tools_enabled:
        return geometry
    return replace(geometry, rotation_angle_deg=0.0, flip_horizontal=False, flip_vertical=False, crop=CropDefinition())


def is_identity(matrix: np.ndarray) -> bool:
    return bool(np.allclose(np.asarray(matrix, dtype=np.float64)[:2, :3], IDENTITY_2X3, atol=_IDENTITY_TOLERANCE))


def point_map(matrix: np.ndarray) -> Callable[[float, float], tuple[float, float]]:
    m = np.asarray(matrix, dtype=np.float64)

    def remap(x: float, y: float) -> tuple[float, float]:
        out = m @ np.array([float(x), float(y), 1.0])
        return float(out[0]), float(out[1])

    return remap


def mapped_rois(
    rois: Iterable[AreaRoi], arrays: Iterable[RoiArrayGroup], matrix: np.ndarray
) -> tuple[tuple[AreaRoi, ...], tuple[RoiArrayGroup, ...], int]:
    """New ROI and array objects moved by ``matrix`` (2x3, processed -> processed), and how many mask shapes could not be moved."""
    remap_point = point_map(matrix)
    lost = 0
    moved: list[AreaRoi] = []
    for roi in rois:
        geometry, roi_lost = remap_roi_geometry(roi, remap_point, lambda mask: remap_roi_mask_by(mask, matrix))
        lost += int(roi_lost)
        moved.append(replace(roi, center_x=geometry.center_x, center_y=geometry.center_y, per_wavelength=geometry.per_wavelength,
                             shape=geometry.shape, timeline=geometry.timeline))
    moved_arrays = []
    for array in arrays:
        x, y = remap_point(array.anchor_x_px, array.anchor_y_px)
        moved_arrays.append(replace(array, anchor_x_px=x, anchor_y_px=y, member_area_roi_ids=list(array.member_area_roi_ids),
                                    spec=dict(array.spec)))
    return tuple(moved), tuple(moved_arrays), lost


def followed_chromatic(state: SessionState, current: SessionState, follow: np.ndarray, processed_shape: tuple[int, int]) -> SessionState:
    """``state`` with ``current``'s chromatic correction (fits, landmarks, search area) moved by ``follow``
    (`ChromaticModule.follow_geometry`'s algebra); ``processed_shape`` (height, width) is the new image the search area is kept inside."""
    g = as_3x3(follow)
    g_inverse = np.linalg.inv(g)
    settings = replace(current.chromatic_settings,
                       chromatic_grid_bounds=grid_following(current.chromatic_settings.chromatic_grid_bounds, g, processed_shape))
    models = current.chromatic_models.mapped(lambda model: conjugated_model(model, g, g_inverse)) if current.chromatic_models else current.chromatic_models
    landmarks = tuple(moved_landmark(mark, g) for mark in current.chromatic_landmarks)
    return replace(state, chromatic_settings=settings, chromatic_models=models, chromatic_landmarks=landmarks)


def moved_position_block(block: dict | None, matrix: np.ndarray, processed_shape: tuple[int, int]) -> tuple[dict | None, str | None]:
    """A position-correction block (`CorrectionsModule.state`) through ``matrix``, and a note when its table could not be read (it is then
    kept unchanged, as the session carry does: the loader refuses it the same way it would have before)."""
    if not block:
        return (None if block is None else dict(block)), None
    moved = dict(block)
    if moved.get("table") is None or is_identity(matrix):
        return moved, None
    try:
        table = PositionTable.from_json(moved["table"])
    except (KeyError, TypeError, ValueError):
        logger.warning("A position correction could not be read; it is kept unchanged", exc_info=True)
        return moved, "A position correction table could not be read and was kept unchanged."
    moved["table"] = table.following_geometry(np.asarray(matrix, dtype=np.float64), processed_shape).to_json()
    return moved, None
