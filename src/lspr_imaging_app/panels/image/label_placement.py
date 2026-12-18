"""Where a label sits around the ROI it belongs to (its circle, or the box of a rectangle or mask): one of nine places, the cells of a 3 x 3 grid.

The middle cell centres the label on the circle; the eight around it put the label just *outside* the circle
(above, below, left, right, or off one of the four corners). Shared by the ROI labels (`roi_label_overlay.py`) and
the group labels (`group_label_overlay.py`); picked with `label_placement_picker.py`.

Pure geometry, no Qt: `placement_origin` works on plain floats, so the ROI labels can place hundreds of labels per
repaint without creating a Qt object for each. Screen pixels, y down ("top" is the top of the screen).
"""

from __future__ import annotations

import math

# Reading order of the 3 x 3 grid: the picker lays its cells out in this order, left to right, top to bottom.
PLACEMENTS = (
    "top-left", "top", "top-right",
    "left", "center", "right",
    "bottom-left", "bottom", "bottom-right",
)
DEFAULT_ROI_PLACEMENT = "right"  # where the ROI labels have always been drawn
DEFAULT_GROUP_PLACEMENT = "top"

# Per placement: (column, row), each -1 (left / top), 0 (middle) or +1 (right / bottom).
_CELL = {name: (index % 3 - 1, index // 3 - 1) for index, name in enumerate(PLACEMENTS)}


def placement_origin(
    anchor_x: float,
    anchor_y: float,
    half_width: float,
    half_height: float,
    box: bool,
    placement: str,
    width: float,
    height: float,
    gap: float,
) -> tuple[float, float]:
    """The top-left corner of a ``width`` x ``height`` label placed at ``placement`` of the ROI around ``(anchor_x, anchor_y)``.

    The ROI is given by its outline (`roi_shapes.label_outline`): ``half_width`` x ``half_height`` about the anchor, a circle (``box``
    false; both halves its radius) or a box (a rectangle's or a mask's bounding box). The middle cell centres the label on the anchor. A
    side cell (top, bottom, left, right) leaves ``gap`` between the outline and the label and centres the label across the other axis.
    A corner cell puts the label's nearest corner just off the outline's corner: a circle's 45-degree point, a box's own corner, ``gap``
    beyond it, so the label never overlaps the ROI. For a circle this is what it always was; a box was a circle of its half diagonal
    until 2026-12-18 (far too wide beside a long, narrow rectangle)."""
    try:
        column, row = _CELL[placement]
    except KeyError:
        raise ValueError(f"placement must be one of {PLACEMENTS}, got {placement!r}") from None
    reach_x, reach_y = half_width + gap, half_height + gap
    if column and row:
        if box:  # off the box's corner, ``gap`` away along the diagonal
            reach_x, reach_y = half_width + gap / math.sqrt(2.0), half_height + gap / math.sqrt(2.0)
        else:  # the same distance from the centre, along the diagonal
            reach_x, reach_y = reach_x / math.sqrt(2.0), reach_y / math.sqrt(2.0)
    if column < 0:
        left = anchor_x - reach_x - width
    elif column > 0:
        left = anchor_x + reach_x
    else:
        left = anchor_x - width / 2.0
    if row < 0:
        top = anchor_y - reach_y - height
    elif row > 0:
        top = anchor_y + reach_y
    else:
        top = anchor_y - height / 2.0
    return left, top
