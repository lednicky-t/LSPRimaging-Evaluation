"""The thread / progress / Cancel wrapper of the three package jobs (2026-12-15): session package, dataset package, session import.
The work itself is in `storage/session_package.py` and `dataset/packages.py` (pure); this only runs one of them on a plain
``threading.Thread`` (a dataset package reads OME-Zarr files: never a ``QThreadPool``) and reports to the task indicator.
One job at a time. Design: `docs/packages_2026-12-15.md`.
"""

from __future__ import annotations

from collections.abc import Callable

from ..progress import throttled
from ..storage.package_files import PackageError
from ..threaded_task import ThreadedTask

TASK_ID = "packages"

Job = Callable[[Callable[[float, str], None], Callable[[], bool]], object]


class PackageTask(ThreadedTask):
    """``run(label, job, done)``: `job(progress, cancelled)` runs on the thread; `done(result)` runs on the GUI thread and returns the
    message for the task indicator. `completed` carries the job's result."""

    task_id = TASK_ID
    task_label = "Package"
    thread_name = "package"
    crash_log = "A package job failed"

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._done: Callable[[object], str] | None = None  # replaced by each run; not cleared in `_release` (runs before `_on_result`)

    def run(self, label: str, job: Job, done: Callable[[object], str]) -> None:
        if self.is_running():
            raise RuntimeError("Another package job is still running.")
        self.task_label = label
        self._done = done
        self._begin_run()
        self._emit_progress(0.0, f"{label}...")
        cancelled = self._cancel_event.is_set
        progress = throttled(self._emit_progress)  # a copy reports every 8 MB block: at most one signal per 50 ms
        self._start_thread(lambda: job(progress, cancelled))

    def _on_result(self, result: object) -> tuple[str, object]:
        done = self._done
        return (done(result) if done is not None else ""), result

    def _failure_message(self, error: BaseException) -> str:
        if isinstance(error, (PackageError, OSError)):
            return str(error)
        return super()._failure_message(error)
