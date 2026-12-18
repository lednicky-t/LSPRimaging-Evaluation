"""Looks for ``RIs.txt`` in the dataset folder off the GUI thread (2026-12-18).

**Why.** The look lists the dataset folder and reads the file: disk work whose time depends on the drive and on the folder (an image-stack folder
holds tens of thousands of files). Done on the GUI thread when a session started, it froze the window for ~30 minutes on a 79,000-file folder on a
slow drive (`docs/dataset_open_freeze_ri_file_2026-12-18.md`). Now it is a task like the session load: the window stays alive, the status bar says
what is going on (with Cancel), and the answer is applied on the GUI thread when it arrives.

The disk part is `plan/refractive_index.look_for_ri_file` (pure, cancellable). What is done with the answer (import it, or say it changed) stays
in `ExperimentPlanModule`, which owns this task and installs the result in its own `completed` handler: the worker touches no table.

A look belongs to the session it started in: `discard()` (the session or the dataset changed) cancels it and drops a result that still arrives, and a
second `look` while one runs stops the first and starts after it has ended.
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QObject

from ..plan.refractive_index import RiFileLook, look_for_ri_file
from ..threaded_task import ThreadedTask

TASK_ID = "ri_file_look"
TASK_LABEL = "Refractive indices"


class RiFileLookTask(ThreadedTask):
    task_id = TASK_ID
    task_label = TASK_LABEL
    thread_name = "ri-file-look"
    crash_log = "Looking for RIs.txt in the dataset folder failed"
    stopped_message = "stopped: another session was opened"

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._queued: Path | None = None

    def look(self, folder: Path | None) -> None:
        """Look in `folder` (GUI thread). Nothing to look in (no dataset) does nothing. Stops a look that is still running and starts this one after it."""
        if folder is None:
            return
        folder = Path(folder)
        if self._running:
            self._queued = folder
            self.invalidate()
            return
        self._begin(folder)

    def discard(self) -> None:
        """The session or dataset changed: what a running look finds is no longer wanted."""
        self._queued = None
        self.invalidate()

    def _begin(self, folder: Path) -> None:
        self._begin_run()
        self._emit_progress(-1.0, "looking for RIs.txt in the dataset folder")
        self._start_thread(lambda: look_for_ri_file(folder, self._cancel_event.is_set))

    def _on_result(self, result: object) -> tuple[str, object]:
        assert isinstance(result, RiFileLook)
        if result.path is None:
            return "no RIs.txt in the dataset folder", result
        if result.error:
            return f"{result.path.name} could not be read", result
        return f"found {result.path.name}", result

    def _after_run(self) -> None:
        if self._queued is not None:
            folder, self._queued = self._queued, None
            self._begin(folder)
