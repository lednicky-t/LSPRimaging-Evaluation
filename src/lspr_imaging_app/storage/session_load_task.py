"""Reads a session from disk off the GUI thread. The pure part is `session.load_session`; this is the thread / progress /
Cancel wrapper the rule in CLAUDE.md asks for ("Heavy work reports progress and can be cancelled"), with the same signals as the other
tasks (`task_progress`, `task_finished` for the status bar's task indicator).

**Why** (maintainer rule: file I/O has no business on the GUI thread): a session with hundreds of masks takes seconds to
read (411 PNGs: about 4 s after the decode got its thread pool), and the window was frozen for all of it each time a dataset opened.

**When things happen** (`app_wiring/session.wire_session_coordinator`)

1. The active session changes. The modules are reset to a blank session at once, so nothing of the previous session lingers, and
   **autosave stays off for the new root**: a blank state must never be written over the saved one.
2. ``load(root)`` reads the session on one plain ``threading.Thread`` (the PNG decode has its own small pool inside it). The window stays
   alive, and the status bar says what is being read.
3. Back on the GUI thread, ``completed`` hands the `LoadedSession` over; the app applies it and switches autosave on for the root.
   A load that fails or is cancelled leaves autosave off for that session (``ended`` says so), so the file on disk is never replaced
   by the blank state; the failure text is shown in the status bar (before this, a failed read was only written to the log).

**Parts that could not be read** (`docs/session_save_load_audit_2026-12-17.md` B3, maintainer D1): when the read left
something out (`SessionState.load_notes`), this thread also copies the file as it was read (`session.keep_copy_as_read`) before
anything can save over it, and ``completed`` carries the notes and the copy so the app can say what was left out and where the copy is.

**A session made in another pixel grid** (`docs/measured_area_reader_crop_2026-12-25.md`): ``load(root, grid)`` takes the dataset's grid
(`pixel_grid.py`). When the session was made in another window of the stored planes (a file from before schema 1.26 on a padded OME-Zarr
export), this thread first keeps a copy of the file (`BEFORE_GRID_MOVE_PREFIX`), then moves the session onto the grid once
(`session_grid.move_session`); ``completed`` carries the move so the app can say so. A copy that cannot be made fails the load: the move is
never saved without the way back.

A second ``load`` while one is running stops the first and starts after it has ended; a result that belongs to a session that has
been left since is dropped by `ThreadedTask` and never applied.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal

from ..pixel_grid import PixelGrid
from ..progress import throttled
from ..threaded_task import ThreadedTask
from .session import BEFORE_GRID_MOVE_PREFIX, SessionState, keep_copy_as_read, keep_session_copy, load_session
from .session_grid import GridMove, check_same_planes, move_session, source_grid

logger = logging.getLogger(__name__)

TASK_ID = "session_load"
TASK_LABEL = "Loading session"


@dataclass(frozen=True)
class LoadedSession:
    root: Path
    state: SessionState | None  # None: there was no session file after all
    copy_as_read: Path | None = None  # the copy of a file that was read with parts left out (`keep_copy_as_read`); None: none made
    grid_move: GridMove | None = None  # the session was moved onto the dataset's pixel grid (`GridMove.moved`); None: not moved
    copy_before_move: Path | None = None  # the copy of the file before that move (`BEFORE_GRID_MOVE_PREFIX`)

_READ_SHARE = 0.9  # of the progress bar, when the session is moved after it is read


def _read(root: Path, grid: PixelGrid | None, progress, cancelled) -> tuple[SessionState | None, Path | None, GridMove | None, Path | None]:
    """The worker's job: read the session; when parts were left out, keep the file as read (a copy that cannot be made is logged and
    said: the load itself still counts); when it was made in another pixel grid than ``grid``, keep a copy and move it (a copy that
    cannot be made raises: the load fails and the file stays as it is)."""
    state = load_session(root, progress=None if progress is None else (lambda f, t: progress(f * _READ_SHARE, t)), cancelled=cancelled)
    copy = None
    if state is not None and state.load_notes:
        try:
            copy = keep_copy_as_read(root)
        except OSError:
            logger.exception("Could not keep a copy of the session file of %s as it was read", root)
    if state is None or grid is None:
        return state, copy, None, None
    source = source_grid(state, grid.plane_shape)
    if source == grid:
        return move_session(state, grid).state, copy, None, None  # already there: only stamped
    check_same_planes(source, grid)  # another dataset's session: the load fails before anything is copied
    backup = keep_session_copy(root, BEFORE_GRID_MOVE_PREFIX)
    move = move_session(state, grid,
                        None if progress is None else (lambda f, t: progress(_READ_SHARE + f * (1.0 - _READ_SHARE), t)), cancelled)
    logger.info("Session %s moved from pixel grid %s to %s (raw shift %s px); copy before the move: %s",
                root.name, move.source, move.target, move.shift, backup)
    return move.state, copy, move, backup


class SessionLoadTask(ThreadedTask):
    ended = pyqtSignal(object, str)  # root, outcome ("completed" | "failed" | "cancelled"); every run, a dropped one included

    task_id = TASK_ID
    task_label = TASK_LABEL
    thread_name = "session-load"
    crash_log = "The session could not be read"
    stopped_message = "stopped: another session was opened"

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._root: Path | None = None  # the session the current (or just ended) run reads
        self._queued: tuple[Path, PixelGrid | None] | None = None

    def load(self, root: Path, grid: PixelGrid | None = None) -> None:
        """Read the session of `root` (GUI thread) and move it onto the dataset's pixel `grid` when it was made in another (None: no
        move). Stops a load that is still running and starts this one when it has ended."""
        root = Path(root)
        if self._running:
            self._queued = (root, grid)
            self.invalidate()
            return
        self._begin(root, grid)

    def discard(self) -> None:
        """The session being loaded is no longer wanted (another one is opening, or the dataset was closed)."""
        self._queued = None
        self.invalidate()

    def _begin(self, root: Path, grid: PixelGrid | None) -> None:
        self._root = root
        self._begin_run()
        self._start_thread(lambda: _read(root, grid, throttled(self._emit_progress), self._cancel_event.is_set))

    def _failure_message(self, error: BaseException) -> str:
        return f"The session could not be read: {error}. Autosave is off for this session so its file is not overwritten."

    def _on_result(self, result: object) -> tuple[str, object]:
        assert self._root is not None
        state, copy, move, backup = result  # from `_read`
        text = "no saved session" if state is None else f"{len(state.mask_changes)} masks, {len(state.rois)} ROIs"
        if state is not None and state.load_notes:
            text += f"; {len(state.load_notes)} part(s) could not be read and were left out"
        if move is not None:
            text += f"; moved by {move.shift[0]}, {move.shift[1]} px onto the measured area"
        return text, LoadedSession(self._root, state, copy, move, backup)

    def _report(self, outcome: str, message: str) -> None:
        if outcome == "cancelled" and not message:
            message = "The session was not loaded. Autosave is off for this session so its file is not overwritten."
        super()._report(outcome, message)
        self.ended.emit(self._root, outcome)

    def _after_run(self) -> None:
        if self._queued is not None:
            (root, grid), self._queued = self._queued, None
            self._begin(root, grid)
