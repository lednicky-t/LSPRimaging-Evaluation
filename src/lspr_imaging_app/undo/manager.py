"""One shared undo/redo stack for every module (2026-09-20 design - not in
the original sketch/CLAUDE.md, added when RoiToolbox's command methods
needed it and there was nowhere for it to live).

**Design decision, not a guess**: the maintainer explicitly asked for a
"proper (not minimal)" cross-module design here, not a RoiToolbox-only
stack. Modeled on this package's one other cross-cutting infrastructure
piece, :data:`diagnostics_hub` (``diagnostics/instrumented.py``) - a single
process-wide instance every module imports directly and calls into, rather
than a constructor-injected dependency threaded through every module's
``__init__``. Same reasoning applies here: undo/redo, like diagnostics, is
infrastructure, not domain state - it doesn't belong to any one module, and
CLAUDE.md's "no module reaches into another's internals" boundary is about
*domain* state ownership (ROIs, masks, chromatic models), not this kind of
shared utility.

**One global stack, not one per module.** Matches the old app's single
Ctrl+Z history and ordinary user expectation: undoing "move ROI" then "crop
image" then "add landmark" should step back through all three in the order
they happened, regardless of which module did them. A per-module stack
would mean undoing "the last thing I did" requires knowing which module did
it.

**Explicit, typed undo/redo closures per operation, not a generic
before/after deep-clone of module state.** Mirrors this codebase's existing
"typed payload, never left to a naming-convention" rule for
``RoiCosmeticChange``/``RoiComputationalChange`` (``change_events.py``), and
avoids the old app's `_push_undo_point`'s real, measured cost: a `deepcopy`
of the *entire* app state (every ROI, every mask array, every chromatic
model) on every single edit, including a rapid burst of arrow-key nudges or
mouse-drag samples (see `_move_selected_rois`'s own `commit_undo=False`
batching workaround in `gui/roi_geometry_mixin.py` on `develop`/`main` -
that workaround exists specifically because the deepcopy was too expensive
to do on every intermediate drag sample). A command here instead captures
only the few fields its own operation actually changed.

**Each module authors its own undo/redo closures inline** in its command
methods (see `RoiToolbox.move_roi` for the first real example) and pushes
one :class:`FunctionCommand` - there is deliberately no per-operation
dataclass hierarchy (`MoveRoiCommand`, `DeleteRoiCommand`, ...): a module
already has direct access to its own private state in its own method body,
so a pair of closures there is simpler than a family of dataclasses that
would need back-references into that same private state anyway. Modules
that push commands this way: `RoiToolbox`, `GeometryModule`,
`ChromaticModule`, `BackgroundModule`, `AreaSelectionModule`, `MaskModule`,
`FrameRolesModule`, `ReferenceFrameModule`, `ExperimentPlanModule` (some gestures batch from the panels:
ROI drags, crop / rotate tools, plan-step drags). The list is kept in
`.claude/rules/lspri-sessions-undo-state.md`.

**Replaying**: while `undo()` / `redo()` runs a command, `replaying` is True. A listener that answers a change by pushing a
follow-up command of its own (`RoiGeometrySync`: a rotation moves the ROIs) must not do so then: the command being replayed already
holds that follow-up, and doing it again moved the ROIs twice and left a stray undo step (`docs/image_tools_tab_audit_2026-12-16.md`, B1).
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Iterator, Protocol, runtime_checkable

from PyQt6.QtCore import QObject, pyqtSignal


@runtime_checkable
class UndoableCommand(Protocol):
    """Anything with a label plus reversible undo()/redo() is pushable -
    a module is free to implement this itself instead of using
    :class:`FunctionCommand`, e.g. for an operation whose redo isn't just
    "run the original mutation again" (rare; no current caller needs this).
    """

    label: str

    def undo(self) -> None: ...

    def redo(self) -> None: ...


class FunctionCommand:
    """The common case: a module already knows how to write its own
    undo/redo closures inline (they close over the module's own private
    state), so this just holds the two callables plus a label - no
    per-operation dataclass needed.
    """

    __slots__ = ("label", "_undo_fn", "_redo_fn", "merge_key")

    def __init__(self, label: str, undo_fn: Callable[[], None], redo_fn: Callable[[], None], *, merge_key: object = None) -> None:
        """`merge_key`: only for a command whose `undo_fn` puts back the **whole** state from before it and whose `redo_fn` sets the **whole** state after it (a
        snapshot, not "add one more thing"). Inside a batch, consecutive commands with the same non-None key become one command that keeps the first `undo_fn` and the last
        `redo_fn`, so undoing a drag of 50 mouse moves runs one `undo_fn`, not 50 (each of which redraws: 3 - 6 s for the plan's boundary drags, from the app log)."""
        self.label = label
        self._undo_fn = undo_fn
        self._redo_fn = redo_fn
        self.merge_key = merge_key

    def undo(self) -> None:
        self._undo_fn()

    def redo(self) -> None:
        self._redo_fn()

    def merged_with(self, later: "FunctionCommand") -> "FunctionCommand":
        """One command for `self` followed by `later` (both snapshot commands of the same `merge_key`): undo = `self`'s, redo = `later`'s."""
        return FunctionCommand(self.label, self._undo_fn, later._redo_fn, merge_key=self.merge_key)


@dataclass
class _BatchCommand:
    """Coalesces every command pushed between begin_batch()/end_batch()
    into one undo-stack entry - e.g. a mouse-drag's many intermediate
    move_roi calls become a single "Move ROI" undo step, mirroring the old
    app's prepare/commit-snapshot pattern for the same reason (one undo
    step per user gesture, not per intermediate sample)."""

    label: str
    commands: list[UndoableCommand] = field(default_factory=list)
    # A run of the same small gesture (Rotate's arrow-key nudges) can become one undo step: see `begin_batch`'s `merge_key`.
    merge_key: object = None
    merge_window_s: float | None = None

    def undo(self) -> None:
        for command in reversed(self.commands):
            command.undo()

    def redo(self) -> None:
        for command in self.commands:
            command.redo()


@dataclass
class _RunCommand:
    """A run of batches merged into one step (`UndoManager.push`): undo puts back the state before the first, redo sets the state after the
    last. Only correct because every command in such a batch sets a whole state (an absolute angle, every ROI's position), never a delta."""

    label: str
    first: UndoableCommand
    last: UndoableCommand
    merge_key: object = None
    merge_window_s: float | None = None

    def undo(self) -> None:
        self.first.undo()

    def redo(self) -> None:
        self.last.redo()


class UndoManager(QObject):
    """One shared undo/redo stack. Modules import the module-level
    :data:`undo_manager` instance below rather than constructing their own
    (see module docstring) - the class itself stays independently
    constructible so a test can build an isolated instance instead of
    reaching for the shared one, and to keep this file importable with zero
    other-module dependency.
    """

    changed = pyqtSignal()  # can_undo/can_redo state changed - cosmetic, UI-only (menu/toolbar enable-state)

    def __init__(self, parent: QObject | None = None, *, max_depth: int = 200) -> None:
        super().__init__(parent)
        self._undo_stack: list[UndoableCommand] = []
        self._redo_stack: list[UndoableCommand] = []
        self._max_depth = max_depth
        self._active_batch: _BatchCommand | None = None
        self._replaying = False
        self._last_push_time = 0.0  # time.monotonic() of the last push onto the stack, for merging a run of the same gesture
        self._held_by = ""  # `hold`: why undo / redo are refused now ("" = not held)

    def hold(self, reason: str) -> None:
        """Refuse undo and redo until `release` (the stacks stay as they are): while a session-parts import is shown as a preview, an undo
        would rewind an edit underneath it (`app_wiring/session_parts_import.py`). ``reason`` is what `held_reason` says."""
        if not reason:
            raise ValueError("a hold needs a reason the user can read")
        self._held_by = reason
        self.changed.emit()

    def release(self) -> None:
        if self._held_by:
            self._held_by = ""
            self.changed.emit()

    @property
    def held_reason(self) -> str:
        """Why undo and redo are refused now, or ""."""
        return self._held_by

    @property
    def replaying(self) -> bool:
        """True while `undo()` / `redo()` runs a command (see the module docstring's "Replaying")."""
        return self._replaying

    @property
    def batch_open(self) -> bool:
        return self._active_batch is not None

    @contextmanager
    def step(self, label: str) -> Iterator[None]:
        """One undo step for everything pushed inside, **including what listeners push in answer** (a rotation and the ROI move it causes).
        Joins a batch that is already open instead of opening a second one (nested `begin_batch` raises), so a module can use it in every
        command and a gesture that batches several commands still gets one step."""
        if self._active_batch is not None:
            yield
            return
        self.begin_batch(label)
        try:
            yield
        finally:
            self.end_batch()

    # -- command entry point ---------------------------------------------

    def push(self, command: UndoableCommand) -> None:
        """Record `command` as already-applied - the caller performs its
        own mutation first, then calls push(); this never calls redo()
        itself. Pushing during an open batch (see begin_batch) appends to
        that batch instead of the main stack. Any push clears the redo
        stack (the old app's own behavior: redoing past a fresh edit would
        silently resurrect a change the user already abandoned)."""
        if self._active_batch is not None:
            commands = self._active_batch.commands
            last = commands[-1] if commands else None
            key = getattr(command, "merge_key", None)
            if key is not None and isinstance(command, FunctionCommand) and isinstance(last, FunctionCommand) and last.merge_key is key:
                commands[-1] = last.merged_with(command)  # a snapshot of the same thing again (a drag's next move): one entry, not one per move
            else:
                commands.append(command)
            return
        if self._merges_with_top(command):
            top = self._undo_stack[-1]
            first = top.first if isinstance(top, _RunCommand) else top
            command = _RunCommand(command.label, first, command, command.merge_key, command.merge_window_s)
            self._undo_stack.pop()
        self._last_push_time = time.monotonic()
        self._undo_stack.append(command)
        if len(self._undo_stack) > self._max_depth:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self.changed.emit()

    def _merges_with_top(self, command: UndoableCommand) -> bool:
        """A batch opened with a `merge_key` joins the step on top of the stack when that is the same gesture, pushed less than
        `merge_window_s` ago, and nothing was undone since (an empty redo stack)."""
        key = getattr(command, "merge_key", None)
        window = getattr(command, "merge_window_s", None)
        if key is None or window is None or not self._undo_stack or self._redo_stack:
            return False
        top = self._undo_stack[-1]
        return getattr(top, "merge_key", None) is key and time.monotonic() - self._last_push_time <= window

    # -- batching (mirrors the old app's prepare/commit drag pattern) ----

    def begin_batch(self, label: str, *, merge_key: object = None, merge_window_s: float | None = None) -> None:
        """Start coalescing every push() until end_batch() into one entry.
        Nested begin_batch calls raise rather than silently overwriting the
        pending batch - the old app's equivalent bug class (a forgotten
        commit leaving a stale pending snapshot) should fail loudly here
        instead of silently dropping history.

        `merge_key` / `merge_window_s`: the finished batch merges with the step below it when that came from a batch with
        the same key less than `merge_window_s` seconds earlier (a run of arrow-key nudges becomes one step). Only for batches whose
        commands each set a whole state, never a delta (see `_RunCommand`).
        """
        if self._active_batch is not None:
            raise RuntimeError(f"Undo batch '{self._active_batch.label}' is already open.")
        self._active_batch = _BatchCommand(label=label, merge_key=merge_key, merge_window_s=merge_window_s)
        self.changed.emit()  # can_undo/can_redo are False while a gesture is open

    def end_batch(self) -> None:
        """Close the current batch and push it as one undo-stack entry - a
        no-op (not an error) if nothing was actually pushed during the
        batch, so e.g. a drag gesture that didn't end up moving anything
        doesn't leave a useless no-op undo step."""
        batch = self._active_batch
        if batch is None:
            raise RuntimeError("end_batch() called with no open batch.")
        self._active_batch = None
        if batch.commands:
            self.push(batch)  # emits `changed`
        else:
            self.changed.emit()

    def cancel_batch(self) -> None:
        """Discard the current batch without pushing it - e.g. an
        Escape-cancelled drag."""
        self._active_batch = None
        self.changed.emit()

    # -- undo/redo ---------------------------------------------------------

    def undo(self) -> None:
        if not self._undo_stack or self._active_batch is not None or self._held_by:
            return  # nothing to undo, a gesture (drag) is still in progress (undoing now would split it), or held (`hold`)
        command = self._undo_stack.pop()
        self._replaying = True
        try:
            command.undo()
        finally:
            self._replaying = False
        self._redo_stack.append(command)
        self.changed.emit()

    def redo(self) -> None:
        if not self._redo_stack or self._active_batch is not None or self._held_by:
            return
        command = self._redo_stack.pop()
        self._replaying = True
        try:
            command.redo()
        finally:
            self._replaying = False
        self._last_push_time = 0.0  # a redone step never merges with the next one
        self._undo_stack.append(command)
        self.changed.emit()

    # -- query interface (menu/toolbar enable-state) ------------------------

    @property
    def can_undo(self) -> bool:
        return bool(self._undo_stack) and self._active_batch is None and not self._held_by

    @property
    def can_redo(self) -> bool:
        return bool(self._redo_stack) and self._active_batch is None and not self._held_by

    @property
    def undo_label(self) -> str | None:
        return self._undo_stack[-1].label if self._undo_stack else None

    @property
    def redo_label(self) -> str | None:
        return self._redo_stack[-1].label if self._redo_stack else None

    def clear(self) -> None:
        """Wipe all history - e.g. on loading a new dataset, where "undo"
        past the load boundary makes no sense. Also the right call for a
        test's setUp/tearDown when reusing the shared `undo_manager`
        instance across tests, to avoid cross-test history leaking."""
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._active_batch = None
        self._held_by = ""
        self.changed.emit()


# One process-wide instance, matching diagnostics_hub's exact pattern -
# modules import this rather than constructing their own (see module
# docstring for why: undo, like diagnostics, is cross-cutting infrastructure,
# not domain state any one module owns).
undo_manager = UndoManager()
