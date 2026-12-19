"""The ROI nearest to the selection in one direction (arrow keys on the Image view, 2026-12-19). Pure: no Qt, no toolbox.

"Nearest" is meant for the arrays ROIs usually sit in: from the middle of the selected ROIs, look the way the arrow points, prefer a ROI inside a
45-degree cone around that direction (so a row neighbour wins over a closer one in the next row), and among those take the one with the smallest
`along + 2 * sideways` (a little off the line costs more than a little further along it). Only when the cone is empty does any ROI in front count.
A tie goes to the lower id, so the answer never depends on dict order.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping

_SIDEWAYS_WEIGHT = 2.0
_MIN_AHEAD = 1e-6  # a ROI that is not at least this far in front is not "in that direction"

DIRECTIONS = {"left": (-1.0, 0.0), "right": (1.0, 0.0), "up": (0.0, -1.0), "down": (0.0, 1.0)}  # on screen: row 0 is at the top


def nearest_in_direction(
    centers: Mapping[int, tuple[float, float]], selected: Collection[int], direction: tuple[float, float]
) -> int | None:
    """The id of the ROI to select next, or ``None`` (nothing selected, or nothing lies that way).

    ``centers``: id -> (x, y) of every ROI that may be chosen (the caller leaves out the ones that must not be: references, hidden ones) and of
    the selected ones. ``selected``: the ids now selected (their middle is where the search starts; they are never the answer).
    ``direction``: a unit vector in the same coordinates as `centers` (`DIRECTIONS`)."""
    origins = [centers[i] for i in selected if i in centers]
    if not origins:
        return None
    ox = math.fsum(x for x, _y in origins) / len(origins)
    oy = math.fsum(y for _x, y in origins) / len(origins)
    dx, dy = direction
    best_in_cone: tuple[float, int] | None = None
    best_any: tuple[float, int] | None = None
    for roi_id in sorted(centers):
        if roi_id in selected:
            continue
        x, y = centers[roi_id]
        along = (x - ox) * dx + (y - oy) * dy
        if along <= _MIN_AHEAD:
            continue
        sideways = abs((x - ox) * dy - (y - oy) * dx)
        score = along + _SIDEWAYS_WEIGHT * sideways
        if best_any is None or score < best_any[0]:
            best_any = (score, roi_id)
        if sideways <= along and (best_in_cone is None or score < best_in_cone[0]):
            best_in_cone = (score, roi_id)
    chosen = best_in_cone if best_in_cone is not None else best_any
    return None if chosen is None else chosen[1]
