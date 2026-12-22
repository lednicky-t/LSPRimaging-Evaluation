"""The thread / signal / Cancel wrapper that every long-running task shares.

A task only says *what* to compute and *what to do with the result*; cancelling, the stale-result rule and the "exactly one
``task_finished`` per run" promise live here, once:

- ``start()`` (the subclass's own signature) checks its inputs, calls ``_begin_run()`` and then ``_start_thread(compute)``;
  ``compute()`` runs on a **plain ``threading.Thread``** (never ``QThreadPool``: it may read OME-Zarr, see ``CLAUDE.md``) and
  touches no module. It reads the run's cancel flag as ``self._cancel_event.is_set`` (a fresh flag per run).
- ``_on_result(result)`` runs back on the GUI thread, installs the result and returns ``(message, summary)``; the summary goes out
  as ``completed``. It may raise `TaskRefused` to end the run as a failure without installing anything.
- Errors the computation raises on purpose (a "nothing found" kind of answer) are listed in ``expected_errors``: they end the run as
  failed with their own text and no crash log. Anything else is logged as a crash.

The signals are the app-wide task-indicator shapes (``panels/task_indicator.py``): ``task_progress(task_id, label, fraction,
message)`` and ``task_finished(task_id, outcome, message)``, the latter exactly once per run, after success, failure or cancel alike.

**A run belongs to the dataset and session it started in** (scan audit A1): ``invalidate()`` cancels a running task and makes a
result that still arrives be dropped (ends as cancelled); ``abandon(reason)`` does the same but ends the run as failed with
``reason``, for a caller that knows the result would be wrong for the images now (a rotate / flip / crop).

**A new request may replace a running one** (``_supersede_run()``): the running run ends at once as cancelled and its late result
is ignored (each run has a number; a result carrying an old number is dropped).

**A finished result may have to wait** (``_may_install_now()``): when it returns False the result is held, the run still counts as
running, and the subclass calls ``_retry_held()`` when the condition may have changed (the chromatic task waits for an open undo
batch to close). Cancel, ``invalidate`` and ``abandon`` drop a held result.

For a quick job where only the newest request matters (a slider drag), use `newest_request.NewestRequestRunner` instead.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from PyQt6.QtCore import QObject, pyqtSignal

from .progress import Cancelled


_SLOW_QUIT_MS = 50.0  # a task that needs longer than this to stop at quit is logged
_NOTHING = object()  # "no held result" (a result may itself be None)


class TaskRefused(Exception):
    """Raised by ``_on_result`` when the finished work must not be installed; the text is shown to the user as the failure."""


class ThreadedTask(QObject):
    task_progress = pyqtSignal(str, str, float, str)  # task_id, label, fraction 0..1, message
    completed = pyqtSignal(object)  # the summary `_on_result` returned
    failed = pyqtSignal(str)  # readable message
    cancelled = pyqtSignal()
    running_changed = pyqtSignal(bool)
    task_finished = pyqtSignal(str, str, str)  # task_id, outcome ("completed" | "failed" | "cancelled"), message; once per run

    # Internal: thread -> GUI thread hand-off: the run's number, then the result or the error (never both).
    _finished = pyqtSignal(int, object, object)

    task_id = ""
    task_label = ""
    thread_name = "task"
    crash_log = "The task crashed"
    stopped_message = "stopped: the dataset changed"  # shown for a run that `invalidate` made stale
    expected_errors: tuple[type[BaseException], ...] = ()  # raised on purpose by the computation: failed with their own text, no crash log

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._log = logging.getLogger(type(self).__module__)
        self._running = False
        self._thread: threading.Thread | None = None
        self._cancel_event = threading.Event()
        self._generation = 0  # bumped by `invalidate` / `abandon`; a run whose number is not the current one has lost its place
        self._run_generation = 0
        self._stale_end: tuple[str, str] = ("cancelled", self.stopped_message)  # how a run made stale ends (outcome, message)
        self._run_serial = 0  # the number of the newest run; a result carrying another number belongs to a replaced run
        self._held: object = _NOTHING
        self._finished.connect(self._on_finished)

    def is_running(self) -> bool:
        """A run is going on: its thread works, or its result is held (``_may_install_now``)."""
        return self._running

    def cancel(self) -> None:
        self._cancel_event.set()
        if self._is_holding():
            self._drop_held("cancelled", "")

    def invalidate(self) -> None:
        """The dataset or the session changed under a running task: whatever it finds no longer belongs here. Cancels it and makes
        sure that a result which still arrives (it may finish before it notices) is dropped, not installed."""
        if self._running:
            self._log.info("%s is stopped: the dataset or the session changed", self.task_label)
        self._make_stale("cancelled", self.stopped_message)

    def abandon(self, reason: str) -> None:
        """The images changed under the run in a way that makes its result wrong: stop it and end it as **failed** with ``reason``
        (so the user knows to run again) instead of installing it. A no-op when nothing runs."""
        if not self._running:
            return
        self._log.info("%s is stopped: %s", self.task_label, reason)
        self._make_stale("failed", reason)

    def shutdown(self) -> None:
        """Application is quitting: stop the thread and wait briefly, so it never emits into a widget Qt is tearing down."""
        self._cancel_event.set()
        thread = self._thread
        if thread is not None:
            started = time.perf_counter()
            thread.join(timeout=5.0)
            waited_ms = (time.perf_counter() - started) * 1000
            if waited_ms >= _SLOW_QUIT_MS:  # the close is timed in `quit_timing.py`; a slow join says which task held it up
                self._log.info("%s took %.0f ms to stop at quit%s", self.task_label, waited_ms, " (still running)" if thread.is_alive() else "")

    # -- for subclasses ------------------------------------------------------------------------------------------------------

    def _emit_progress(self, fraction: float, message: str) -> None:
        self.task_progress.emit(self.task_id, self.task_label, fraction, message)

    def _begin_run(self) -> None:
        """Call from ``start()`` once the inputs are accepted (GUI thread)."""
        self._cancel_event = threading.Event()  # a fresh flag: a replaced run still running keeps its own, set one
        self._run_generation = self._generation
        self._running = True
        self.running_changed.emit(True)

    def _supersede_run(self) -> None:
        """A new request replaces the running run (call before ``_begin_run``): the running run is cancelled and ends now, as
        cancelled; its result, if it still arrives, is ignored. A no-op when nothing runs."""
        if not self._running:
            return
        self._cancel_event.set()
        self._run_serial += 1  # the replaced run's result no longer matches
        self._held = _NOTHING
        thread = self._thread
        if thread is not None:
            thread.join(timeout=5.0)
        self._stop_running()
        self._report("cancelled", "")

    def _start_thread(self, compute: Callable[[], object]) -> None:
        self._run_serial += 1
        serial = self._run_serial

        def work() -> None:
            result: object = None
            error: BaseException | None = None
            try:
                result = compute()
            except BaseException as exc:  # noqa: BLE001 - nothing may escape a thread silently
                error = exc
            self._finished.emit(serial, result, error)

        self._thread = threading.Thread(target=work, name=self.thread_name, daemon=True)
        self._thread.start()

    def _on_result(self, result: object) -> tuple[str, object]:
        """GUI thread: install ``result``; return ``(message for the task indicator, summary for ``completed``)``."""
        raise NotImplementedError

    def _may_install_now(self) -> bool:
        """GUI thread: whether a finished result may be installed now; False holds it until ``_retry_held()`` finds it may."""
        return True

    def _retry_held(self) -> None:
        """Install a held result if ``_may_install_now()`` allows it now (call when the condition may have changed)."""
        if not self._is_holding() or not self._may_install_now():
            return
        result, self._held = self._held, _NOTHING
        try:
            self._stop_running()
            self._install(result)
        finally:
            self._after_run()

    def _failure_message(self, error: BaseException) -> str:
        return f"Unexpected error: {error}"

    def _release(self) -> None:
        """Called when the run is over, whatever it ended in; drop what only this run needed. Runs **before** ``_on_result``:
        keep here nothing that ``_on_result`` reads."""

    def _stop_running(self) -> None:
        self._running = False
        self._thread = None
        self._release()
        self.running_changed.emit(False)

    def _report(self, outcome: str, message: str) -> None:
        self.task_finished.emit(self.task_id, outcome, message)
        if outcome == "cancelled":
            self.cancelled.emit()
        elif outcome == "failed":
            self.failed.emit(message)

    def _report_crash(self, error: BaseException, message: str) -> None:
        self._log.error("%s", self.crash_log, exc_info=error)
        self._report("failed", message)

    def _after_run(self) -> None:
        """Called last, once everything about a finished run has been reported (so a task may start its next run here)."""

    # -- internals -------------------------------------------------------------------------------------------------------------

    def _is_holding(self) -> bool:
        return self._held is not _NOTHING

    def _make_stale(self, outcome: str, message: str) -> None:
        self._generation += 1
        self._stale_end = (outcome, message)
        if self._running:
            self._cancel_event.set()
            if self._is_holding():
                self._drop_held(outcome, message)

    def _drop_held(self, outcome: str, message: str) -> None:
        self._held = _NOTHING
        try:
            self._stop_running()
            self._report(outcome, message)
        finally:
            self._after_run()

    def _install(self, result: object) -> None:
        try:
            message, summary = self._on_result(result)
        except TaskRefused as refused:
            self._report("failed", str(refused))
            return
        self._report("completed", message)
        self.completed.emit(summary)

    # -- back on the GUI thread ----------------------------------------------------------------------------------------------

    def _on_finished(self, serial: int, result: object, error: object) -> None:
        if serial != self._run_serial:
            return  # a run that a newer one replaced: it was reported when it was replaced
        ended = True
        try:
            ended = self._handle_finished(result, error)
        finally:
            if ended:
                self._after_run()

    def _handle_finished(self, result: object, error: object) -> bool:
        """Returns False when the result is held (the run is not over yet)."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout=1.0)
        if self._run_generation != self._generation:  # the images changed (`invalidate` / `abandon`): drop it, whatever it ended in
            self._stop_running()
            self._report(*self._stale_end)
            return True
        if isinstance(error, Cancelled):
            self._stop_running()
            self._report("cancelled", "")
            return True
        if isinstance(error, self.expected_errors):
            self._stop_running()
            self._report("failed", str(error))
            return True
        if isinstance(error, BaseException):
            self._stop_running()
            self._report_crash(error, self._failure_message(error))
            return True
        if not self._may_install_now():
            self._thread = None  # the thread is done; the run goes on until the result is installed or dropped
            self._held = result
            return False
        self._stop_running()
        self._install(result)
        return True
