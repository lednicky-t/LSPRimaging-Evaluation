"""Diagnostic, off unless asked: which Qt event keeps the GUI thread busy?

**Why.** At every LbL start-up the window stalls 1.1-1.7 s while the session loads, and in that time no other Python thread can run (the stall
watchdog waits 0.6-0.8 s for the interpreter lock, `applog/gui_stall.py` ``watch_gap_ms``). The background loads together hold the lock at most
~75 ms (`docs/gui_stalls_lbl_session_2026-12-26.md`), so the likely holder is the GUI thread inside one Qt call: PyQt keeps the lock while Qt's
C++ code runs, and Python's own samples only show the line that made the call, which differs from run to run.

**How.** With the environment variable ``LSPR_EVENT_TIMING=1`` an application-wide event filter notes when Qt starts to deliver each event on the
GUI thread. When the next one starts more than ``THRESHOLD_MS`` later, the GUI thread was busy that long since the previous event began:
the event itself **and any Python that ran after it** until Qt delivered another one (a handler that sets a tooltip and then computes for
0.7 s is logged as a 0.7 s ``ToolTipChange``). The stall watchdog's ``gui.stall`` names the Python line in such a gap; the log report
(``python -m lspr_imaging_app.applog report``) matches the two. One DEBUG record ``gui.slow_event``
with ``gap_ms``, the event's type (``qt_event``) and ``receiver``, the next event's type (``next_qt_event``), ``cpu_ms`` (the GUI thread's own CPU time over the same span: close to
``gap_ms`` = Qt worked; far below = the thread waited, for the interpreter lock held elsewhere or for the disk), and ``caller``: the Python lines
that were running when the event started, innermost first (an event sent from Python names the line that sent it; one Qt delivers from its
own queue names only ``app.exec()``). Time Qt waits for new events is
left out (`QAbstractEventDispatcher.aboutToBlock`). Nested events (an event sent from inside another's handler) take the time from their own
start: the innermost event that started before the gap is named. An event that is never followed by another one is not reported.

**The user's input.** The same filter feeds `applog/input_timing.py`: every click, double-click, key press and wheel turn the user makes
(Qt marks them *spontaneous*; one record per input, not per widget it travels through) becomes one ``gui.interaction`` record (how long
until the window was done with it), a drag one ``gui.drag`` record, and the "last input" that ``gui.stall`` and ``gui.slow_event`` name
(``last_input``). The target is described as ``<dock title> > <widget class> '<button text, menu entry or object name>'``
(`target_label`); a key as ``Ctrl+Z in <target>``. **Typed text is never logged**: a plain key in a text field or number field is
``typing``.

**Cost.** One Python call per event delivered on the GUI thread (thousands a second), keeping a reference to the calling frame until the next
event (formatted only for a record), plus a target description per click / key press: for a diagnostic run, not left on.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from types import FrameType

from PyQt6.QtCore import QAbstractEventDispatcher, QEvent, QObject, Qt
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import (
    QAbstractButton, QAbstractSpinBox, QApplication, QComboBox, QDockWidget, QLineEdit, QMenu, QPlainTextEdit, QTextEdit, QWidget,
)

from .applog import last_input, log_event
from .applog.input_timing import DOUBLE_CLICK, KEY, PRESS, WHEEL, InputTiming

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
                         receiver=_receiver_name(last.receiver), next_qt_event=_type_name(event_type), caller=_caller_text(last.frame),
                         last_input=last_input.describe(last.wall))
        self._last = _Started(now, cpu, event_type, receiver, frame)

    def idle(self) -> None:
        self._last = None  # the wait for new events is not an event's time

    @staticmethod
    def _log(**fields: object) -> None:
        log_event(logger, "gui.slow_event", logging.DEBUG, **fields)


# -- the user's input: which events, and how their target is named --------------------------------------------------------------------
_E = QEvent.Type
_INPUT_TYPES = frozenset({_E.MouseButtonPress, _E.MouseButtonDblClick, _E.MouseButtonRelease, _E.MouseMove, _E.KeyPress, _E.Wheel})
_MODIFIER_KEYS = frozenset({Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_Meta, Qt.Key.Key_AltGr, Qt.Key.Key_CapsLock})
_TEXT_FIELDS = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QComboBox)  # where a plain key is typed text: never logged
_NAME_CHARS = 40
_VIEWPORT = "qt_scrollarea_viewport"


def _short(text: str, limit: int = _NAME_CHARS) -> str:
    text = " ".join(text.replace("&", "").split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _widget_name(widget: QWidget, event: QEvent | None = None) -> str:
    """``QToolButton 'Points'``: the class and what the user sees on it (button text or first tool-tip line, the menu entry under the
    mouse), else its object name. A scroll area's viewport is named as its view (a click on a table lands on the viewport)."""
    if widget.objectName() == _VIEWPORT and widget.parentWidget() is not None:
        widget = widget.parentWidget()  # type: ignore[assignment]
    name = ""
    if isinstance(widget, QMenu) and event is not None and hasattr(event, "position"):
        action = widget.actionAt(event.position().toPoint())  # type: ignore[attr-defined]
        name = action.text() if action is not None else ""
    elif isinstance(widget, QAbstractButton):
        name = widget.text() or widget.toolTip().split("\n", 1)[0]
    name = _short(name or widget.objectName())
    return f"{type(widget).__name__} '{name}'" if name else type(widget).__name__


def target_label(widget: QWidget, event: QEvent | None = None) -> str:
    """``Sensorgram > QToolButton 'Points'``: the dock the widget sits in (else its window's title), then the widget."""
    place = ""
    walk: QWidget | None = widget
    while walk is not None:
        if isinstance(walk, QDockWidget):
            place = walk.windowTitle()
            break
        walk = walk.parentWidget()
    if not place:
        window = widget.window()
        place = window.windowTitle() if window is not widget else ""
    own = _widget_name(widget, event)
    return f"{_short(place, 30)} > {own}" if place else own


def key_label(widget: QWidget, event: QEvent) -> str | None:
    """``Ctrl+Z in ROIs > RoiTreeView``; ``typing in <field>`` for a plain key in a text or number field; None for a modifier alone."""
    key = event.key()  # type: ignore[attr-defined]
    if key in _MODIFIER_KEYS:
        return None
    modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier & ~Qt.KeyboardModifier.ShiftModifier  # type: ignore[attr-defined]
    if isinstance(widget, _TEXT_FIELDS) and modifiers == Qt.KeyboardModifier.NoModifier and event.text():  # type: ignore[attr-defined]
        return f"typing in {target_label(widget)}"
    sequence = QKeySequence(event.keyCombination()).toString()  # type: ignore[attr-defined]
    return f"{sequence or 'key'} in {target_label(widget)}"


class _Filter(QObject):
    def __init__(self, events: SlowEvents, parent: QObject, inputs: InputTiming | None = None) -> None:
        super().__init__(parent)
        self._events: SlowEvents | None = events
        self._inputs = inputs
        self._last_input: tuple[object, int] | None = None  # (type, timestamp) of the input last taken: its trip up the parents is the same input

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        # An exception escaping a Qt callback aborts the process in PyQt6: a diagnostic must never do that. The first error turns it off, said once.
        if self._events is not None:
            try:
                event_type = event.type()
                self._events.started(event_type, watched, sys._getframe().f_back)  # (the Python frame that called into Qt; None when Qt runs without Python above, e.g. at shut-down)
                if self._inputs is not None:
                    now = time.perf_counter()
                    self._inputs.event(now)
                    if event_type in _INPUT_TYPES and event.spontaneous() and watched.isWidgetType():
                        self._take_input(event_type, watched, event, now)  # type: ignore[arg-type]
            except Exception:  # noqa: BLE001 - see above
                self._events = None
                self._inputs = None
                logger.warning("The event timing failed and is off for this run", exc_info=True)
        return False

    def _take_input(self, event_type: QEvent.Type, widget: QWidget, event: QEvent, now: float) -> None:
        stamp = (event_type, event.timestamp())  # type: ignore[attr-defined]
        if stamp == self._last_input:
            return  # the same input, passed on to a parent
        self._last_input = stamp
        inputs = self._inputs
        assert inputs is not None
        if event_type == _E.MouseMove:
            if event.buttons() != Qt.MouseButton.NoButton:  # type: ignore[attr-defined]
                inputs.move(now)
        elif event_type == _E.MouseButtonRelease:
            inputs.release(now)
        elif event_type == _E.MouseButtonPress:
            label = target_label(widget, event)
            inputs.input(PRESS, label, now)
            inputs.press(label, now)
        elif event_type == _E.MouseButtonDblClick:
            inputs.input(DOUBLE_CLICK, target_label(widget, event), now)
        elif event_type == _E.Wheel:
            inputs.input(WHEEL, target_label(widget, event), now, repeat=True)
        elif event_type == _E.KeyPress:
            label = key_label(widget, event)
            if label is not None:
                inputs.input(KEY, label, now, repeat=event.isAutoRepeat())  # type: ignore[attr-defined]

    def idle(self) -> None:
        if self._events is not None:
            self._events.idle()
        if self._inputs is not None:
            try:
                self._inputs.idle(time.perf_counter())
            except Exception:  # noqa: BLE001 - as in eventFilter
                self._inputs = None
                logger.warning("The input timing failed and is off for this run", exc_info=True)


def install_if_requested(app: QApplication) -> SlowEvents | None:
    """With ``LSPR_EVENT_TIMING=1``: time every event on the GUI thread, and every user input, from now on (call on the GUI thread,
    before `app.exec()`). Otherwise nothing."""
    if not requested():
        return None
    events = SlowEvents()
    event_filter = _Filter(events, app, InputTiming())
    app.installEventFilter(event_filter)
    dispatcher = QAbstractEventDispatcher.instance()
    if dispatcher is not None:
        dispatcher.aboutToBlock.connect(event_filter.idle)
    log_event(logger, "gui.event_timing_on", logging.INFO, threshold_ms=THRESHOLD_MS)
    return events
