"""The thread / progress / Cancel wrapper of the session-parts import's jobs: reading the source, merging, OR-ing a mask in, writing a new
session. The work is in `storage/session_parts.py` and `dataset/session_parts_source.py` (pure); this runs one job at a time on a plain
``threading.Thread`` and reports to the status bar's task indicator. Design: `docs/session_parts_import_design_2026-12-22.md`.
"""

from __future__ import annotations

from collections.abc import Callable

from ..progress import throttled
from ..threaded_task import ThreadedTask

TASK_ID = "session_parts_import"

Job = Callable[[Callable[[float, str], None], Callable[[], bool]], object]


class SessionPartsTask(ThreadedTask):
    """``run(label, job, done)``: `job(progress, cancelled)` runs on the thread; `done(result)` runs on the GUI thread and returns the
    message for the task indicator. `completed` carries the job's result; a failure or a cancel ends the run with `failed` / `cancelled`."""

    task_id = TASK_ID
    task_label = "Import session parts"
    thread_name = "session-parts"
    crash_log = "A session-parts import job failed"
    stopped_message = "stopped: the dataset or the session changed"
    expected_errors = (ValueError, OSError)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._done: Callable[[object], str] | None = None  # replaced by each run

    def run(self, label: str, job: Job, done: Callable[[object], str], *, replace_running: bool = False) -> None:
        """``replace_running``: a running job is cancelled and ends now (its result is dropped); else a running job is an error."""
        if replace_running:
            self._supersede_run()
        elif self.is_running():
            raise RuntimeError("A session-parts import job is still running.")
        self.task_label = label
        self._done = done
        self._begin_run()
        self._emit_progress(0.0, f"{label}...")
        cancelled = self._cancel_event.is_set
        progress = throttled(self._emit_progress)
        self._start_thread(lambda: job(progress, cancelled))

    def _on_result(self, result: object) -> tuple[str, object]:
        done = self._done
        return (done(result) if done is not None else ""), result

    def _failure_message(self, error: BaseException) -> str:
        return str(error) if isinstance(error, self.expected_errors) else super()._failure_message(error)
