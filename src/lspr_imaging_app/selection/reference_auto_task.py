"""Runs "Find reference" (best-contrast wavelength of the viewed cube) off the GUI thread and stores the result in
`ReferenceFrameModule`.

A `ThreadedTask` (plain thread, progress, Cancel, one `task_finished` per run); everything the thread needs is snapshotted in `_start`.
A dataset change makes a running search stale (`invalidate`): its result is dropped.

Trigger: only an explicit click on "Find reference" (`ReferenceFrameModule.request_find`), never a cube change (that replaced the
reference while the user previewed other cubes). The winner is stored as a fixed reference frame, the same as "Set reference".
One run at a time: a click while one runs does nothing.
"""

from __future__ import annotations

import logging

from PyQt6.QtCore import QObject

from ..applog.events import log_event
from ..dataset.module import DatasetModule
from ..threaded_task import TaskRefused, ThreadedTask
from .frame_roles_module import FrameRolesModule
from .module import SelectionModule
from .reference_frame_module import ReferenceFrameModule
from .reference_scoring import best_contrast_wavelength

logger = logging.getLogger(__name__)

TASK_ID = "find_reference_frame"
TASK_LABEL = "Find reference"


class ReferenceAutoFind(ThreadedTask):
    task_id = TASK_ID
    task_label = TASK_LABEL
    thread_name = "find-reference-frame"
    crash_log = "Find reference crashed"

    def __init__(
        self,
        dataset: DatasetModule,
        selection: SelectionModule,
        reference_frame: ReferenceFrameModule,
        frame_roles: FrameRolesModule | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._dataset = dataset
        self._selection = selection
        self._reference_frame = reference_frame
        self._frame_roles = frame_roles
        self._cube = 0
        self._candidates: tuple[float, ...] = ()
        reference_frame.find_requested.connect(self._start)
        dataset.dataset_loaded.connect(lambda _ds: self.invalidate())
        dataset.dataset_cleared.connect(self.invalidate)

    def _candidate_wavelengths(self, cube_index: int) -> tuple[float, ...]:
        """The cube's wavelengths that may be a reference: not the dark, not ignored."""
        wavelengths = tuple(self._dataset.wavelengths_for_cube(cube_index))
        if self._frame_roles is None:
            return wavelengths
        return tuple(wl for wl in wavelengths if self._frame_roles.is_spectral(cube_index, wl))

    def _start(self) -> None:
        """Score every candidate wavelength of the cube viewed now (background thread)."""
        if self.is_running():
            return
        cubes = self._dataset.spectral_cubes()
        if not cubes:
            return
        cube = int(self._selection.current_cube())
        if cube not in cubes:
            return
        wavelengths = self._candidate_wavelengths(cube)
        if not wavelengths:
            return
        self._cube, self._candidates = cube, wavelengths
        load_plane = self._dataset.load_plane
        self._begin_run()
        cancelled = self._cancel_event.is_set
        self._start_thread(
            lambda: best_contrast_wavelength(wavelengths, lambda wl: load_plane(cube, wl), progress=self._emit_progress, cancelled=cancelled)
        )

    def _on_result(self, result: object) -> tuple[str, object]:
        cube = self._cube
        if result is None:
            raise TaskRefused(f"Cube {cube}: no readable image to score.")
        best = float(result)  # type: ignore[arg-type]
        log_event(logger, "reference.find", logging.INFO, cube=cube, wl=best, planes=len(self._candidates))
        # A fixed reference, the same as Set reference: it does not change when other cubes are viewed.
        self._reference_frame.set_manual_frame(cube, best, label="Find reference")
        return f"Cube {cube}: reference {best:.0f} nm", best
