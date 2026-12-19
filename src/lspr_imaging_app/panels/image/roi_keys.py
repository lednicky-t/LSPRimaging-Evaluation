"""Arrow keys on the Image view's ROIs tab, with no tool armed (2026-12-19, maintainer request).

- **Arrow**: select the ROI nearest to the selection in that direction (`roi/neighbour.py`; it replaces the selection, so it goes through
  `SelectionModule.set_roi_selection` like every selection change: a locked selection refuses). Reference ROIs and the ROIs the Show filter hides are
  not candidates; ignored ones are (they are still on the image).
- **Ctrl + arrow**: move the whole selection by one pixel of the image on screen, on every wavelength, in the Scope the ROIs tab has (Persistent from
  this cube on / Individual: the same edit as dragging, `RoiEditTarget`). A held key is one undo step (a run of nudges within 1.5 s with the same
  ROIs, scope and cube: the Rotate tool's way). A pixel map moves by whole pixels (`RoiToolbox._at_position`).

Which key does what is `shortcuts.py` ("roi.step_selection", "roi.nudge"); this file only turns them into commands. The panel owns no ROI state.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
from PyQt6.QtCore import Qt

from ...domain.roi_links import is_reference
from ...domain.roi_model import SCOPE_PERSISTENT
from ...domain.roi_shapes import MaskShape, whole_pixels
from ...roi import RoiToolbox
from ...roi.neighbour import DIRECTIONS, nearest_in_direction
from ...roi.scope import RoiEditTarget
from ...selection import SelectionModule
from ...shortcuts import key_matches
from ...undo import undo_manager

_NUDGE_MERGE_WINDOW_S = 1.5
_ARROWS = {int(Qt.Key.Key_Left): "left", int(Qt.Key.Key_Right): "right", int(Qt.Key.Key_Up): "up", int(Qt.Key.Key_Down): "down"}


class RoiKeys:
    def __init__(
        self,
        roi_toolbox: RoiToolbox,
        selection: SelectionModule,
        *,
        frame: Callable[[], tuple[int, float]],
        view_centers: Callable[[tuple[int, float]], np.ndarray],
        display_linear: Callable[[], np.ndarray],
        edit_target: RoiEditTarget | None,
        notify: Callable[[str], None],
    ) -> None:
        """``frame()``: (cube, wavelength) on screen. ``view_centers(frame)``: where every ROI of that cube is on the canvas, an (N, 2) array in
        ``roi_toolbox.rois_at(cube)`` order. ``display_linear()``: the 2x2 linear part of the shown frame's affine (view -> stored directions).
        ``edit_target``: where an edit lands (scope + cube; None = the base geometry). ``notify(text)``: the status bar."""
        self._toolbox = roi_toolbox
        self._selection = selection
        self._frame = frame
        self._view_centers = view_centers
        self._display_linear = display_linear
        self._edit_target = edit_target
        self._notify = notify
        self._run: tuple[tuple, object] | None = None  # (what the last nudge moved, the undo merge key of that run of nudges)

    def handle_key(self, key: int, modifiers: Qt.KeyboardModifier) -> bool:
        """True when the key was used. The caller only asks while the ROI gestures are on (ROIs tab, no tool)."""
        name = _ARROWS.get(int(key))
        if name is None:
            return False
        if key_matches(key, modifiers, "roi.nudge"):
            return self._nudge(DIRECTIONS[name])
        if key_matches(key, modifiers, "roi.step_selection"):
            return self._step_selection(DIRECTIONS[name])
        return False

    # -- selection ------------------------------------------------------------------------------------------------------------

    def _step_selection(self, direction: tuple[float, float]) -> bool:
        selected = set(self._selection.selected_roi_ids())
        if not selected:
            return False  # nothing to start from: the key is not ours
        frame = self._frame()
        rois = self._toolbox.rois_at(frame[0])
        if not rois:
            return False
        hidden = self._selection.hidden_roi_ids()
        centers = self._view_centers(frame)
        points = {
            roi.area_roi_id: (float(centers[index, 0]), float(centers[index, 1]))
            for index, roi in enumerate(rois)
            if roi.area_roi_id in selected or not (is_reference(roi) or roi.area_roi_id in hidden)
        }
        target = nearest_in_direction(points, selected, direction)
        if target is None:
            self._notify("No ROI further that way.")
            return True
        self._selection.set_roi_selection({target})
        return True

    # -- move -----------------------------------------------------------------------------------------------------------------

    def _nudge(self, direction: tuple[float, float]) -> bool:
        selected = sorted(self._selection.selected_roi_ids())
        if not selected:
            return False
        try:
            kwargs = {} if self._edit_target is None else self._edit_target.kwargs()
            refusal = self._toolbox.edit_refusal(kwargs.get("cube"), kwargs.get("scope", SCOPE_PERSISTENT))
            if refusal is not None:
                raise ValueError(refusal)
            linear = np.asarray(self._display_linear(), dtype=np.float64)[:2, :2]
            step = np.linalg.inv(linear) @ np.array(direction)  # one pixel on screen, as a step of the stored centres
        except (ValueError, np.linalg.LinAlgError) as exc:
            self._notify(str(exc) if isinstance(exc, ValueError) else "The image correction cannot be inverted: ROIs cannot be moved by key.")
            return True
        cube = kwargs.get("cube", self._frame()[0])
        shapes = {roi.area_roi_id: roi.shape for roi in self._toolbox.rois_at(cube)}
        maps = [i for i in selected if isinstance(shapes.get(i), MaskShape)]
        free = [i for i in selected if i not in set(maps)]
        map_step = [float(whole_pixels(v)) for v in step]
        identity = (tuple(selected), kwargs.get("scope"), kwargs.get("cube"))
        if self._run is None or self._run[0] != identity:
            self._run = (identity, object())  # another selection, scope or cube: not the same run of nudges
        undo_manager.begin_batch("Move ROIs", merge_key=self._run[1], merge_window_s=_NUDGE_MERGE_WINDOW_S)
        try:
            if free:
                self._toolbox.translate_rois(free, float(step[0]), float(step[1]), **kwargs)
            if maps and any(map_step):
                self._toolbox.translate_rois(maps, map_step[0], map_step[1], **kwargs)
        except ValueError as exc:  # e.g. a pixel map asked to move less than half a pixel: nothing moved
            self._notify(str(exc))
        finally:
            undo_manager.end_batch()
        return True
