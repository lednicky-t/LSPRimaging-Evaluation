"""The histogram highlight tint built off the GUI thread while its range is dragged on a large frame.

Built 2026-12-16 (image panel perf audit, finding 6, `docs/image_panel_perf_audit_2026-12-16.md`). Building the tint is a
threshold over every pixel plus an RGBA layer: 3.5 ms at 1.2 MP, 12.5 ms at 4 MP, once per drag step of the Histogram's
highlight handles. `TintOverlays` hands a range change on a frame of `ASYNC_MIN_PIXELS` or more to this worker; smaller frames,
and every other cause (a new frame, colour, opacity, show / hide), stay synchronous, so the tint is never a frame behind the
picture there. The old tint stays on screen until the new one is ready (`.claude/rules/gui.md`).

`tint_layer` is the one function both paths use, so the result is the same bytes either way. A plain `threading.Thread`
(`AnalysisWorker`), never a `QThreadPool` (CLAUDE.md); one job at a time, the newest waiting job wins, a result whose
generation is no longer current is dropped (`TintOverlays` bumps the generation at every update and at `clear`). The image is
shared with the render thread and the GUI thread: read only, never changed in place.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal

from ...analysis.worker import AnalysisWorker
from .overlay_tint import rgba_layer

logger = logging.getLogger(__name__)

# Frames at least this large build the tint on the worker while the range is dragged (~6 ms and more per step); below it the
# synchronous build (3.5 ms at the usual 1.2 MP) is cheaper than the round trip and keeps the tint exactly in step.
ASYNC_MIN_PIXELS = 2_000_000
_JOIN_SECONDS = 2.0


@dataclass(frozen=True, eq=False)
class TintJob:
    """Everything `tint_layer` reads. `check_all_finite`: the frame's finite min / max was not known, so "every finite pixel
    is in range" must be checked on the mask itself. `key` is what `TintOverlays` remembers as painted."""

    generation: int
    image: np.ndarray
    lower: float
    upper: float
    rgba: np.ndarray
    check_all_finite: bool
    key: tuple


def tint_layer(job: TintJob) -> np.ndarray | None:
    """The highlight layer for `job`, or `None` when no tint should be shown: nothing in range, or (when the frame's range
    was not known beforehand) every finite pixel in range. Pixels without a value (NaN) are never selected and do not count
    as excluded. Pure; runs on either thread."""
    selection_mask = (job.image >= job.lower) & (job.image <= job.upper)
    if not np.any(selection_mask):
        return None
    if job.check_all_finite and bool(np.all(selection_mask[np.isfinite(job.image)])):
        return None
    return rgba_layer(selection_mask, job.rgba)


class HighlightTintWorker(QObject):
    """Builds `tint_layer(job)` on a plain thread and hands `(job, layer)` to `on_ready` on the GUI thread."""

    _ready = pyqtSignal(object, object)  # TintJob, layer or None

    def __init__(self, on_ready: Callable[[TintJob, np.ndarray | None], None]) -> None:
        super().__init__()
        self._on_ready = on_ready
        self._worker = AnalysisWorker()
        self._queued: TintJob | None = None
        self._stopped = False
        self.current_generation: Callable[[], int] = lambda: -1
        self._ready.connect(self._deliver)  # queued onto this object's (the GUI) thread when emitted from the worker

    def submit(self, job: TintJob) -> None:
        if self._worker.is_running():
            self._queued = job  # newest wins: started once the running one has been delivered
        else:
            self._start(job)

    def is_busy(self) -> bool:
        return self._worker.is_running() or self._queued is not None

    def _start(self, job: TintJob) -> None:
        if self._stopped:  # shutting down: a thread started now could emit into a deleted object
            return
        self._worker.join(_JOIN_SECONDS)  # the previous task has already emitted and is just exiting

        def task() -> None:
            try:
                layer = tint_layer(job)
            except Exception:  # a failed build leaves the old tint on screen
                logger.exception("Highlight tint failed")
                return
            self._ready.emit(job, layer)

        self._worker.submit(task)

    def _deliver(self, job: TintJob, layer: np.ndarray | None) -> None:
        queued, self._queued = self._queued, None
        if queued is not None and queued.generation == self.current_generation():
            self._start(queued)  # the worker keeps going while this result is shown
        if not self._stopped:
            self._on_ready(job, layer)

    def stop(self) -> None:
        """Wait for the running build; start no more (quit / panel closing)."""
        self._stopped = True
        self._queued = None
        self._worker.cancel()
        self._worker.join(_JOIN_SECONDS)
