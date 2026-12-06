"""``PositionEffectModule``: runs **Estimate effect** of the position correction off the GUI thread (2026-12-06).

The work is `analysis/position_effect.run_effect` (two scans of a few stretches of cubes, the session's fits in the Sensorgram's helper
process, a comparison). This module owns the run: it asks the app for a request (``make_request``, on the GUI thread: the scan sources are
snapshots taken there), starts it on a thread of its own (`BackgroundRun`), passes progress on and keeps the last report. Nothing it does
changes a stored number or the session: the comparison lives in memory.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from PyQt6.QtCore import QObject, pyqtSignal

from ..analysis.position_effect import EffectReport, EffectRequest, FitRunner, run_effect
from ..applog.events import log_event
from ..progress import Cancelled
from .background_run import BackgroundRun

logger = logging.getLogger(__name__)


class PositionEffectModule(QObject):
    started = pyqtSignal(str)
    progress = pyqtSignal(float, str)
    finished = pyqtSignal(str, str)
    """("completed" | "failed" | "cancelled", message): the report's summary, or what went wrong."""
    notice = pyqtSignal(str)
    """It could not start, and why (no check, out of date, ...)."""

    def __init__(self, make_request: Callable[[], EffectRequest | str], fit_runner: Callable[[], FitRunner | None],
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._make_request = make_request
        self._fit_runner = fit_runner
        self._report: EffectReport | None = None
        self._run = BackgroundRun("position-effect", self)
        self._run.progress.connect(self.progress)
        self._run.done.connect(self._on_done)

    def report(self) -> EffectReport | None:
        """The last finished estimate (None before the first, or after `clear`)."""
        return self._report

    def is_running(self) -> bool:
        return self._run.is_running()

    def run(self) -> bool:
        """Start an estimate (GUI thread). False, with a `notice`, if it cannot start."""
        if self.is_running():
            return False
        try:
            request = self._make_request()
        except (RuntimeError, ValueError) as exc:
            request = str(exc)
        if isinstance(request, str):
            self.notice.emit(f"Estimate effect: {request}")
            return False
        fit = self._fit_runner()
        self.started.emit("Estimating the effect of the position correction")
        self._run.start(lambda cancelled, report: run_effect(request, fit, progress=report, cancelled=cancelled))
        return True

    def cancel(self) -> None:
        self._run.cancel()

    def clear(self) -> None:
        self._run.cancel()
        self._report = None

    def shutdown(self) -> None:
        self._run.shutdown()

    def _on_done(self, token: object, result: object, error: object) -> None:
        if not self._run.is_current(token):
            return
        if isinstance(error, Cancelled):
            self.finished.emit("cancelled", "Estimate effect: stopped.")
        elif error is not None:
            self.finished.emit("failed", f"Estimate effect failed: {error}")
        else:
            self._report = result
            log_event(logger, "position.effect", logging.INFO, windows=len(result.windows), seconds=round(result.seconds, 1),
                      ratios=[round(w.noise_ratio, 4) for w in result.windows])
            self.finished.emit("completed", result.summary())
