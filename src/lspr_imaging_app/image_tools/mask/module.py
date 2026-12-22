"""``MaskModule`` - the ignore mask (sketch §7 "Image Tools", §10).

Owns ``MaskSettings`` (``model.py``) and the ignore mask, stored as a **timeline of `MaskChange` records** (2026-09-21 mask/ROI design;
the rewrite build log has the reasoning), not one array. A mask is stored exactly as drawn, in raw pixels, at the frame
(`(cube_index, wavelength_nm)`) it was edited at; whoever reads it at another frame warps it there (`CorrectionsModule.warp_mask_between`
/ `affine_between`: chromatic plus the position correction). This module never calls another module (CLAUDE.md module boundary), so
commands take already-resolved values: the caller resolves the mask in effect (`resolve_mask_source`, warped into the target frame,
`panels/mask_edit_common.resolve_mask_edit_base`) and passes it as ``base_mask``. Emits ``mask_changed`` with the affected frame(s).

**Timeline** (2026-12-04, session schema 1.21; `docs/mask_frame_persistence_2026-12-04.md`): an *individual* mask is the exception for one
frame; a *persistent* mask applies from its frame on, in recording order (`frame_order.py`, given by `set_wavelength_order`; without it
ascending wavelength), until the next persistent one; a cube may hold several. A persistent change of an older session keeps the old
meaning, from the start of its cube (`MaskChange.whole_cube`); the user can extend a mask to the start of its cube the same way
(`extend_mask_to_cube_start`, 2026-12-22: an ignore mask drawn at the reference wavelength covers the wavelengths recorded before it). A persistent *edit* of a frame that has an individual mask removes that
mask in the same undo step, so the edit is what the frame then reads. An individual mask is a full copy, not a layer: a later persistent
edit does not reach it (`individual_masks_after` counts them, so the Mask tab can say so; Auto mask makes hundreds).

**Undo** (`.claude/rules/lspri-mask.md`): every edit (`apply_candidate`, `load_mask`, the Mask rows' and the image menu's commands, the
Auto mask batch `set_mask_changes`) is one undoable step. Not undoable: `set_mask_change` (a plain setter, for tests and set-up),
`clear_all_masks` (asks first) and `restore_state` (session load). Since those exist, every undo entry carries a **version token**: a write
that is not undoable takes a fresh token (`_touch`), an undoable one remembers the token before and after it, and its undo / redo is applied
only while the timeline still has the token that command left (undo) or found (redo). Otherwise nothing is touched and `undo_skipped` says
why: a newer edit is never overwritten by an old undo.

**Tool settings** (`set_tool_settings`, cosmetic): the threshold / contrast / morphology / brush numbers of the selection tools, kept here so
they are saved with the session. `MaskSettings.histogram_*` / `figure_*` fields are unused leftovers of the old app, kept because sessions
store them.

Removed 2026-12-16 (`docs/mask_tab_audit_2026-12-16.md`): ``apply_morphology``, ``paint_brush`` and ``set_histogram_highlight_range``,
which nothing called since the selection tools took over (Modify selection, the selection brush, Select by value).
"""

from __future__ import annotations

import itertools
import logging
from bisect import bisect_left
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace

import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal

from ...diagnostics import instrumented
from ...undo import FunctionCommand, undo_manager
from . import raster_tools
from .model import MaskChange, MaskComputationalChange, MaskCosmeticChange, MaskSettings

_SCOPES = ("individual", "persistent")

logger = logging.getLogger(__name__)


class MaskModule(QObject):
    """Owns the algorithmic + file-based exclusion mask, as a timeline of
    frame-tagged `MaskChange` records."""

    mask_changed = pyqtSignal(MaskComputationalChange)
    cosmetic_changed = pyqtSignal(MaskCosmeticChange)
    undo_skipped = pyqtSignal(str)  # an undo / redo of a row command was not applied (see the module docstring); the reason

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._settings = MaskSettings()
        self._individual_changes: dict[tuple[int, float], MaskChange] = {}
        self._persistent_changes: dict[tuple[int, float | None], MaskChange] = {}  # (cube, start wavelength; None = whole cube)
        self._wavelength_order: Callable[[int], Sequence[float]] | None = None  # a cube's wavelengths in recording order
        self._orders: dict[int, tuple[tuple[float, ...], dict[float, int]]] = {}  # its answers, with each wavelength's rank
        self._persistent_index: tuple[dict[int, list[tuple[float, MaskChange]]], list[int]] | None = None  # see `_persistent_by_cube`
        self._tokens = itertools.count(1)
        self._version = 0  # which state the timeline is in; see `_touch` and the module docstring
        self._individual_index: dict[int, tuple[float, ...]] | None = None  # individual wavelengths by cube, built on demand

    def _touch(self) -> None:
        """The timeline was changed by something that is not an undoable row command: a fresh version token (so older
        undo entries of row commands know the timeline moved on), and the per-cube indexes are stale."""
        self._version = next(self._tokens)
        self._forget_indexes()

    def _forget_indexes(self) -> None:
        self._individual_index = None
        self._persistent_index = None

    # -- recording order -------------------------------------------------

    def set_wavelength_order(self, order: Callable[[int], Sequence[float]] | None) -> None:
        """``order(cube)``: the cube's wavelengths in recording order (`frame_order.py`). Without it: ascending wavelength."""
        self._wavelength_order = order
        self.forget_wavelength_order()

    def forget_wavelength_order(self) -> None:
        """The order changed (another dataset, other timing metadata): ask again. Emits nothing; whoever changed the dataset does."""
        self._orders = {}
        self._persistent_index = None

    def _order(self, cube: int) -> tuple[tuple[float, ...], dict[float, int]]:
        known = self._orders.get(cube)
        if known is None:
            order = () if self._wavelength_order is None else tuple(float(w) for w in self._wavelength_order(cube))
            known = self._orders[cube] = (order, {wavelength: rank for rank, wavelength in enumerate(order)})
        return known

    def _position(self, cube: int, wavelength: float) -> float:
        """Where `wavelength` lies in the cube's recording order (a number to compare within this cube only)."""
        order, ranks = self._order(cube)
        if not order:
            return wavelength
        rank = ranks.get(wavelength)
        if rank is None:  # a wavelength this dataset does not have (an export of part of it): placed by its value
            return sum(1 for known in order if known < wavelength) - 0.5
        return float(rank)

    def _is_first_wavelength(self, cube: int, wavelength: float) -> bool:
        return self._order(cube)[1].get(wavelength) == 0

    def _start_wavelength(self, change: MaskChange) -> float:
        """The wavelength a persistent change starts at (a `whole_cube` one: the cube's first, if the order is known)."""
        if change.whole_cube:
            order = self._order(change.frame[0])[0]
            if order:
                return order[0]
        return change.frame[1]

    @staticmethod
    def _key(change: MaskChange) -> tuple[int, float | None]:
        """Where a change is stored: an individual one at its frame, a persistent one at (cube, start; None = whole cube)."""
        return (change.frame[0], None) if change.whole_cube else change.frame

    def _persistent_by_cube(self) -> tuple[dict[int, list[tuple[float, MaskChange]]], list[int]]:
        """``(cube -> [(position, change)] in recording order, those cubes ascending)``, built on first use after a change."""
        if self._persistent_index is None:
            grouped: dict[int, list[tuple[float, MaskChange]]] = {}
            for change in self._persistent_changes.values():
                cube = change.frame[0]
                position = float("-inf") if change.whole_cube else self._position(cube, change.frame[1])
                grouped.setdefault(cube, []).append((position, change))
            for entries in grouped.values():
                entries.sort(key=lambda entry: (entry[0], entry[1].frame[1]))
            self._persistent_index = (grouped, sorted(grouped))
        return self._persistent_index

    # -- query interface ------------------------------------------------

    def settings(self) -> MaskSettings:
        """A defensive copy - the caller's own; mutating it has no effect
        on this module's state, since command methods are the only way to
        change it (same guarantee `GeometryModule.settings()` makes). Does
        NOT copy `histogram_mask`/`figure_mask` (dataclass fields of
        type `np.ndarray | None` - `dataclasses.replace()` copies the
        reference, not the array; both are unused, kept only because old
        sessions carry them)."""
        return replace(self._settings)

    def resolve_mask_source(self, frame: tuple[int, float]) -> tuple[tuple[int, float], np.ndarray, str] | None:
        """The raw stored mask that applies at `frame`, the frame it was
        authored at, and which timeline it came from (`"persistent"` or
        `"individual"`) - `None` if nothing applies yet (no persistent
        change starts at or before `frame`, and no individual override exists
        at `frame` exactly).

        The scope is returned rather than left for the caller to
        re-derive (added 2026-09-23, while wiring the former `AnalysisEngine`): the
        analysis store records *which* timeline a mask came from in its
        provenance filename, and the only other way to learn that would be
        for the caller to inspect this module's private
        `_individual_changes`/`_persistent_changes` dicts - exactly the
        boundary violation the query interface exists to prevent.

        Returns the mask **as authored**, in its own frame's geometry, not
        warped into `frame`'s geometry - if the returned frame differs
        from the queried `frame`, the caller must warp it themselves
        (`CorrectionsModule.warp_mask_between(mask, returned_frame, frame)`)
        before using it. This module holds no `CorrectionsModule` reference
        and never calls into it (CLAUDE.md module-boundary rule) - the
        same one-directional pattern `roi/rasterize.py` already uses,
        taking `affine_matrix` as a plain parameter rather than reaching
        into Chromatic itself.

        An individual change at exactly `frame` wins over persistent
        (matches the maintainer's "analysis will always look at latest
        persistent change (or individual change for given frame)")."""
        change = self.resolve_mask_change(frame)
        if change is None:
            return None
        return change.frame, change.mask, change.scope

    def resolve_mask_change(self, frame: tuple[int, float]) -> MaskChange | None:
        """The stored `MaskChange` that applies at `frame` (the rule of `resolve_mask_source`, which decodes it), still compressed:
        a caller that makes many masks (Auto mask) takes the lookup here on the GUI thread, a few microseconds a frame, and decodes
        the pixels later on its own thread. `MaskChange` is immutable, so it can be handed to another thread as it is."""
        if frame in self._individual_changes:
            return self._individual_changes[frame]
        return self._persistent_in_effect(frame)

    def _persistent_in_effect(self, frame: tuple[int, float], without: MaskChange | None = None) -> MaskChange | None:
        """The persistent change that holds at `frame` (individual masks not looked at), `without` one of them."""
        cube, wavelength = int(frame[0]), float(frame[1])
        by_cube, cubes = self._persistent_by_cube()
        own = by_cube.get(cube)
        if own:
            here = self._position(cube, wavelength)
            for position, change in reversed(own):
                if position <= here and change is not without:
                    return change
        for earlier in range(bisect_left(cubes, cube) - 1, -1, -1):
            for _position, change in reversed(by_cube[cubes[earlier]]):
                if change is not without:
                    return change
        return None

    def mask_changes(self) -> tuple[MaskChange, ...]:
        """The whole timeline, persistent changes first then individual
        ones, each group ordered by frame - for session persistence
        (added 2026-09-23).

        Deterministic ordering so that saving an unchanged session twice
        produces an identical file, which is what lets an autosave's
        "did anything change" check be a plain comparison. `MaskChange` is
        frozen and its `mask` was already copied on the way in
        (`set_mask_change` stores `normalized.copy()`), so handing the
        records out directly is safe."""
        keys = sorted(self._persistent_changes, key=lambda key: (key[0], key[1] is not None, key[1] or 0.0))
        persistent = [self._persistent_changes[key] for key in keys]
        individual = [self._individual_changes[frame] for frame in sorted(self._individual_changes)]
        return tuple(persistent + individual)

    def own_scope(self, frame: tuple[int, float]) -> str | None:
        """What `frame` has of its own: ``"individual"`` (its individual mask, which is what it reads), ``"persistent"`` (a
        persistent mask starts at it), else ``None`` (it follows an earlier one, or there is none)."""
        frame = (int(frame[0]), float(frame[1]))
        if frame in self._individual_changes:
            return "individual"
        return None if self.persistent_change_starting_at(frame) is None else "persistent"

    # -- what the Mask rows under the sliders show (2026-10-16) -----------------------

    def persistent_points(self) -> dict[int, tuple[float, ...]]:
        """Every cube in which a persistent mask starts, ascending, with the wavelengths it starts at, in recording order. Each
        applies from there on until the next one."""
        by_cube, cubes = self._persistent_by_cube()
        return {cube: tuple(self._start_wavelength(change) for _position, change in by_cube[cube]) for cube in cubes}

    def persistent_starts(self, cube: int) -> tuple[float, ...]:
        """`persistent_points` of one cube. O(1) after a change, because the wavelength row asks it on every cube step."""
        return tuple(self._start_wavelength(change) for _position, change in self._persistent_by_cube()[0].get(int(cube), ()))

    def persistent_change_starting_at(self, frame: tuple[int, float]) -> MaskChange | None:
        """The persistent change that starts at exactly `frame` (an individual mask of that frame may hide it there), else `None`."""
        cube, wavelength = int(frame[0]), float(frame[1])
        direct = self._persistent_changes.get((cube, wavelength))
        if direct is not None:
            return direct
        whole = self._persistent_changes.get((cube, None))
        return whole if whole is not None and self._start_wavelength(whole) == wavelength else None

    def _individual_by_cube(self) -> dict[int, tuple[float, ...]]:
        if self._individual_index is None:
            grouped: dict[int, list[float]] = {}
            for cube, wavelength in self._individual_changes:
                grouped.setdefault(cube, []).append(wavelength)
            self._individual_index = {cube: tuple(sorted(wavelengths)) for cube, wavelengths in sorted(grouped.items())}
        return self._individual_index

    def individual_cubes(self) -> dict[int, tuple[float, ...]]:
        """Every cube with at least one individual mask change, ascending, with the wavelengths (ascending) that have one."""
        return dict(self._individual_by_cube())

    def individual_wavelengths(self, cube: int) -> tuple[float, ...]:
        """The wavelengths of `cube` that have an individual mask change of their own. O(1) after a change (an index by cube is
        built on first use), because the wavelength row asks it on every cube step."""
        return self._individual_by_cube().get(int(cube), ())

    def has_mask_changes(self) -> bool:
        return bool(self._persistent_changes or self._individual_changes)

    # -- undoable commands of the Mask rows ------------------------------------------------

    def _row_command(
        self, label: str, edits: list[tuple[str, object, MaskChange | None, MaskChange | None]], *, batch: bool = False
    ) -> None:
        """Apply `edits` ``(scope, key, before, after)`` as one undoable step (nothing if there are none). The undo / redo
        are applied only while the timeline is in the state this command left / found (version token, see the module
        docstring); otherwise `undo_skipped` explains and nothing changes. Mask arrays are shared between the entries, never
        modified in place (the module's convention: `set_mask_change` stores copies)."""
        if not edits:
            return
        before_token, after_token = self._version, next(self._tokens)

        def write(which: int) -> None:  # 0 = back to `before`, 1 = to `after`
            for scope, key, before, after in edits:
                store = self._individual_changes if scope == "individual" else self._persistent_changes
                target = (before, after)[which]
                if target is None:
                    store.pop(key, None)
                else:
                    store[key] = target
            self._forget_indexes()
            self._version = (before_token, after_token)[which]
            if batch:  # one emission for the whole step, naming the frames (a signal per mask would start hundreds of redraws)
                frames = tuple((before if before is not None else after).frame for _scope, _key, before, after in edits)
                self.mask_changed.emit(MaskComputationalChange(reason="mask_batch", frame=None, scope=None, frames=frames))
                return
            for scope, _key, before, after in edits:
                frame = (before if before is not None else after).frame
                self.mask_changed.emit(MaskComputationalChange(reason="mask_change", frame=frame, scope=scope))

        def guarded(which: int) -> None:
            if self._version != (after_token, before_token)[which]:
                what = "undone" if which == 0 else "redone"
                logger.info("mask row command %r not %s: the mask changed after it", label, what)
                self.undo_skipped.emit(f"'{label}' was not {what}: the mask was changed after it.")
                return
            write(which)

        write(1)
        undo_manager.push(FunctionCommand(label, undo_fn=lambda: guarded(0), redo_fn=lambda: guarded(1)))

    def _commit_edit(self, label: str, frame: tuple[int, float], scope: str, mask: np.ndarray) -> None:
        """Store `mask` as the change at `frame` / `scope` as one undoable step (2026-11-14, maintainer: mask edits are
        undoable). Nothing happens (no signal, no undo entry) when it equals what is stored there already."""
        if scope not in _SCOPES:
            raise ValueError(f"scope must be one of {_SCOPES}, got {scope!r}")
        frame = (int(frame[0]), float(frame[1]))
        after = MaskChange(frame=frame, scope=scope, mask=mask)  # copies, and compresses
        if scope == "individual":
            before = self._individual_changes.get(frame)
            if before != after:
                self._row_command(label, [(scope, frame, before, after)])
            return
        exception = self._individual_changes.get(frame)
        current = self.persistent_change_starting_at(frame)
        if exception is None and current is not None and current.frame == frame and current.same_pixels(after):
            return
        edits = self._persistent_edits(frame, after)
        if exception is not None:  # the edit must be what this frame then reads
            edits.append(("individual", frame, exception, None))
        self._row_command(label, edits)

    def _persistent_edits(
        self, frame: tuple[int, float], after: MaskChange | None
    ) -> list[tuple[str, object, MaskChange | None, MaskChange | None]]:
        """The `_row_command` edits that make `after` (`None` = nothing) the persistent change starting at `frame`. A `whole_cube`
        change that `after` would leave without a single frame (written at the cube's first one) goes with it."""
        if after is None:
            current = self.persistent_change_starting_at(frame)
            return [] if current is None else [("persistent", self._key(current), current, None)]
        edits = [("persistent", frame, self._persistent_changes.get(frame), after)]
        whole = self._persistent_changes.get((frame[0], None))
        if whole is not None and self._is_first_wavelength(*frame):
            edits.append(("persistent", (frame[0], None), whole, None))
        return [edit for edit in edits if edit[2] != edit[3]]

    @instrumented("MaskModule.set_mask_changes")
    def set_mask_changes(
        self, items: Iterable[tuple[tuple[int, float], str, np.ndarray | MaskChange]], label: str = "Auto mask"
    ) -> int:
        """Write many mask changes at once, ``(frame, scope, mask)`` each, as one undoable step (one `mask_changed`, reason
        ``"mask_batch"``). Items that equal what is stored already are skipped, a frame given twice keeps its last mask. Returns how
        many masks were written (0 = nothing changed, nothing is emitted or pushed). The caller resolves what each mask is made
        of (for the Auto mask step: the contour merged onto the mask in effect, `CorrectionsModule.warp_mask_between` already
        applied): like `apply_candidate`, this module does not reach into other modules. A mask may also be handed over as an
        already built `MaskChange` (the Auto mask task compresses each mask as it goes, so the commit itself is instant)."""
        pending: dict[tuple[str, tuple[int, float]], list[MaskChange | None]] = {}
        for frame, scope, mask in items:
            if scope not in _SCOPES:
                raise ValueError(f"scope must be one of {_SCOPES}, got {scope!r}")
            frame = (int(frame[0]), float(frame[1]))
            store: dict = self._individual_changes if scope == "individual" else self._persistent_changes
            entry = pending.setdefault((scope, frame), [store.get(frame), None])
            entry[1] = mask.moved(frame, scope) if isinstance(mask, MaskChange) else MaskChange(frame=frame, scope=scope, mask=mask)
        edits: list[tuple[str, object, MaskChange | None, MaskChange | None]] = []
        written = 0
        for (scope, frame), (before, after) in pending.items():
            if before == after:
                continue
            written += 1
            edits.extend(self._persistent_edits(frame, after) if scope == "persistent" else [(scope, frame, before, after)])
        self._row_command(label, edits, batch=True)
        return written

    @instrumented("MaskModule.delete_persistent_masks")
    def delete_persistent_masks(self, frames: Iterable[tuple[int, float]]) -> None:
        """Delete the persistent changes that start at these frames (one undo step); frames where none starts are skipped. The
        frames then follow the persistent change before, if any."""
        found: dict[tuple[int, float | None], MaskChange] = {}
        for frame in frames:
            change = self.persistent_change_starting_at(frame)
            if change is not None:
                found[self._key(change)] = change
        edits = [("persistent", key, change, None) for key, change in found.items()]
        self._row_command("Delete mask" if len(edits) == 1 else "Delete masks", edits)

    @instrumented("MaskModule.delete_mask_here")
    def delete_mask_here(self, frame: tuple[int, float], scope: str) -> None:
        """Leave `frame` without a mask, as one undo step: ``"persistent"`` from this frame on (until the next persistent
        change), ``"individual"`` this frame only. Where taking away the frame's own entries already leaves nothing, nothing
        else is written (no empty entry, no mark on the rows); otherwise an empty mask is stored, so the earlier one stops here."""
        if scope not in _SCOPES:
            raise ValueError(f"scope must be one of {_SCOPES}, got {scope!r}")
        frame = (int(frame[0]), float(frame[1]))
        exception = self._individual_changes.get(frame)
        starting = self.persistent_change_starting_at(frame) if scope == "persistent" else None
        below = self._persistent_in_effect(frame, without=starting)  # what the frame would read without its own entries
        edits: list[tuple[str, object, MaskChange | None, MaskChange | None]] = []
        if below is None or not below.mask.any():
            if starting is not None:
                edits.append(("persistent", self._key(starting), starting, None))
            if exception is not None:
                edits.append(("individual", frame, exception, None))
        else:
            empty = MaskChange(frame=frame, scope=scope, mask=np.zeros(below.shape, dtype=bool))
            if scope == "individual":
                if exception != empty:
                    edits.append(("individual", frame, exception, empty))
            else:
                edits.extend(self._persistent_edits(frame, empty))
                if exception is not None:
                    edits.append(("individual", frame, exception, None))
        self._row_command("Delete mask", edits)

    @instrumented("MaskModule.delete_individual_masks")
    def delete_individual_masks(self, frames: Iterable[tuple[int, float]]) -> None:
        """Delete the individual mask changes of these frames (undoable); frames without one are skipped."""
        edits = []
        for cube, wavelength in frames:
            key = (int(cube), float(wavelength))
            change = self._individual_changes.get(key)
            if change is not None:
                edits.append(("individual", key, change, None))
        self._row_command("Delete mask" if len(edits) == 1 else "Delete masks", edits)

    @instrumented("MaskModule.make_mask_individual")
    def make_mask_individual(self, frame: tuple[int, float], pixels: np.ndarray | None = None) -> tuple[int, float] | None:
        """Turn the persistent change that starts at `frame` into an individual mask (undoable): the frames after it go back to
        the persistent change before (or to no mask). ``pixels``: that mask in `frame`'s geometry. Without them the individual
        mask goes to the frame the change was drawn at, which differs from `frame` only for a `whole_cube` change. Returns the
        frame that has the individual mask now, `None` when no persistent change starts at `frame`. Raises ``ValueError`` if
        the target frame already has an individual mask of its own."""
        change = self.persistent_change_starting_at(frame)
        if change is None:
            return None
        if pixels is None:
            moved = change.moved(change.frame, "individual")
        else:
            moved = MaskChange(frame=frame, scope="individual", mask=pixels)
        if moved.frame in self._individual_changes:
            cube, wavelength = moved.frame
            raise ValueError(f"{wavelength:g} nm of cube {cube} already has an individual mask; delete it first.")
        self._row_command(
            "Make mask individual",
            [("persistent", self._key(change), change, None), ("individual", moved.frame, None, moved)],
        )
        return moved.frame

    @instrumented("MaskModule.make_mask_persistent")
    def make_mask_persistent(self, frame: tuple[int, float]) -> bool:
        """Turn the individual mask of `frame` into the persistent one starting there (undoable): it applies from this frame on,
        until the next persistent change. A persistent change that already starts at `frame` is replaced (returns ``True``).
        Nothing happens at a frame without an individual mask."""
        key = (int(frame[0]), float(frame[1]))
        change = self._individual_changes.get(key)
        if change is None:
            return False
        replaced = self.persistent_change_starting_at(key) is not None
        moved = change.moved(key, "persistent")
        self._row_command("Make mask persistent", [("individual", key, change, None), *self._persistent_edits(key, moved)])
        return replaced

    def extendable_to_cube_start(self, frame: tuple[int, float]) -> MaskChange | None:
        """The persistent change in effect at `frame` (individual masks not looked at) when it can be extended back to the start of
        its cube (`extend_mask_to_cube_start`), else `None`. It must start in `frame`'s cube, after the cube's first recorded frame, and
        be the first persistent change of that cube: an earlier one would otherwise be hidden from the start of the cube up to it.
        Without the recording order (no dataset) the start of the cube is not known, so nothing can be extended."""
        cube = int(frame[0])
        if self.cube_start_wavelength(cube) is None:
            return None
        change = self._persistent_in_effect((cube, float(frame[1])))
        if change is None or change.whole_cube or change.frame[0] != cube or self._is_first_wavelength(cube, change.frame[1]):
            return None
        entries = self._persistent_by_cube()[0].get(cube, ())
        return change if entries and entries[0][1] is change else None

    @instrumented("MaskModule.extend_mask_to_cube_start")
    def extend_mask_to_cube_start(self, frame: tuple[int, float]) -> MaskChange | None:
        """Make the persistent change in effect at `frame` apply from the start of its cube (2026-12-22, maintainer: an ignore mask
        drawn at the reference wavelength must also cover the wavelengths recorded before it). One undo step; the pixels are not
        touched (they stay in the geometry of the frame they were drawn at). Frames of the cube with an individual mask keep it.
        Returns the extended change, `None` when `extendable_to_cube_start` says it cannot be."""
        change = self.extendable_to_cube_start(frame)
        if change is None:
            return None
        whole = change.from_cube_start()
        self._row_command(
            "Extend mask to cube start",
            [("persistent", self._key(change), change, None), ("persistent", self._key(whole), None, whole)],
        )
        return whole

    def cube_start_wavelength(self, cube: int) -> float | None:
        """The first recorded wavelength of `cube`, `None` while the recording order is not known."""
        order = self._order(int(cube))[0]
        return order[0] if order else None

    # -- session restore ------------------------------------------------

    @instrumented("MaskModule.restore_state")
    def restore_state(self, settings: MaskSettings, changes: tuple[MaskChange, ...]) -> None:
        """Replace the settings *and* the whole change timeline as a
        session load - not undo-tracked, but emits, for the reasons
        `GeometryModule.restore_settings` documents.

        Rebuilds both timeline dicts from scratch rather than merging, so a
        restore always lands on exactly what was saved (keys: `_key`)."""
        self._settings = replace(settings)
        self._individual_changes = {}
        self._persistent_changes = {}
        for change in changes:
            if change.scope == "individual":
                self._individual_changes[change.frame] = change
            elif change.scope == "persistent":
                self._persistent_changes[self._key(change)] = change
            else:
                raise ValueError(f"scope must be one of {_SCOPES}, got {change.scope!r}")
        self._touch()
        self.mask_changed.emit(MaskComputationalChange(reason="session_restored", frame=None, scope=None))

    # -- commands -----------------------------------------------------------

    @instrumented("MaskModule.set_tool_settings")
    def set_tool_settings(
        self,
        *,
        histogram_min_value: float | None,
        histogram_max_value: float | None,
        relative_threshold_fraction: float,
        relative_profile_sigma_px: float,
        local_contrast_sigma_px: float,
        local_contrast_z_threshold: float,
        morphology_radius_px: int,
        brush_size_px: int,
    ) -> None:
        """Set every mask-tool tuning parameter at once - same
        combined-Apply shape as `BackgroundModule.set_flatten_background_
        settings` (see module docstring: this rewrite is these settings'
        first real owner, there's no old-app single-field setter to
        match). Cosmetic (see `MaskCosmeticChange`'s docstring): nothing
        downstream reads these until an "apply" command merges a computed
        candidate into a mask change."""
        new_tunables = (
            None if histogram_min_value is None else float(histogram_min_value),
            None if histogram_max_value is None else float(histogram_max_value),
            max(float(relative_threshold_fraction), 0.0),
            max(float(relative_profile_sigma_px), 1.0),
            max(float(local_contrast_sigma_px), 1.0),
            max(float(local_contrast_z_threshold), 0.1),
            max(int(morphology_radius_px), 1),
            max(int(brush_size_px), 1),
        )
        old_tunables = (
            self._settings.histogram_min_value,
            self._settings.histogram_max_value,
            self._settings.relative_threshold_fraction,
            self._settings.relative_profile_sigma_px,
            self._settings.local_contrast_sigma_px,
            self._settings.local_contrast_z_threshold,
            self._settings.morphology_radius_px,
            self._settings.brush_size_px,
        )
        # Compared as plain tuples of scalars, never via a dataclass `==`
        # on the whole MaskSettings - that would also compare the two
        # np.ndarray | None fields below, and `ndarray == ndarray` returns
        # an array, not a bool, which breaks a plain `if` no-op check.
        if new_tunables == old_tunables:
            return
        (
            self._settings.histogram_min_value,
            self._settings.histogram_max_value,
            self._settings.relative_threshold_fraction,
            self._settings.relative_profile_sigma_px,
            self._settings.local_contrast_sigma_px,
            self._settings.local_contrast_z_threshold,
            self._settings.morphology_radius_px,
            self._settings.brush_size_px,
        ) = new_tunables
        self.cosmetic_changed.emit(MaskCosmeticChange(reason="tool_settings"))

    @instrumented("MaskModule.set_mask_change")
    def set_mask_change(self, frame: tuple[int, float], scope: str, mask: np.ndarray | None) -> None:
        """Write - or, with `mask=None`, remove - the mask change at
        (persistent: starting at) `frame` with the given `scope` (`"individual"` or `"persistent"`,
        see `MaskChange`'s docstring in `model.py`). Removing a persistent
        change means resolution simply falls through to whatever was
        previously in effect at that cube - no reshuffling of other
        entries, since each is keyed by its own starting cube, not a
        position in a sequence.

        No-op-skipped like every other setter in this codebase (an
        identical mask already stored at this exact `frame`/`scope`
        doesn't re-emit). **Not undoable**: a plain setter for tests and set-up (the app's Load goes through `load_mask`). At a
        persistent scope it leaves an individual mask of the same frame in place (`load_mask` / `_commit_edit` remove it)."""
        if scope not in _SCOPES:
            raise ValueError(f"scope must be one of {_SCOPES}, got {scope!r}")
        frame = (int(frame[0]), float(frame[1]))
        incoming = None if mask is None else MaskChange(frame=frame, scope=scope, mask=mask)  # copies, and compresses
        if scope == "individual":
            existing = self._individual_changes.get(frame)
            if existing == incoming:  # both absent, or the same pixels at the same frame
                return
            edits = [(scope, frame, existing, incoming)]
        else:
            current = self.persistent_change_starting_at(frame)
            if incoming is not None and current is not None and current.frame == frame and current.same_pixels(incoming):
                return
            edits = self._persistent_edits(frame, incoming)
            if not edits:
                return

        for _scope, key, _before, after in edits:
            store: dict = self._individual_changes if scope == "individual" else self._persistent_changes
            if after is None:
                store.pop(key, None)
            else:
                store[key] = after
        self._touch()
        self.mask_changed.emit(MaskComputationalChange(reason="mask_change", frame=frame, scope=scope))

    @instrumented("MaskModule.clear_all_masks")
    def clear_all_masks(self) -> None:
        """Wipe the *entire* mask timeline (every persistent and individual
        change, every cube/frame) - "start a new mask" (2026-10-02,
        maintainer request: an eraser/clear action for the Image panel's new
        "Automatic edit" group), not a per-frame `set_mask_change(frame,
        scope, None)` removal. No-op-skipped if the timeline is already
        empty, matching every other command here."""
        if not self._individual_changes and not self._persistent_changes:
            return
        self._individual_changes = {}
        self._persistent_changes = {}
        self._touch()
        self.mask_changed.emit(MaskComputationalChange(reason="cleared", frame=None, scope=None))

    @instrumented("MaskModule.load_mask")
    def load_mask(self, frame: tuple[int, float], scope: str, mask: np.ndarray, label: str = "Load mask") -> bool:
        """Make `mask` (raw pixels, in `frame`'s geometry) the mask of `frame` at `scope`, as **one undo step** (2026-12-16, maintainer:
        Load PNG undoable, `docs/mask_tab_audit_2026-12-16.md` D2; until then it went through the not-undoable `set_mask_change`). Like
        every edit: a persistent load removes the frame's own individual mask in the same step. Returns whether anything changed."""
        before = self._version
        self._commit_edit(label, frame, scope, mask)
        return self._version != before

    def individual_masks_after(self, frame: tuple[int, float]) -> int:
        """How many frames after `frame` (recording order) have an individual mask of their own while the persistent mask in effect at
        `frame` would otherwise hold there: the frames a persistent edit at `frame` does **not** reach (an individual mask is a full copy,
        not a layer; Auto mask makes hundreds). 2026-12-16 (`docs/mask_tab_audit_2026-12-16.md` D1): the Mask tab says so after a persistent
        edit. O(individual masks); called once per edit."""
        frame = (int(frame[0]), float(frame[1]))
        holding = self._persistent_in_effect(frame)
        if holding is None:
            return 0
        cube, here = frame[0], self._position(*frame)
        count = 0
        for other in self._individual_changes:
            if other[0] < cube or (other[0] == cube and self._position(*other) <= here):
                continue
            if self._persistent_in_effect(other) is holding:
                count += 1
        return count

    @instrumented("MaskModule.apply_candidate")
    def apply_candidate(
        self,
        base_mask: np.ndarray,
        candidate: np.ndarray,
        *,
        target_frame: tuple[int, float],
        scope: str,
        subtract: bool = False,
        label: str | None = None,
    ) -> None:
        """Merge an already-computed candidate mask onto `base_mask` and
        commit the result as a new mask change at `target_frame`/`scope` -
        `subtract=False` (the old app's "Apply") ORs it in, `subtract=True`
        ("Reset"/really "Subtract") ANDs it out (`raster_tools.merge_mask_
        candidate`).

        `base_mask` is the caller's job to resolve: the mask in effect at
        `target_frame`, warped into its geometry if it was drawn at another
        frame (`panels/mask_edit_common.resolve_mask_edit_base`; this module
        cannot warp, see the module docstring). Merging onto what is
        *already in effect* at the target frame - not a blank canvas - is
        what makes editing a fresh cube build on the last persistent change
        instead of discarding it. `candidate` is in raw pixels too (the area
        selection mapped back, `preprocess.area_selection_to_raw`)."""
        base_mask = np.asarray(base_mask, dtype=bool)
        candidate = np.asarray(candidate, dtype=bool)
        if base_mask.shape != candidate.shape:
            raise ValueError(f"candidate shape {candidate.shape} does not match base_mask shape {base_mask.shape}")
        merged = raster_tools.merge_mask_candidate(base_mask, candidate, subtract=subtract)
        self._commit_edit(label or ("Subtract from mask" if subtract else "Add to mask"), target_frame, scope, merged)
