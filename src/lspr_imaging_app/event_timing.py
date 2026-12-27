"""Diagnostic, off unless asked: which Qt event keeps the GUI thread busy?

**Why.** At every LbL start-up the window stalls 1.1-1.7 s while the session loads, and in that time no other Python thread can run (the stall
watchdog waits 0.6-0.8 s for the interpreter lock, `applog/gui_stall.py` ``watch_gap_ms``). The background loads together hold the lock at most
~75 ms (`docs/gui_stalls_lbl_session_2026-12-26.md`), so the likely holder is the GUI thread inside one Qt call: PyQt keeps the lock while Qt's
C++ code runs, and Python's own samples only show the line that made the call, which differs from run to run.

**How.** With the environment variable ``LSPR_EVENT_TIMING=1`` an application-wide event filter notes when Qt starts to deliver each event on the
GUI thread. When the next one starts more than ``THRESHOLD_MS`` later, the previous event took that long: one DEBUG record ``gui.slow_event``
with ``gap_ms``, the event's type (``qt_event``) and ``receiver``, the next event's type (``next_qt_event``), ``cpu_ms`` (the GUI thread's own CPU time over the same span: close to
``gap_ms`` = Qt worked; far below = the thread waited, for the interpreter lock held elsewhere or for the disk), and ``caller``: the Python lines
that were running when the event started, innermost first (an event sent from Python names the line that sent it; one Qt delivers from its
own queue names only ``app.exec()``). Time Qt waits for new events is
left out (`QAbstractEventDispatcher.aboutToBlock`). Nested events (an event sent from inside another's handler) take the time from their own
start: the innermost event that started before the gap is named. An event that is never followed by another one is not reported.

**Cost.** One Python call per event delivered on the GUI thread (thousands a second), keeping a reference to the calling frame until the next
event (formatted only for a record): for a diagnostic run, not left on.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from types import FrameType

from PyQt6.QtCore import QAbstractEventDispatcher, QEvent, QObject
from PyQt6.QtWidgets import QApplication

from .applog import log_event

logger = logging.getLogger(__name__)

ENV = "LSPR_EVENT_TIMING"
THRESHOLD_MS = 200.0
CALLER_FRAMES = 4


def requested() -> bool:
    return os.environ.get(ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _type_name(event_type: object) -> str:
    name = str(getattr(event_type, "name", "") or "")
    if name and not name.isdigit():
        return name
    return f"type {getattr(event_type, 'value', event_type)}"  # (a user event type has no name: PyQt6 gives its number; its enums are not ints)


def _receiver_name(receiver: object) -> str:
    """The receiver's class, and its object name when it has one. Asked only for a record, never per event."""
    text = type(receiver).__name__
    try:
        name = receiver.objectName()  # type: ignore[attr-defined]
    except (AttributeError, RuntimeError):  # (a C++ object deleted meanwhile)
        name = ""
    return f"{text} '{name}'" if name else text


def _caller_text(frame: FrameType | None) -> str:
    """``module.function:line`` of up to `CALLER_FRAMES` frames, innermost first; ``-`` when no Python code was running."""
    parts: list[str] = []
    while frame is not None and len(parts) < CALLER_FRAMES:
        code = frame.f_code
        parts.append(f"{frame.f_globals.get('__name__', '?')}.{getattr(code, 'co_qualname', code.co_name)}:{frame.f_lineno}")
        frame = frame.f_back
    return " < ".join(parts) or "-"


@dataclass
class _Started:
    wall: float
    cpu: float
    event_type: object
    receiver: object
    frame: FrameType | None


class SlowEvents:
    """The timing itself, without Qt (tests feed it): `started` for each event delivered, `idle` when the loop is about to wait."""

    def __init__(self, threshold_ms: float = THRESHOLD_MS, *, wall: Callable[[], float] = time.perf_counter, cpu: Callable[[], float] = time.thread_time,
                 report: Callable[..., None] | None = None) -> None:
        self._threshold = threshold_ms / 1000.0
        self._wall = wall
        self._cpu = cpu
        self._report = report or self._log
        self._last: _Started | None = None

    def started(self, event_type: object, receiver: object, frame: FrameType | None = None) -> None:
        now, cpu = self._wall(), self._cpu()
        last = self._last
        if last is not None and now - last.wall >= self._threshold:
            self._report(gap_ms=round((now - last.wall) * 1000.0), cpu_ms=round((cpu - last.cpu) * 1000.0), qt_event=_type_name(last.event_type),
                         receiver=_receiver_name(last.receiver), next_qt_event=_type_name(event_type), caller=_caller_text(last.frame))
        self._last = _Started(now, cpu, event_type, receiver, frame)

    def idle(self) -> None:
        self._last = None  # the wait for new events is not an event's time

    @staticmethod
    def _log(**fields: object) -> None:
        log_event(logger, "gui.slow_event", logging.DEBUG, **fields)


class _Filter(QObject):
    def __init__(self, events: SlowEvents, parent: QObject) -> None:
        super().__init__(parent)
        self._events: SlowEvents | None = events

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        # An exception escaping a Qt callback aborts the process in PyQt6: a diagnostic must never do that. The first error turns it off, said once.
        if self._events is not None:
            try:
                self._events.started(event.type(), watched, sys._getframe(1))  # (the Python frame that called into Qt, if any)
            except Exception:  # noqa: BLE001 - see above
                self._events = None
                logger.warning("The event timing failed and is off for this run", exc_info=True)
        return False


def install_if_requested(app: QApplication) -> SlowEvents | None:
    """With ``LSPR_EVENT_TIMING=1``: time every event on the GUI thread from now on (call on the GUI thread, before `app.exec()`). Otherwise nothing."""
    if not requested():
        return None
    events = SlowEvents()
    app.installEventFilter(_Filter(events, app))
    dispatcher = QAbstractEventDispatcher.instance()
    if dispatcher is not None:
        dispatcher.aboutToBlock.connect(events.idle)
    log_event(logger, "gui.event_timing_on", logging.INFO, threshold_ms=THRESHOLD_MS)
    return events
