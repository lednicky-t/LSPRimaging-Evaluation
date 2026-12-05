"""Which other ROIs a scan of selected ROIs also reads: the ones the selected ROIs' edit put out of date (2026-12-04, maintainer's choice).

A ROI's reference ring leaves out the sample pixels of every other ROI, so moving, resizing or adding a ROI changes the numbers of the ROIs
whose ring it can reach, now or where it was before. A scan limited to the selection would leave those behind, still marked out of date.

A cell (cube, ROI) outside the selection is added when all of these hold:

* it is **out of date** (its stored hash is not the current one): nothing current is read again;
* it **had numbers** before this run: a selected scan never fills in ROIs that were never scanned;
* in the same cube, a **selected ROI is out of date** too (its edit is what this is about; an Update with nothing to do for the selection does
  nothing for others either);
* that selected ROI can reach its ring: where it is **now**, or where **any layout the scan file has recorded** puts it (the "moved away"
  case). With background removal that cuts the ROIs out of its estimate, every ROI reaches every ROI.

The reach test only chooses extra work; it never decides a number. A ROI taken too many is read again and gets its correct current numbers; one
missed stays marked out of date (the marks are per ROI, ``scan_store.RoiStaleness``). Since the file's old layouts are looked up by ROI number,
renumbering (a deleted or reordered ROI) can make it take too many or too few.

Pure, no Qt, no files.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable

import numpy as np

from .frame_reduce import EXCLUDE_ALL_SAMPLE_ROIS, NEIGHBOUR_REACH_MARGIN_PX, RoiSet, ring_reach_matrix, ring_reaches
from .scan_fingerprint import layout_is_global
from .scan_jobs import ScanPlan


def _recorded_disc(entry: dict) -> tuple[float, float, float] | None:
    """(x, y, radius) of the disc that holds a ROI's sample region, from one entry of a stored layout (``scan_store.layout_json``); None for a
    reference ROI, which takes no pixels from anyone's ring."""
    if entry.get("role") == "reference":
        return None
    x, y, shape = float(entry["center_x"]), float(entry["center_y"]), entry["shape"]
    if shape["kind"] == "circle":
        return x, y, float(shape["diameter_px"]) / 2.0
    if shape["kind"] == "rectangle":
        return x, y, math.hypot(float(shape["width_px"]), float(shape["height_px"])) / 2.0
    height, width = shape["shape"]  # a mask: the farthest corner of its box
    xs, ys = (shape["x0"], shape["x0"] + width), (shape["y0"], shape["y0"] + height)
    return x, y, max(math.hypot(cx - x, cy - y) for cx in xs for cy in ys)


def recorded_discs(layouts: Iterable[str], roi_ids: Iterable[int]) -> list[tuple[int, float, float, float]]:
    """``(roi_id, x, y, radius)`` of every place the ``roi_ids`` have in the stored layout JSONs, each once."""
    wanted = {int(i) for i in roi_ids}
    found: set[tuple[int, float, float, float]] = set()
    for text in layouts:
        for entry in json.loads(text)["rois"]:
            if int(entry["roi_id"]) in wanted:
                disc = _recorded_disc(entry)
                if disc is not None:
                    found.add((int(entry["roi_id"]), *disc))
    return sorted(found)


def _reach_matrix(rs: RoiSet, discs: list[tuple[int, float, float, float]]) -> np.ndarray:
    """``bool [j, k]``: ROI ``k`` of the layout can reach the ring of ROI ``j``, from where it is now or from a recorded place."""
    near = ring_reach_matrix(rs, np.arange(rs.n))
    if not discs:
        return near
    column = {int(r.area_roi_id): k for k, r in enumerate(rs.rois)}
    kept = [d for d in discs if d[0] in column]
    if not kept:
        return near
    k = np.array([column[d[0]] for d in kept], dtype=np.intp)
    x, y, radius = (np.array([d[i] for d in kept], dtype=np.float64) for i in (1, 2, 3))
    reach, has_ring = ring_reaches(rs)
    distance = np.hypot(rs.cx[:, None] - x[None, :], rs.cy[:, None] - y[None, :])
    from_there = (distance <= reach[:, None] + radius[None, :] + NEIGHBOUR_REACH_MARGIN_PX) & has_ring[:, None]
    for position in range(len(kept)):
        near[:, k[position]] |= from_there[:, position]
    return near


def neighbours_to_rescan(plan: ScanPlan, outdated: np.ndarray, had: np.ndarray, selected: np.ndarray, layouts: Iterable[str]) -> np.ndarray:
    """``bool [cube of plan, roi of plan]``: the cells outside the selection that a selected scan reads too (module docstring).
    ``outdated``: the cells that are not current; ``had``: those that had numbers before this run; ``selected``: ``bool [roi]``."""
    candidates = outdated & had & ~selected[None, :]
    triggers = outdated & selected[None, :]
    extra = np.zeros(outdated.shape, dtype=bool)
    active = np.flatnonzero(candidates.any(axis=1) & triggers.any(axis=1))
    if not active.size:
        return extra
    if layout_is_global(plan.settings):  # the background of a frame depends on where every ROI is
        extra[active] = candidates[active]
        return extra
    if plan.settings.exclusion_mode != EXCLUDE_ALL_SAMPLE_ROIS:  # no ROI takes pixels from another's ring
        return extra
    discs = recorded_discs(layouts, (plan.roi_ids[k] for k in np.flatnonzero(selected)))
    matrices: dict[str, np.ndarray] = {}
    for p in active:
        rs = plan.jobs[p].rois
        near = matrices.get(rs.key)
        if near is None:
            near = matrices[rs.key] = _reach_matrix(rs, discs)
        extra[p] = candidates[p] & near[:, triggers[p]].any(axis=1)
    return extra
