"""Runs a quick job off the GUI thread where only the **newest** request matters (a settings slider asks again on every move).

At most one job runs; a request that arrives meanwhile waits in a single slot, and a newer one replaces it. When a job ends, the
waiting request (if any) starts, and the ended job's answer is still delivered: it is already out of date but cheap to show, and
the caller recognises it by its serial. No progress, no cancel of a running job (it is short), not a status-bar task; for
long work with progress and Cancel use `threaded_task.ThreadedTask`.

A plain ``threading.Thread`` (never ``QThreadPool``; the inputs may come from an OME-Zarr read). The job's inputs are snapshotted
by the caller into the callable and must not be written to while it runs. Every answer reaches the GUI thread through a queued signal.
Used by the array finder's build (`roi/array_find_task.py`) and the stripe finder (`roi/stripe_find_task.py`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from PyQt6.QtCore import QObject, pyqtSignal

logger = logging.getLogger(__name__)


class NewestRequestRunner(QObject):
    done = pyqtSignal(int, object, str)  # serial, the job's result or None, error text ("" when it worked)

    _finished = pyqtSignal(int, object, object)  # thread -> GUI thread: (serial, result, error)

    def __init__(
        self,
        thread_name: str,
        crash_log: str,
        expected_errors: tuple[type[BaseException], ...] = (),
        parent: QObject | None = None,
    ) -> None:
        """``expected_errors``: raised by the job on purpose; delivered as their own text, without a crash log."""
        super().__init__(parent)
        self._thread_name = thread_name
        self._crash_log = crash_log
        self._expected_errors = expected_errors
        self._thread: threading.Thread | None = None
        self._pending: tuple[int, Callable[[], object]] | None = None
        self._finished.connect(self._on_finished)

    def request(self, serial: int, job: Callable[[], object]) -> None:
        """Run ``job()``; if one is running, it waits (replacing an earlier waiting request)."""
        self._pending = (serial, job)
        if self._thread is None:
            self._start_pending()

    def is_busy(self) -> bool:
        return self._thread is not None or self._pending is not None

    def drop_pending(self) -> None:
        """Forget the waiting request; a running job still delivers its answer."""
        self._pending = None

    def shutdown(self) -> None:
        """The application is quitting: forget the waiting request and wait briefly for the running job."""
        self._pending = None
        thread = self._thread
        if thread is not None:
            thread.join(timeout=5.0)

    def _start_pending(self) -> None:
        pending, self._pending = self._pending, None
        if pending is None:
            return
        serial, job = pending

        def work() -> None:
            result: object = None
            error: BaseException | None = None
            try:
                result = job()
            except BaseException as exc:  # noqa: BLE001 - nothing may escape a thread silently
                error = exc
            self._finished.emit(serial, result, error)

        self._thread = threading.Thread(target=work, name=self._thread_name, daemon=True)
        self._thread.start()

    def _on_finished(self, serial: int, result: object, error: object) -> None:
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=1.0)
        if self._pending is not None:
            self._start_pending()  # a newer request arrived meanwhile; this answer is still delivered below
        if error is None:
            self.done.emit(serial, result, "")
        elif isinstance(error, self._expected_errors):
            self.done.emit(serial, None, str(error))
        else:
            logger.error("%s", self._crash_log, exc_info=error)
            self.done.emit(serial, None, f"Unexpected error: {error}")
