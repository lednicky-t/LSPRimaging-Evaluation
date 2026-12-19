"""Gives the selection the way to find the ROIs the ROI table's Show filter hides (2026-12-19; the rule is `roi/view_filter.py`, the state `SelectionModule`).

One function so a test can wire exactly what the app wires. The ROIs are asked on the cube on screen: a ROI whose geometry changes along the cube timeline (`RoiToolbox.rois_at`)
can have a different shape there.
"""

from __future__ import annotations

from collections.abc import Collection

from ..roi import RoiToolbox
from ..roi.view_filter import hidden_roi_ids
from ..selection.module import SelectionModule


def connect_hidden_roi_resolver(roi_toolbox: RoiToolbox, selection: SelectionModule) -> None:
    def resolve(types: Collection[str]) -> frozenset[int]:
        return hidden_roi_ids(roi_toolbox.rois_at(selection.current_cube()), roi_toolbox.detection_settings().default_border(), types)

    selection.set_hidden_roi_resolver(resolve)
