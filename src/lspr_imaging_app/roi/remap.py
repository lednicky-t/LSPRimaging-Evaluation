"""One ROI's stored geometry carried through a point map of processed space (a rotation, flip or crop edit, or another session's
geometry): pure, Qt-free, the input never changed.

Two callers share it, so the rule is written once: `RoiToolbox.remap_all` (a geometry edit in this session, `roi_geometry_sync.py`)
and the session-parts import (`storage/session_parts.py`, another session's ROIs placed on the same camera pixels).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import NamedTuple

from ..domain.roi_model import AreaRoi, RoiMask, RoiTimeline
from ..domain.roi_shapes import MaskShape, Rectangle, Shape, remap_rectangle

logger = logging.getLogger(__name__)

PointMap = Callable[[float, float], tuple[float, float]]
MaskMap = Callable[[RoiMask], RoiMask | None]


class RemappedGeometry(NamedTuple):
    """Everything of a ROI that lives in processed space, after the map."""

    center_x: float
    center_y: float
    per_wavelength: dict[tuple[int, float], tuple[float, float]] | None
    shape: Shape
    timeline: RoiTimeline | None


def remap_roi_shape(roi: AreaRoi, remap_point: PointMap, remap_mask: MaskMap) -> tuple[Shape, bool]:
    """One ROI's shape through the map. Returns `(new_shape, lost)`: a circle is unchanged (only its centre moves; this pipeline never
    scales), a rectangle keeps its size and gets the angle its own x axis now points in (`roi_shapes.remap_rectangle`), a mask is
    re-warped by `remap_mask`. `lost` is True only when a mask warped to zero area: `new_shape` is then the *old* shape, deliberately
    unchanged (an empty mask would read as "nothing here", not "this needs attention"), and the caller reports it."""
    shape = roi.shape
    if isinstance(shape, Rectangle):
        return remap_rectangle(shape, roi.center_x, roi.center_y, remap_point), False
    if isinstance(shape, MaskShape):
        remapped = remap_mask(shape.mask)
        if remapped is None:
            logger.warning("ROI %d's mask warped to zero area - left at its old pixels.", roi.area_roi_id)
            return shape, True
        return MaskShape(remapped), False
    return shape, False


def remap_roi_geometry(roi: AreaRoi, remap_point: PointMap, remap_mask: MaskMap) -> tuple[RemappedGeometry, bool]:
    """The ROI's centre, per-wavelength nudges (stored in the same processed space as the centre), shape and geometry timeline after
    the map, and whether a mask shape was lost (`remap_roi_shape`)."""
    center_x, center_y = remap_point(roi.center_x, roi.center_y)
    per_wavelength = None if roi.per_wavelength is None else {key: remap_point(*value) for key, value in roi.per_wavelength.items()}
    timeline = roi.timeline.mapped(remap_point) if roi.timeline else None
    shape, lost = remap_roi_shape(roi, remap_point, remap_mask)
    return RemappedGeometry(center_x, center_y, per_wavelength, shape, timeline), lost
