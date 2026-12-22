"""Turn a found stripe array (`stripe_finder.StripeResult`) into new ROIs and a recipe (pure: no Qt, no undo; `RoiToolbox.place_stripe_array` stores the result).

Every (stripe, column) cell becomes a rim-less sample rectangle, every (gap, column) cell a reference rectangle; each sample is linked to the reference
cells `StripeResult.links` names for it (its neighbouring gaps in the same column, or every cell within the link radius), so a gap rectangle is **one**
reference ROI shared by every sample that uses it: it is scanned once, and the pairing pools a sample's references by pixel from stored numbers
(`analysis/reference_pairing.py`).

Numbering: the samples first, in the order the numbering picker says (rows or columns, from a corner, on the image's own rows and columns), then the
reference ROIs in the same order. The recipe is a `RoiArrayGroup` with an empty ``spec`` (as Find* arrays are stored: no session format change); its rows and
columns are the samples' on the image (for vertical stripes the stripes are the columns), its members the samples row by row, then the references.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ..domain.roi_links import ROLE_REFERENCE, ROLE_SAMPLE
from ..domain.roi_model import AreaRoi, RoiArrayGroup
from ..domain.roi_shapes import NO_BORDER, Rectangle
from .array_layout import ArraySpec, numbering_order
from .stripe_finder import StripeResult

__all__ = ["StripePlan", "plan_stripes"]

POSITION_DECIMALS = 1  # as `RoiToolbox` stores centres (the finder's centres are whole or half pixels, so nothing moves)


@dataclass(frozen=True, slots=True)
class StripePlan:
    new_rois: tuple[AreaRoi, ...]
    """Samples, then references, in id order."""
    recipe: RoiArrayGroup
    sample_ids: tuple[int, ...]
    reference_ids: tuple[int, ...]


def plan_stripes(result: StripeResult, numbering: ArraySpec, *, first_id: int, array_id: str, label: str) -> StripePlan:
    """``numbering``: only its ``number_*`` fields are used. Raises ``ValueError`` when the result holds no sample."""
    if result.sample_count == 0:
        raise ValueError("the stripe finder found nothing to make a ROI of.")
    horizontal = result.orientation == "horizontal"
    stripes, columns = result.sample_boxes.shape[:2]
    gaps = result.reference_boxes.shape[0]

    def ids_for(lines: int, start: int) -> np.ndarray:
        """``ids[line, column]`` (line = stripe or gap) in numbering order over the image's rows and columns."""
        rows, cols = (lines, columns) if horizontal else (columns, lines)
        ids = np.zeros((lines, columns), dtype=np.int64)
        for position, node in enumerate(numbering_order(numbering, rows, cols)):
            r, c = divmod(node, cols)
            line, column = (r, c) if horizontal else (c, r)
            ids[line, column] = start + position
        return ids

    sample_ids = ids_for(stripes, first_id)
    reference_ids = ids_for(gaps, first_id + stripes * columns)
    rois: list[AreaRoi] = []
    for stripe in range(stripes):
        for column in range(columns):
            links = tuple(sorted(int(reference_ids[g, c]) for g, c in result.links[stripe][column]))
            rois.append(_rectangle(int(sample_ids[stripe, column]), result.sample_boxes[stripe, column], ROLE_SAMPLE, links, array_id))
    for gap in range(gaps):
        for column in range(columns):
            rois.append(_rectangle(int(reference_ids[gap, column]), result.reference_boxes[gap, column], ROLE_REFERENCE, (), array_id))
    rois.sort(key=lambda roi: roi.area_roi_id)

    def image_order(ids: np.ndarray) -> list[int]:  # row by row on the image
        return [int(i) for i in (ids if horizontal else ids.T).ravel()]

    column_pitch = float(result.columns[1][0] - result.columns[0][0]) if len(result.columns) > 1 else 0.0
    period = result.period_px if math.isfinite(result.period_px) else 0.0
    first = result.sample_boxes[0, 0]
    recipe = RoiArrayGroup(
        array_id=array_id, label=label, rows=stripes if horizontal else columns, cols=columns if horizontal else stripes,
        spacing_x_px=column_pitch if horizontal else period, spacing_y_px=period if horizontal else column_pitch,
        anchor_x_px=float(first[0]), anchor_y_px=float(first[1]), member_area_roi_ids=image_order(sample_ids) + image_order(reference_ids),
    )
    return StripePlan(tuple(rois), recipe, tuple(sorted(image_order(sample_ids))), tuple(sorted(image_order(reference_ids))))


def _rectangle(roi_id: int, box: np.ndarray, role: str, links: tuple[int, ...], array_id: str) -> AreaRoi:
    cx, cy, width, height = (float(v) for v in box)
    return AreaRoi(
        area_roi_id=roi_id, center_x=round(cx, POSITION_DECIMALS), center_y=round(cy, POSITION_DECIMALS), shape=Rectangle(width, height), border=NO_BORDER,
        role=role, reference_roi_ids=links, array_id=array_id, created_by="array",
    )
