"""The chromatic fits, landmarks and search area re-expressed for another processed space: pure, Qt-free.

``change`` is the map from the old processed space to the new one (`geometry.transform.combined_geometry_affine_xy`), the same map
the ROIs move by. Two callers: `ChromaticModule.follow_geometry` (a rotation, flip or crop edit in this session) and the session-parts
import (`storage/session_parts.py`, another session's correction placed on this session's pixels). Exact algebra: nothing is resampled
or refitted.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from .model import ChromaticLandmarkObservation, ChromaticTransformModel, GridBoundsDefinition


def as_3x3(change_xy: np.ndarray) -> np.ndarray:
    """A 2x3 affine as the 3x3 matrix with ``[0, 0, 1]`` as its last row."""
    return np.vstack([np.asarray(change_xy, dtype=np.float64)[:2, :3], [0.0, 0.0, 1.0]])


def conjugated_model(model: ChromaticTransformModel, g: np.ndarray, g_inverse: np.ndarray) -> ChromaticTransformModel:
    """A fit ``A`` (reference-wavelength pixel -> wavelength pixel) as ``G A G^-1``: the same physical map, written in the new pixel
    coordinates. ``global_shift_*`` stay the matrix's translation, as `refit` writes them. ``g`` is 3x3 (`as_3x3`)."""
    a = as_3x3(np.asarray(model.affine_matrix, dtype=np.float64))
    matrix = (g @ a @ g_inverse)[:2, :3]
    return replace(
        model, affine_matrix=[[float(v) for v in row] for row in matrix],
        global_shift_x_px=float(matrix[0, 2]), global_shift_y_px=float(matrix[1, 2]),
    )


def moved_landmark(mark: ChromaticLandmarkObservation, g: np.ndarray) -> ChromaticLandmarkObservation:
    """A landmark moved like a point."""
    x, y = g[:2, :2] @ (float(mark.x_px), float(mark.y_px)) + g[:2, 2]
    return replace(mark, x_px=float(x), y_px=float(y))


def grid_following(grid: GridBoundsDefinition, change: np.ndarray, processed_shape: tuple[int, int]) -> GridBoundsDefinition:
    """The chromatic search area after a rotation / flip / crop: same size, centre pixel carried by ``change`` (3x3, old -> new processed
    pixel), kept inside the new image (height, width). Unchanged while it is off (the automatic full-image extent has no position)."""
    if not grid.enabled:
        return replace(grid)
    height, width = int(processed_shape[0]), int(processed_shape[1])
    centre = change[:2, :2] @ (grid.x + (grid.width - 1) / 2.0, grid.y + (grid.height - 1) / 2.0) + change[:2, 2]
    new_width, new_height = min(int(grid.width), width), min(int(grid.height), height)
    x = max(0, min(int(round(centre[0] - (new_width - 1) / 2.0)), width - new_width))
    y = max(0, min(int(round(centre[1] - (new_height - 1) / 2.0)), height - new_height))
    return GridBoundsDefinition(x=x, y=y, width=new_width, height=new_height, enabled=True)
