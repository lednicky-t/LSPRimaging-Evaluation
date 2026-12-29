"""``StepNumbers``: give the Sensorgram's lines already drawn their per-step numbers, off the GUI thread, instead of computing the whole Sensorgram again.

**Why.** Each line's mean +/- SD per experiment step (`Series.step_values`) is wanted only while the step table is on or the S_bulk / LbL window is open, so a Sensorgram
computation makes it only then. Opening such a window used to ask for a new computation of every line: 2.15 s on the LbL session (1,996 ROIs, 136 lines) for numbers that
come from the lines as drawn, which are already there. Those numbers alone take ~84 ms for 136 lines (`scan_trace.step_values_of`), and they are the same, to the bit, as the
ones the computation gives: the same function over the same lines in the same order, with the same step membership (`docs/plot_window_line_width_cost_2026-12-28.md`).

**How.** `ensure()` is cheap and safe to call at any time: when the numbers are wanted and a drawn line has none, it works them out on a thread for the lines drawn now (one
job per set of lines). The result is put on the lines only if those lines are still the ones drawn (a newer computation replaces the list, and its own numbers come with
it or are asked for again by the next `ensure`), then `attached` is called (the step overlays redraw the table and the windows). A failure is logged, never raised into the
GUI; the lines then stay without numbers, as before.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from PyQt6.QtCore import QObject, pyqtSignal

from ...analysis.display_scan import DisplayScan
from ...analysis.scan_trace import Series, step_values_of
from ...analysis.step_stats import StepMembership
from ...applog import timed

logger = logging.getLogger(__name__)


class StepNumbers(QObject):
    _done = pyqtSignal(object, object)  # (the lines worked on, their values or the exception) - from the worker thread

    def __init__(
        self,
        parent: QObject,
        *,
        drawn: Callable[[], tuple[DisplayScan, list[Series]] | None],
        membership: Callable[[DisplayScan], StepMembership | None],
        wanted: Callable[[], bool],
        attached: Callable[[], None],
    ) -> None:
        """`drawn`: the scan and the lines drawn now (the same list object until the next draw). `membership`: which cubes of that scan belong to which step now (None: no
        steps). `wanted`: the numbers are wanted (table on, a window open). `attached`: called on the GUI thread after the numbers were put on the lines."""
        super().__init__(parent)
        self._drawn = drawn
        self._membership = membership
        self._wanted = wanted
        self._attached = attached
        self._running: list[Series] | None = None  # the lines a job is working on
        self._failed: list[Series] | None = None  # the lines the last failed job was for: not tried again (the failure is in the log)
        self._done.connect(self._on_done)

    def ensure(self) -> None:
        """Start the job when the numbers are wanted and a drawn line has none (and no job runs, or failed, for these lines already)."""
        if not self._wanted():
            return
        drawn = self._drawn()
        if drawn is None or drawn[0] is None:  # no scan behind the lines: no cubes to place the steps on
            return
        stored, lines = drawn
        if not lines or self._running is lines or self._failed is lines or all(line.step_values is not None for line in lines):
            return
        membership = self._membership(stored)
        if membership is None:
            return
        self._running = lines
        threading.Thread(target=self._work, args=(lines, membership), name="sensorgram-step-numbers", daemon=True).start()

    def is_running(self) -> bool:
        return self._running is not None

    def _work(self, lines: list[Series], membership: StepMembership) -> None:
        try:
            with timed(logger, "sensorgram.step_numbers", lines=len(lines)):
                values = step_values_of(lines, membership)  # reads the lines' arrays only; they are put on the lines on the GUI thread
            self._done.emit(lines, values)
        except BaseException as exc:  # nothing may escape a thread silently
            logger.exception("Working out the Sensorgram's step numbers failed")
            self._done.emit(lines, exc)

    def _on_done(self, lines: list[Series], values: object) -> None:
        if self._running is lines:
            self._running = None
        if isinstance(values, BaseException):
            self._failed = lines
            return
        drawn = self._drawn()
        if drawn is None or drawn[1] is not lines:
            return  # failed (logged), or other lines are drawn by now: their numbers come with them or from the next `ensure`
        for line, line_values in zip(lines, values):
            line.step_values = line_values
        self._attached()
