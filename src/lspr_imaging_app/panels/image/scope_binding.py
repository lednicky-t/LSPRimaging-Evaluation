"""Connects the two Scope choices (`image_tools/scope_choice.py`) to what is on screen: what the frame / cube has of its own, and
how a click on the other button converts it (2026-12-04)."""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QObject

from ...dataset import DatasetModule
from ...image_tools import MaskModule, MaskScopeModule
from ...image_tools.corrections.module import CorrectionsModule  # the transforms (chromatic + position correction)
from ...image_tools.mask_scope import MaskScope
from ...roi import RoiToolbox
from ...roi.scope import SCOPE_INDIVIDUAL, SCOPE_PERSISTENT, RoiScopeModule
from ...selection import SelectionModule


def bind_scope_toggles(panel) -> None:
    """Both bindings of an `ImagePanel`, living as long as it does."""
    status = panel.tool_status_changed.emit
    MaskScopeBinding(panel._mask_scope, panel._mask, panel._transforms, panel._dataset, panel._selection, status, panel)
    RoiScopeBinding(panel._roi_scope, panel._roi_toolbox, panel._dataset, panel._selection, status, panel)


class MaskScopeBinding(QObject):
    """The Mask's: by frame. A frame has an individual mask of its own, or a persistent mask starts at it, or neither."""

    def __init__(
        self, scope: MaskScopeModule, mask: MaskModule, chromatic: CorrectionsModule, dataset: DatasetModule,
        selection: SelectionModule, status: Callable[[str], None], parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._scope = scope
        self._mask = mask
        self._chromatic = chromatic
        self._dataset = dataset
        self._selection = selection
        self._status = status
        for signal in (selection.cube_changed, selection.wavelength_changed, mask.mask_changed, dataset.dataset_loaded, dataset.dataset_cleared):
            signal.connect(self._refresh)
        scope.bind(self._own, self._convert)

    def _refresh(self, *_args: object) -> None:
        self._scope.refresh()

    def _frame(self) -> tuple[int, float] | None:
        if not self._dataset.spectral_cubes():
            return None
        return int(self._selection.current_cube()), float(self._selection.current_wavelength())

    def _own(self, frame: tuple[int, float] | None) -> MaskScope | None:
        frame = self._frame() if frame is None else frame
        own = None if frame is None else self._mask.own_scope(frame)
        return None if own is None else MaskScope(own)

    def _convert(self, target: MaskScope) -> bool:
        frame = self._frame()
        if frame is None:
            return False
        where = f"Cube {frame[0]}, {frame[1]:g} nm"
        try:
            if target is MaskScope.PERSISTENT:
                replaced = self._mask.make_mask_persistent(frame)
                note = "; it replaced the persistent mask that started here" if replaced else ""
                self._status(f"{where}: the mask is now persistent from this frame on{note} (Ctrl+Z undoes).")
            else:
                change = self._mask.persistent_change_starting_at(frame)
                if change is None:
                    return False
                # A persistent mask of an older session starts at its cube's first frame but may be drawn at another one.
                pixels = None if change.frame == frame else self._chromatic.warp_mask_between(change.mask, change.frame, frame)
                self._mask.make_mask_individual(frame, pixels)
                self._status(
                    f"{where}: the mask is now individual (this frame only); the frames after it go back to the persistent mask "
                    "before it, if any (Ctrl+Z undoes)."
                )
        except ValueError as exc:
            self._status(f"Mask scope: {exc}")
            return False
        return True


class RoiScopeBinding(QObject):
    """The ROIs': by cube, all ROIs together. A cube is a persistent or an individual layout point, or neither; the first cube
    holds the start layout and is always persistent."""

    def __init__(
        self, scope: RoiScopeModule, toolbox: RoiToolbox, dataset: DatasetModule, selection: SelectionModule,
        status: Callable[[str], None], parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._scope = scope
        self._toolbox = toolbox
        self._dataset = dataset
        self._selection = selection
        self._status = status
        for signal in (selection.cube_changed, toolbox.geometry_changed, dataset.dataset_loaded, dataset.dataset_cleared):
            signal.connect(self._refresh)
        scope.bind(self._own, self._convert)

    def _refresh(self, *_args: object) -> None:
        self._scope.refresh()

    def _own(self, cube: int | None) -> str | None:
        cubes = self._dataset.spectral_cubes()
        if not cubes or not self._toolbox.rois():
            return None
        cube = int(self._selection.current_cube()) if cube is None else int(cube)
        return SCOPE_PERSISTENT if cube <= int(cubes[0]) else self._toolbox.layout_point_kind(cube)

    def _convert(self, target: str) -> bool:
        cube = int(self._selection.current_cube())
        cubes = self._dataset.spectral_cubes()
        if cubes and cube <= int(cubes[0]):
            self._status(f"Cube {cube} is the first cube: it holds the start layout, so it stays Persistent.")
            return False
        if target == SCOPE_INDIVIDUAL:
            self._toolbox.make_layout_point_individual(cube)
            self._status(
                f"Cube {cube}: the ROI layout change is now individual (this cube only); the cubes after it go back to the layout "
                "before (Ctrl+Z undoes)."
            )
        else:
            self._toolbox.make_layout_point_persistent(cube)
            self._status(f"Cube {cube}: the ROI layout change is now persistent; it carries on to the cubes after it (Ctrl+Z undoes).")
        return True
