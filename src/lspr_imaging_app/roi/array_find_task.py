"""Runs the array finder (`array_finder`) off the GUI thread: the slow search and the quick build.

Two jobs, because the finder has two parts:

- `search(...)`: load the reference-wavelength image of the cube on screen (processed space), find the candidates (`find_candidates`: ~0.1 s with a ROI, ~1 s
  without). A `ThreadedTask` run: progress (`task_progress`, joined to the status-bar `TaskIndicator` by the Image panel's owner), Cancel, exactly one
  `task_finished`. A new search replaces a running one (that one ends as cancelled; its late result is ignored).
- `build(...)`: turn cached candidates into an array (`build_array`: ~0.1 - 0.3 s), on every slider move: a `NewestRequestRunner` (only the newest request
  runs next; results carry the request's serial so a late one is recognised).

Everything a thread needs is snapshotted by value when it starts.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal

from ..image_tools.background.model import BackgroundSettings
from ..image_tools.geometry.model import GeometrySettings
from ..image_tools.preprocess import apply_preprocessing, resolve_external_mask
from ..newest_request import NewestRequestRunner
from ..threaded_task import ThreadedTask
from .array_finder import Candidates, FinderError, FinderSeed, FinderSettings, build_array, find_candidates

TASK_ID = "roi_array_find"
TASK_LABEL = "Find array"


class ArrayFindTask(ThreadedTask):
    searched = pyqtSignal(object, object, str)  # key, `Candidates` or None, error text ("" when it worked)
    built = pyqtSignal(int, object, str)  # serial, `FinderResult` or None, error text

    task_id = TASK_ID
    task_label = TASK_LABEL
    thread_name = "roi-array-find"
    crash_log = "Array finder search crashed"
    expected_errors = (FinderError,)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._key: object = None
        self._builds = NewestRequestRunner("roi-array-find-build", "Array finder build crashed", (FinderError,), self)
        self._builds.done.connect(self.built)

    def is_searching(self) -> bool:
        return self.is_running()

    def search(
        self,
        key: object,
        seeds: tuple[FinderSeed, ...],
        settings: FinderSettings,
        *,
        cube_index: int,
        wavelength_nm: float,
        geometry: GeometrySettings,
        background: BackgroundSettings,
        load_plane: Callable[[int, float], np.ndarray],
        authored_mask: np.ndarray | None = None,
        mask_warp_affine: np.ndarray | None = None,
    ) -> None:
        """Start a search; one already running is cancelled first (it reports ``cancelled``, its result is dropped). ``authored_mask`` / ``mask_warp_affine``: the
        user's mask as stored (raw pixels; `MaskModule.resolve_mask_source`) and the chromatic matrix that brings it to this frame (``None`` = none needed); used
        when ``settings.use_mask``."""
        self._supersede_run()
        self._key = key
        self._begin_run()
        cancelled = self._cancel_event.is_set
        report = self._emit_progress

        def compute() -> Candidates:
            report(0.0, "Find: loading the image...")
            image = apply_preprocessing(load_plane(int(cube_index), float(wavelength_nm)), geometry, background)
            external = resolve_external_mask(authored_mask, geometry, mask_warp_affine) if settings.use_mask else None  # (True = masked)
            valid = None if external is None else ~external
            return find_candidates(image, seeds, settings, valid_mask=valid, progress=report, cancelled=cancelled)

        self._start_thread(compute)

    def build(self, serial: int, candidates: Candidates, settings: FinderSettings) -> None:
        """Make the array of ``candidates`` under ``settings``; the newest request wins."""
        self._builds.request(serial, lambda: build_array(candidates, settings))

    def cancel(self) -> None:
        super().cancel()
        self._builds.drop_pending()

    def shutdown(self) -> None:
        """The application is quitting: stop the threads and wait briefly, so they never emit into a widget Qt is tearing down."""
        super().shutdown()
        self._builds.shutdown()

    # -- ThreadedTask hooks ------------------------------------------------------------------------------------------------

    def _on_result(self, result: object) -> tuple[str, object]:
        assert isinstance(result, Candidates)
        self.searched.emit(self._key, result, "")
        return f"{len(result.points)} peaks", result

    def _report(self, outcome: str, message: str) -> None:
        super()._report(outcome, message)
        if outcome == "failed":
            self.searched.emit(self._key, None, message)
