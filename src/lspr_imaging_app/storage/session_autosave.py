"""Debounced session autosave - the trigger layer `storage/session.py`
deliberately doesn't own (built 2026-09-23).

`save_session`/`load_session` were built the day before with nothing calling
them: no autosave, no save-on-close, no load-on-open. This is that wiring,
kept out of `session.py` because that file is Qt-free on purpose (it takes
and returns plain dataclasses so a test can drive it without a
`QApplication`), and a debounce needs a `QTimer`.

**The policy, ported from the old app** (`gui/main_window.py`'s
`_processing_state_save_timer` and `SessionStateManager
.save_processing_state_for_dataset`), including its interval and its
reasoning:

- **Coalesce edits, don't save per edit.** A single ROI drag, key-repeat
  nudge or brush stroke emits a change signal per step. Writing the session
  on each one puts a real disk write in the middle of an interaction; one
  write a couple of seconds after the user stops is indistinguishable in
  outcome and invisible in feel. This is an evaluation app working from data
  it never mutates, so a burst of edits collapsing into one write loses
  nothing - unlike the acquisition app, where CLAUDE.md's lossless rule
  forbids exactly this kind of coalescing for raw data.
- **2500 ms**, the same interval the old app settled on, for the same
  reason: seconds rather than milliseconds, because the timeout fires the
  real write.
- **Checkpoints bypass the debounce.** A dataset switch, a session load and
  application quit each need the file on disk *before* the next thing
  happens, so those call `flush()` rather than `schedule()`.

**Two things here that the old app does differently, both deliberate:**

1. **A plain dirty flag, not a content signature.** The old app rebuilds the
   whole payload and compares it against the last-written one to decide
   whether to skip a save - it has to, because its save triggers fire
   whether or not anything really changed, and rebuilding that payload is
   itself measured in seconds on a real dataset. Here a save is only ever
   scheduled by a module's own change signal, so "was anything scheduled
   since the last successful write" answers the same question for free. The
   trade-off is that a change signal that carries no real change still costs
   one write; that is a cheap wrong answer, where rebuilding a payload to
   find out is an expensive right one.
2. **The write runs on its own thread** (2026-10-17). It used to run on the
   GUI thread ("needs a real measurement first"); the measurement
   (`docs/session_autosave_blocking_analysis_2026-10-17.md`) showed 3-4 s
   freezes with ~400 masks, and the maintainer's rule is that saving has no
   reason to be on the GUI thread. The split:

   - **GUI thread** (when the debounce fires): read every module's state and
     `prepare_session` it into plain, copied data - milliseconds, and the only
     moment the modules are touched. Several module queries hand out live
     mutable objects, so this must not move to the worker.
   - **Worker thread** (`_WriteWorker`, a plain `threading.Thread`, never a
     `QThreadPool`): the PNG and JSON file work. One thread, so writes never
     overlap and the atomic JSON replace keeps its meaning. Requests are kept
     *per root*, newest wins: an edit made while a write runs replaces the
     request waiting behind it, but a request for another dataset's root is never
     replaced by this one's (the dataset-switch flush must still land in the old
     folder).
   - **Back on the GUI thread**: a failed write comes back through a queued
     signal and is reported exactly as before (`save_failed`, dirty flag kept).

   `flush()` (quit, tests) still means "on disk when I return" and waits.
   `set_root()` no longer waits: its flush is handed over and the root switches at
   once; whoever is about to *read* that root's session back calls
   `wait_until_written(root)` first (`app_wiring/session.wire_session_coordinator`).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ..frame_naming import FrameNamingScheme
from ..applog import log_event, timed
from .session import NewerSessionError, PreparedSession, SessionState, SessionWriter, prepare_session

logger = logging.getLogger(__name__)

AUTOSAVE_DEBOUNCE_MS = 2500
"""See the module docstring - the old app's own interval, kept."""

HOLD_RECHECK_MS = 500
"""While a background task runs, a save that is due waits and looks again this often (see `SessionAutosave.set_busy_check`)."""

MAX_HOLD_S = 60.0
"""The longest a due save waits for background tasks, counted from the first wait. Safety net: a task that never reports its end (or a scan of an hour)
must not leave edits unsaved for that long; after this the save goes ahead while the task runs. Quit and dataset switches never wait at all."""

FLUSH_TIMEOUT_S = 120.0
"""How long `flush()` (quit) waits for a running write before giving up with a warning. Generous: a first save of
hundreds of masks takes seconds; this only bounds a write that is stuck."""


class _WriteWorker:
    """One background thread that runs session writes one after another (see the module docstring, point 2).

    Pending requests are kept per root, oldest root first; submitting for a root that already waits replaces that request
    (its newer state includes the older one's edits) and keeps its place in the queue. The thread starts with the first
    request and is a daemon, so a stuck write can never keep the process from exiting; `close()` stops it politely."""

    def __init__(
        self,
        write: Callable[[Path, PreparedSession], object],
        on_done: Callable[[Path, BaseException | None], None],
    ) -> None:
        self._write = write
        self._on_done = on_done
        self._cond = threading.Condition()
        self._pending: dict[Path, PreparedSession] = {}
        self._busy_root: Path | None = None
        self._closing = False
        self._thread: threading.Thread | None = None

    def submit(self, root: Path, prepared: PreparedSession) -> None:
        with self._cond:
            self._pending[root] = prepared
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="session-autosave", daemon=True)
                self._thread.start()
            self._cond.notify_all()

    def _has_work(self, root: Path | None) -> bool:
        if root is None:
            return bool(self._pending) or self._busy_root is not None
        return root in self._pending or self._busy_root == root

    def wait_idle(self, timeout_s: float | None = None, root: Path | None = None) -> bool:
        """Block until nothing is pending or running (for *root* only, when given). ``False`` on timeout."""
        with self._cond:
            return self._cond.wait_for(lambda: not self._has_work(root), timeout_s)

    def close(self, timeout_s: float = 5.0) -> None:
        with self._cond:
            self._closing = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout_s)

    def _run(self) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._pending or self._closing)
                if not self._pending:
                    return  # closing, and nothing left to write
                root = next(iter(self._pending))
                prepared = self._pending.pop(root)
                self._busy_root = root
            error: BaseException | None = None
            try:
                self._write(root, prepared)
            except Exception as exc:  # noqa: BLE001 - reported on the GUI thread; the worker must survive it
                error = exc
            try:
                self._on_done(root, error)
            finally:
                with self._cond:
                    self._busy_root = None
                    self._cond.notify_all()


class SessionAutosave(QObject):
    """Turns "something changed" signals into at most one session write per
    `AUTOSAVE_DEBOUNCE_MS` of activity, and runs that write off the GUI thread.

    Takes `capture`/`naming` as callables rather than module references, the
    same convention `ImageRenderer` follows (the former `AnalysisEngine` did too): this class
    then holds no module state of its own and a test can drive it with two
    plain functions. Both are called on the GUI thread only.

    `write(root, prepared)` is what the worker thread runs (default: a `SessionWriter`).

    `save_failed(message)` is emitted (on the GUI thread) whenever a write fails (disk full, locked
    file, permissions) so the app can tell the user: a failure that only
    reaches the log leaves them believing their ROIs and masks are on disk.
    """

    save_failed = pyqtSignal(str)
    not_saving_changed = pyqtSignal(str)
    """Why this session is not being saved (a read that failed, a session open elsewhere, a newer build's file), or "" when it is
    (2026-12-17, `docs/session_save_load_audit_2026-12-17.md` S8). For a mark that stays on screen as long as it is true: before, the
    user was told once and an hour of edits afterwards went unsaved without a sign."""
    _failure_pending = pyqtSignal()  # emitted by the worker thread, so Qt queues the delivery to the GUI thread

    def __init__(
        self,
        capture: Callable[[], SessionState],
        naming: Callable[[], FrameNamingScheme],
        *,
        write: Callable[[Path, PreparedSession], object] | None = None,
        interval_ms: int = AUTOSAVE_DEBOUNCE_MS,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._capture = capture
        self._naming = naming
        # Kept, not just its bound `write`: `seed_mask_versions` needs the writer itself. A test or another
        # caller that injects its own `write` gets no writer here, and seeding is then a no-op.
        self._writer = SessionWriter() if write is None else None
        self._write = write if write is not None else self._writer.write
        self._root: Path | None = None
        self._enabled = True
        self._not_saving_reason = ""  # `set_root(enabled=False, reason=...)`: why this root is not saved
        self._discarded = False  # an edit arrived while this root is not saved (`has_unsaved_changes`)
        self._last_failure = ""  # the last failed write's message for this root, "" after a good one
        self._dirty = False
        self._suspended = False
        self._busy: Callable[[], bool] | None = None  # `set_busy_check`
        self._held_since: float | None = None  # time.monotonic() of the first wait of the save that is due; None = not waiting
        self._failures: deque[tuple[Path, BaseException]] = deque()  # appended by the worker, drained on the GUI thread
        self._worker = _WriteWorker(lambda root, prepared: self._write(root, prepared), self._on_write_done)
        self._failure_pending.connect(self._drain_failures)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(int(interval_ms))
        self._timer.timeout.connect(self._on_debounce)
        self._hold_timer = QTimer(self)  # looks again while the save waits for a background task (a second timer: `QTimer.start(ms)` would change the debounce's interval)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.setInterval(HOLD_RECHECK_MS)
        self._hold_timer.timeout.connect(self._on_debounce)

    # -- which dataset is being saved --------------------------------------

    def root(self) -> Path | None:
        """The dataset folder being autosaved into, or `None` when nothing
        is loaded and every `schedule()` is a no-op."""
        return self._root

    def set_root(self, root: Path | None, *, enabled: bool = True, reason: str = "") -> None:
        """Point this at a dataset's folder, **handing over anything still
        pending for the previous one first** (it is written in the background, into the previous folder).

        Without that hand-over, switching datasets within the debounce window
        would either lose the last edits to the old dataset or - worse -
        write them into the new dataset's folder, since the pending timer
        holds no root of its own.

        `enabled=False` accepts the root but refuses to ever write to it.
        That is for one specific case: a session file that exists but could
        not be read (corrupt, or a schema this build doesn't know). The
        modules are then sitting at defaults, which is *not* what that file
        describes, so autosaving would overwrite a recoverable file with
        blank state - the one genuinely destructive thing this class could
        do.

        `reason` says why (shown for as long as this root is not saved, `not_saving_changed`); it is required with ``enabled=False``. The
        other cases since 2026-12-17: a session open in another copy of the app (read-only), and a file of a newer build."""
        if root is not None and not enabled and not reason:
            raise ValueError("a root that is not saved needs a reason the user can read")
        self._timer.stop()
        self._hold_timer.stop()
        self._save_now()
        self._root = None if root is None else Path(root)
        self._enabled = enabled
        self._dirty = False
        self._discarded = False
        self._last_failure = ""
        reason = reason if root is not None and not enabled else ""
        if reason != self._not_saving_reason:
            self._not_saving_reason = reason
            self.not_saving_changed.emit(reason)

    def not_saving_reason(self) -> str:
        """Why the current root is not saved, or "" (saved normally, or no root)."""
        return self._not_saving_reason

    def has_unsaved_changes(self) -> bool:
        """True when an edit of the current root is not on disk and will not get there by itself: a write failed (`last_problem`), or the
        root is not saved and was edited. For the check before the window closes (S7)."""
        if self._root is None:
            return False
        return self._discarded or (self._dirty and bool(self._last_failure))

    def last_problem(self) -> str:
        """What keeps the current root's edits from disk, for the user: the not-saving reason or the last failed write's message."""
        return self._not_saving_reason or self._last_failure

    def seed_mask_versions(self, root: Path, state: SessionState) -> None:
        """Tell the writer which mask file each change in `state` was loaded from, so the first save after a load
        does not read all of them back (`SessionWriter.seed`: 5-11 s with 411 masks). Call it right after
        applying a loaded session; a state with no `mask_versions` (one captured from the modules) seeds nothing,
        which leaves the writer exactly as it was."""
        if self._writer is not None and state.mask_versions:
            self._writer.seed(root, self._naming(), state.mask_versions)

    # -- the debounce ------------------------------------------------------

    def schedule(self, *_args: object) -> None:
        """Note that something changed and (re)start the debounce. Takes
        `*_args` so it can be connected straight to any module's change
        signal without a lambda per connection."""
        if self._suspended or self._root is None:
            return
        if not self._enabled:
            self._discarded = True  # not saved, and the user is about to lose it: the close check asks (`has_unsaved_changes`)
            return
        self._dirty = True
        self._hold_timer.stop()  # a new edit starts the debounce again; the wait for a task (if any) resumes when it elapses
        self._timer.start()

    def set_busy_check(self, busy: Callable[[], bool] | None) -> None:
        """**Save after the computations, not during them** (2026-11-26). ``busy()`` says whether a background task is running (the app passes
        ``TaskIndicator.has_running``: every fit, scan, export, load and check that reports there). When the debounce elapses while it is,
        the save waits and looks again every `HOLD_RECHECK_MS`, up to `MAX_HOLD_S`. Why: the capture runs on the GUI thread (0.2-0.7 s) and the write holds
        the interpreter lock for most of its 0.7-0.9 s (a 44 MB JSON); landing in the middle of a Sensorgram run they added 1-2 s to it (measured: the pool's
        threads waited up to 0.7 s for the lock). Checkpoints (`flush`, `set_root`: quit, dataset switch) never wait. ``None`` = never wait (the default)."""
        self._busy = busy

    def _is_busy(self) -> bool:
        if self._busy is None:
            return False
        try:
            return bool(self._busy())
        except Exception:  # noqa: BLE001 - a broken check must never be a reason not to save: fail open
            logger.warning("Session autosave: the busy check failed; saving without waiting", exc_info=True)
            return False

    def _on_debounce(self) -> None:
        """The debounce elapsed (or a wait is being re-checked): save now, unless a background task is running and the wait is not used up."""
        if self._dirty and self._is_busy():
            now = time.monotonic()
            if self._held_since is None:
                self._held_since = now
                log_event(logger, "session.autosave_held", logging.DEBUG)
            if now - self._held_since < MAX_HOLD_S:
                self._hold_timer.start()
                return
            log_event(logger, "session.autosave_hold_expired", logging.INFO, max_hold_s=MAX_HOLD_S)  # saving while the task still runs
        self._save_now()

    def flush(self) -> bool:
        """Write now, if anything is pending, and **return once it is on disk**. Safe to call when nothing is
        loaded or nothing changed - both are no-ops, which is what makes it
        safe to hang off `aboutToQuit` unconditionally.

        Returns True when nothing of the current root is left unsaved (`has_unsaved_changes`)."""
        started = time.perf_counter()
        self._timer.stop()
        self._hold_timer.stop()
        self._save_now()
        self.wait_until_written()
        elapsed_ms = (time.perf_counter() - started) * 1000
        if elapsed_ms >= 50.0:  # at quit this is part of the close time (quit_timing.py); nothing is logged for the usual no-op
            log_event(logger, "session.autosave_flush", logging.INFO, dur_ms=round(elapsed_ms, 1))
        return not self.has_unsaved_changes()

    def wait_until_written(self, root: Path | None = None, timeout_s: float = FLUSH_TIMEOUT_S) -> bool:
        """Block until every write already handed over is finished (those for *root* only, when given) and report any
        failure. Returns at once when nothing is running, which is the usual case.

        For code that is about to read a session folder back (loading a session) or to end the process (quit)."""
        finished = self._worker.wait_idle(timeout_s, None if root is None else Path(root))
        if not finished:
            logger.warning("Session autosave: a write was still running after %.0f s", timeout_s)
        self._drain_failures()
        return finished

    def close(self) -> None:
        """Finish what is queued and stop the worker thread (tests; the app just exits - the thread is a daemon)."""
        self.flush()
        self._worker.close()

    def _save_now(self) -> None:
        """Debounce fired (or a checkpoint): capture on this (GUI) thread, hand the copy to the worker."""
        if not self._dirty or self._root is None or not self._enabled:
            return
        root = self._root
        self._hold_timer.stop()  # a re-check still pending has nothing left to wait for
        held_ms = None if self._held_since is None else round((time.monotonic() - self._held_since) * 1e3)  # how long it waited for tasks (None = not at all)
        self._held_since = None
        try:
            with timed(logger, "session.capture", root=root.name) as t:
                prepared = prepare_session(self._capture(), self._naming())
                t.set(masks=len(prepared.mask_changes))
                if held_ms is not None:
                    t.set(held_ms=held_ms)
        except Exception as exc:  # noqa: BLE001 - reported through `_report_failure`; `_dirty` stays set so the next edit retries
            # A failed capture must not take the application down, and must not be
            # silent either. `_dirty` stays set, so the next edit or the quit flush tries again.
            self._report_failure(root, exc)
            return
        self._dirty = False  # handed over; a failed write sets it again (`_report_failure`)
        self._worker.submit(root, prepared)

    # -- the worker's results ----------------------------------------------

    def _on_write_done(self, root: Path, error: BaseException | None) -> None:
        """Runs on the worker thread. A success clears the last failure (a plain assignment of a str); a failure is queued for the GUI thread."""
        if error is None:
            if root == self._root:
                self._last_failure = ""
            return
        self._failures.append((root, error))
        try:
            self._failure_pending.emit()
        except RuntimeError:  # the Qt object is already gone (the app is closing): the failure was logged by nobody else, so log it
            logger.error("Session autosave failed for %s while closing", root, exc_info=(type(error), error, error.__traceback__))

    def _drain_failures(self) -> None:
        while True:
            try:
                root, error = self._failures.popleft()
            except IndexError:
                return
            self._report_failure(root, error)

    def _report_failure(self, root: Path, error: BaseException) -> None:
        """Log it *and* tell the user (`save_failed`). The change stays pending for the root being saved, so the
        next edit or the quit flush tries again rather than treating a failed write as a completed one.

        A session saved by a newer build (`NewerSessionError`) is a refusal, not an accident: said as it is, without the
        traceback and without "will retry" (every retry is refused the same way until the app is updated)."""
        if isinstance(error, NewerSessionError):
            logger.warning("Session autosave refused for %s: %s", root, error)
            if root == self._root:
                self._dirty = True
                self._last_failure = f"Session not saved: {error}"
            self.save_failed.emit(f"Session not saved: {error}")
            return
        logger.error("Session autosave failed for %s", root, exc_info=(type(error), error, error.__traceback__))
        if root == self._root:
            self._dirty = True
            self._last_failure = f"Session not saved: {error}"
            self.save_failed.emit(f"Session not saved: {error} - will retry on the next change and when the app closes.")
        else:
            self.save_failed.emit(f"Session in {root.name} not saved: {error}")

    @contextmanager
    def suspended(self) -> Iterator[None]:
        """Ignore change signals for the duration - for a session *restore*,
        which necessarily emits from every module it touches.

        Leaves the state clean on exit rather than merely un-suspending:
        what is in memory after a restore is exactly what was just read off
        disk, so there is nothing to write back. Suppressing the writes but
        leaving the dirty flag set would make the very next quit re-save an
        identical file. Any edit pending from *before* the restore is
        dropped with it, which is correct - the restore replaced whatever
        that edit was made to."""
        previous_suspended = self._suspended
        self._suspended = True
        self._timer.stop()
        self._hold_timer.stop()
        self._held_since = None
        try:
            yield
        finally:
            self._suspended = previous_suspended
            self._dirty = False
