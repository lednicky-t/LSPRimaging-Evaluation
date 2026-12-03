"""Runs Find Sessions (`dataset/session_search.py`) off the GUI thread (2026-12-03): rows arrive as each dataset is read, the status bar shows the progress, Cancel keeps
what was found. A search does not belong to the open dataset, so opening or closing one leaves it running."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import pyqtSignal

from ..threaded_task import ThreadedTask
from .session_search import SearchReport, search_sessions

TASK_ID = "session_search"


class SessionSearchTask(ThreadedTask):
    found = pyqtSignal(object)  # list[FoundSession]: one dataset's sessions

    task_id = TASK_ID
    task_label = "Find sessions"
    thread_name = "session-search"
    crash_log = "The search for sessions failed"

    def start(self, root: Path) -> bool:
        """False: a search is already running."""
        if self.is_running():
            return False
        self._begin_run()
        self._emit_progress(-1.0, f"searching {Path(root).name}")
        self._start_thread(
            lambda: search_sessions(Path(root), self.found.emit, progress=self._emit_progress, cancelled=self._cancel_event.is_set)
        )
        return True

    def _on_result(self, result: object) -> tuple[str, object]:
        assert isinstance(result, SearchReport)
        return f"{result.sessions} sessions in {result.datasets} datasets", result

    def _failure_message(self, error: BaseException) -> str:
        return str(error) if isinstance(error, OSError) else super()._failure_message(error)
