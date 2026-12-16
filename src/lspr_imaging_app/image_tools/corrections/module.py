"""``CorrectionsModule``: every frame's spatial transform, chromatic correction and position correction together (2026-12-06).

**The public surface for transforms** (replaces calling ``ChromaticModule.affine_for`` / ``affine_between`` / ``warp_mask*`` from outside; the
chromatic module keeps its landmarks, fits and its own switch). Same method names and meanings, so a caller only swaps the object:

- ``affine_for(frame)``: **ROIs**. ``T(c, l) = P(c) o C(l)``: the chromatic matrix of the wavelength first (reference wavelength -> l), then the
  cube's position matrix (position reference cube -> cube c). Both are "reference pixel -> frame pixel", processed image space. ``P`` is the
  identity while the position correction is off or the cube has no entry.
- ``affine_between(a, b)``, ``affine_between_memo()``, ``warp_mask(...)``, ``warp_mask_between(...)``: **masks**. They follow the chromatic
  correction exactly and the position only by its whole-pixel part (`PositionTable.mask_offset`; maintainer decision 2026-12-06: per-frame mask
  warps took 12 GB on 444 cubes). Every caller of ``affine_between`` warps a mask; nothing else uses it.

``transform_changed`` is emitted after the chromatic models or switch changed (re-emitted from ``chromatic_model_changed``) and after the
position table or its switch changed. A display that draws by these transforms listens to it.

**The chromatic correction's cube stays still** (2026-12-16, maintainer decision D1(a), `docs/corrections_tab_audit_2026-12-16.md`): when a
chromatic Run fits on another cube, the position table is re-based on it (`PositionTable.rebased`) in the Run's own undo step.

The position correction is **optional** and off by default: the user turns it on after a position check (and its "Estimate effect"). Its table
is saved in the session (schema 1.22).
"""

from __future__ import annotations

import logging
from collections.abc import Callable

import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal

from ...diagnostics import instrumented
from ...undo import FunctionCommand, undo_manager
from ..chromatic import affine, warp
from ..chromatic.module import ChromaticModule
from .position_table import PositionTable

Frame = tuple[int, float]
logger = logging.getLogger(__name__)


def _translation(dx: float, dy: float) -> np.ndarray:
    return np.array([[1.0, 0.0, float(dx)], [0.0, 1.0, float(dy)]])


class CorrectionsModule(QObject):
    transform_changed = pyqtSignal(str)
    """A transform may have changed: "chromatic" (models or switch), "position" (table) or "position_toggled"."""

    def __init__(self, chromatic: ChromaticModule, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._chromatic = chromatic
        self._table: PositionTable | None = None
        self._enabled = False
        self._matrices: dict[int, np.ndarray | None] = {}  # cube -> P of the current table (cleared with the table)
        chromatic.chromatic_model_changed.connect(self._on_chromatic_changed)

    def _on_chromatic_changed(self, change: object) -> None:
        """Re-emit as "chromatic"; after a new chromatic fit (``refit``, the Run) re-base the position table on the fit's cube (D1(a)).
        The re-base is pushed while the Run's undo batch is open, so it is part of that step; not while undo / redo replays (the step's
        own commands put the table back)."""
        if getattr(change, "reason", "") == "refit" and self._table is not None and not undo_manager.replaying and self._chromatic.has_fitted_models:
            base = int(self._chromatic.settings().reference_spectral_cube_index)
            if base != self._table.base_cube:
                self.set_position_table(self._table.rebased(base))
        self.transform_changed.emit("chromatic")

    # -- state ----------------------------------------------------------------------------------------------------------------------

    def chromatic(self) -> ChromaticModule:
        return self._chromatic

    def position_table(self) -> PositionTable | None:
        return self._table

    def position_enabled(self) -> bool:
        """The user's switch (also when there is no table: then nothing is applied)."""
        return self._enabled

    def position_active(self) -> bool:
        """The position correction is applied now: switched on and a table there."""
        return self._enabled and self._table is not None

    # -- transforms -----------------------------------------------------------------------------------------------------------------

    def _position(self, cube: int) -> np.ndarray | None:
        if not self.position_active():
            return None
        cube = int(cube)
        if cube not in self._matrices:
            self._matrices[cube] = self._table.matrix(cube)
        return self._matrices[cube]

    def affine_for(self, frame: Frame) -> np.ndarray:
        """The ROI transform of ``frame`` (``P(c) o C(l)``); the chromatic matrix alone while the position correction is off."""
        c = self._chromatic.affine_for(frame)
        p = self._position(frame[0])
        return c if p is None else affine.compose_affine_matrices(p, c)

    def mask_affine_for(self, frame: Frame) -> np.ndarray:
        """The mask transform of ``frame``: the chromatic matrix, then the cube's whole-pixel position offset."""
        c = self._chromatic.affine_for(frame)
        if not self.position_active():
            return c
        dx, dy = self._table.mask_offset(frame[0])
        return c if dx == 0 and dy == 0 else affine.compose_affine_matrices(_translation(dx, dy), c)

    def warp_mask(self, mask: np.ndarray, frame: Frame) -> np.ndarray:
        return warp.warp_boolean_mask_affine(mask, self.mask_affine_for(frame))

    def affine_between(self, from_key: Frame, to_key: Frame) -> np.ndarray:
        """The matrix taking a mask authored in ``from_key`` into ``to_key`` (`ChromaticModule.affine_between` with the mask transforms)."""
        if from_key == to_key:
            return affine.identity_affine_matrix()
        return affine.compose_affine_matrices(self.mask_affine_for(to_key), affine.invert_affine_matrix(self.mask_affine_for(from_key)))

    def affine_between_memo(self) -> Callable[[Frame, Frame], np.ndarray]:
        """Same numbers as `affine_between`, for one synchronous loop over many frames (see `ChromaticModule.affine_between_memo`). Throw it away after
        the loop: it does not notice a change. The arrays are shared and read-only."""
        inverses: dict[Frame, np.ndarray] = {}
        composed: dict[tuple[Frame, bytes], np.ndarray] = {}

        def between(from_key: Frame, to_key: Frame) -> np.ndarray:
            if from_key == to_key:
                return affine.identity_affine_matrix()
            to_matrix = self.mask_affine_for(to_key)
            memo_key = (from_key, np.ascontiguousarray(to_matrix, dtype=np.float64).tobytes())
            result = composed.get(memo_key)
            if result is None:
                inverse = inverses.get(from_key)
                if inverse is None:
                    inverse = inverses[from_key] = affine.invert_affine_matrix(self.mask_affine_for(from_key))
                result = affine.compose_affine_matrices(to_matrix, inverse)
                result.flags.writeable = False
                composed[memo_key] = result
            return result

        return between

    def warp_mask_between(self, mask: np.ndarray, from_key: Frame, to_key: Frame) -> np.ndarray:
        return warp.warp_boolean_mask_affine(mask, self.affine_between(from_key, to_key))

    # -- changes --------------------------------------------------------------------------------------------------------------------

    def _set(self, table: PositionTable | None, enabled: bool, reason: str) -> None:
        self._table, self._enabled = table, bool(enabled)
        self._matrices.clear()
        self.transform_changed.emit(reason)

    @instrumented("CorrectionsModule.set_position_enabled")
    def set_position_enabled(self, enabled: bool) -> None:
        """Turn the position correction on or off. Undo-tracked ("Position correction on/off"); a no-op if unchanged."""
        enabled, old = bool(enabled), self._enabled
        if enabled == old:
            return
        table = self._table
        undo_manager.push(FunctionCommand(
            "Position correction on/off", undo_fn=lambda: self._set(table, old, "position_toggled"),
            redo_fn=lambda: self._set(table, enabled, "position_toggled"),
        ))
        self._set(table, enabled, "position_toggled")

    @instrumented("CorrectionsModule.set_position_table")
    def set_position_table(self, table: PositionTable | None) -> None:
        """Replace the applied table (a new check, a new grid). Undo-tracked ("Position correction table"); a no-op if equal."""
        old = self._table
        if (old is None and table is None) or (old is not None and table is not None and old == table):
            return
        enabled = self._enabled
        undo_manager.push(FunctionCommand(
            "Position correction table", undo_fn=lambda: self._set(old, enabled, "position"), redo_fn=lambda: self._set(table, enabled, "position"),
        ))
        self._set(table, enabled, "position")

    @instrumented("CorrectionsModule.follow_geometry")
    def follow_geometry(self, change_xy: np.ndarray, processed_shape: tuple[int, int]) -> bool:
        """Re-express the position table for a rotation, flip or crop that just happened (`PositionTable.following_geometry`; 2026-12-16,
        as the chromatic fits do). The switch stays as it was. One undo entry ("Move position correction"), meant for the geometry edit's
        own step (`RoiGeometrySync` calls this). Returns whether there was a table to move."""
        old = self._table
        if old is None:
            return False
        new = old.following_geometry(change_xy, processed_shape)
        enabled = self._enabled
        undo_manager.push(FunctionCommand(
            "Move position correction", undo_fn=lambda: self._set(old, self._enabled, "position"), redo_fn=lambda: self._set(new, self._enabled, "position"),
        ))
        self._set(new, enabled, "position")
        return True

    @instrumented("CorrectionsModule.restore_state")
    def restore_state(self, table: PositionTable | None, enabled: bool) -> None:
        """A session was opened (or closed: None, False). Not undo-tracked."""
        self._set(table, enabled, "position")

    # -- the session's "position_correction" block (schema 1.22) --------------------------------------------------------------------

    def state(self) -> dict | None:
        """The block to save; None when there is nothing (no table, switch off): the session then has no block, as before 1.22."""
        if self._table is None and not self._enabled:
            return None
        return {"enabled": self._enabled, "table": None if self._table is None else self._table.to_json()}

    def restore_block(self, block: dict | None) -> None:
        """Restore from a session's block (None: no block = off, no table). A table that cannot be read is left out with a warning and the
        correction stays **off**: never apply a correction the file does not clearly hold."""
        table, enabled = None, False
        if isinstance(block, dict):
            enabled = block.get("enabled") is True
            if block.get("table") is not None:
                try:
                    table = PositionTable.from_json(block["table"])
                except (KeyError, TypeError, ValueError):
                    logger.warning("The session's position correction could not be read; it was left out and is off", exc_info=True)
                    enabled = False
        self.restore_state(table, enabled)
