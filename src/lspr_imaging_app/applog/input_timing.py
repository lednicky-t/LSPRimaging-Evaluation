"""What the user feels: how long from a click, key press or wheel turn until the window is done with it, and how smooth a drag is.

**Why.** The stall watchdog and the slow-event timing see the GUI thread's long blocks, but not what the user was doing, nor the
many 100-300 ms answers that make the app feel sluggish without ever "stalling". This times each input itself.

**The model.** The GUI thread alternates between *busy stretches* (from the first event Qt delivers after a wait to the next wait,
`QAbstractEventDispatcher.aboutToBlock`) and waits. For each input:

- ``response_ms``: from the input to the first wait after it: what its handler did at once (plus anything queued meanwhile);
- ``settled_ms``: from the input to the end of its last *follow-up* stretch. A stretch is a follow-up when it starts within `SETTLE_S`
  of the end of the previous one counted (the panels' ~100 ms coalescing timers redraw after a pause, and that redraw is part of the
  answer). Stretches shorter than `BUSY_FLOOR_S` (the stall watchdog's 50 ms beat, a cursor blink) neither count nor keep an input open;
- ``busy_ms``: the GUI thread's time in the counted stretches; ``stretches`` their number, ``longest_ms`` the longest one.

An input ends (``ended``) when `SETTLE_S` passes without a follow-up (``settled``), when the next input comes (``next input``: the
user did not wait), or `MAX_S` after it began (``capped``: something keeps the thread busy, Play or a running task).
``busy_before`` counts the stretches (over `BUSY_FLOOR_S`) in the `BUSY_BEFORE_S` before the input: Play makes ~20 a second. An input
made while the app was already busy has no "done" moment of its own (Play's frames count as its follow-ups), so the report judges it by
its first answer and its longest stretch (`report.py`). Key auto-repeat
and a run of wheel turns on one widget are one input (``count``). Work that is not the input's but happens to start in its window (a
scan result arriving) is counted too: the numbers are an upper bound, read them with the target.

A **drag** (mouse moved with a button held, press to release) also gets one ``gui.drag`` record: ``moves`` Qt delivered (Qt merges
moves while the thread is busy, so ``moves_per_s`` is the rate the user saw follow the mouse), how long each move waited for the next
wait (``move_p50_ms`` / ``move_p95_ms`` / ``move_max_ms``) and ``drop_ms``, release to the next wait.

Each input also becomes the "last input" (`last_input.py`) that ``gui.stall`` and ``gui.slow_event`` records name.

No Qt here: the event filter in `event_timing.py` calls `event` for every event, `idle` at every wait, and `input` / `press` /
`move` / `release` for the user's input with a description of the target; tests drive it with a fake clock.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from . import last_input
from .aggregate import _percentile
from .events import log_event

logger = logging.getLogger(__name__)

SETTLE_S = 0.3
MAX_S = 10.0
BUSY_FLOOR_S = 0.002
BUSY_BEFORE_S = 1.0

PRESS = "press"
DOUBLE_CLICK = "double-click"
KEY = "key"
WHEEL = "wheel"


@dataclass
class _Open:
    kind: str
    target: str
    started: float
    last_end: float  # end of the last counted stretch (the input itself at first)
    count: int = 1
    busy_before: int = 0
    first_idle: float | None = None
    busy: float = 0.0
    stretches: int = 0
    longest: float = 0.0


@dataclass
class _Drag:
    target: str
    started: float
    moves: int = 0
    waiting_since: float | None = None  # the first move not yet answered by a wait
    answers: list[float] = field(default_factory=list)
    released: float | None = None


def _ms(seconds: float) -> int:
    return round(seconds * 1000.0)


class InputTiming:
    def __init__(self, *, report: Callable[..., None] | None = None, settle_s: float = SETTLE_S, max_s: float = MAX_S,
                 busy_floor_s: float = BUSY_FLOOR_S) -> None:
        self._report = report or self._log
        self._settle = settle_s
        self._max = max_s
        self._floor = busy_floor_s
        self._stretch_start: float | None = None
        self._open: _Open | None = None
        self._press: tuple[str, float] | None = None  # (target, time) of the button press a drag would start from
        self._drag: _Drag | None = None
        self._recent: deque[float] = deque(maxlen=64)  # end times of the latest stretches over the floor (for ``busy_before``)

    # -- every event / every wait -------------------------------------------------------------------------------------------------
    def event(self, now: float) -> None:
        """Qt starts to deliver an event."""
        if self._stretch_start is None:
            self._stretch_start = now
        if self._open is not None:
            self._close_if_over(now)

    def idle(self, now: float) -> None:
        """The event loop is about to wait: the busy stretch ends."""
        start = self._stretch_start if self._stretch_start is not None else now
        self._stretch_start = None
        if now - start >= self._floor:
            self._recent.append(now)
        current = self._open
        if current is not None:
            if current.first_idle is None:
                self._count(current, max(start, current.started), now)
                current.first_idle = now
            elif self._belongs(current, start):
                if now - start >= self._floor:
                    self._count(current, start, now)
            else:
                self._close("settled" if start - current.last_end > self._settle else "capped")
        drag = self._drag
        if drag is not None:
            if drag.waiting_since is not None:
                drag.answers.append(now - drag.waiting_since)
                drag.waiting_since = None
            if drag.released is not None:
                self._report_drag(drag, now)
                self._drag = None

    # -- the user's input ---------------------------------------------------------------------------------------------------------
    def input(self, kind: str, target: str, now: float, *, repeat: bool = False) -> None:
        """A click, key press or wheel turn on `target`. `repeat`: part of a run (key auto-repeat, wheel) that joins the open input
        of the same kind and target."""
        current = self._open
        if repeat and current is not None and current.kind == kind and current.target == target:
            current.count += 1
            return
        if current is not None:
            self._close("next input")
        busy_before = sum(1 for end in self._recent if now - end <= BUSY_BEFORE_S)
        self._open = _Open(kind=kind, target=target, started=now, last_end=now, busy_before=busy_before)
        last_input.note(f"{kind} {target}", now)

    def press(self, target: str, now: float) -> None:
        """A mouse button went down: a move before the release makes it a drag."""
        self._press = (target, now)

    def move(self, now: float) -> None:
        """The mouse moved with a button held."""
        if self._drag is None:
            if self._press is None:
                return
            self._drag = _Drag(target=self._press[0], started=self._press[1])
        drag = self._drag
        drag.moves += 1
        if drag.waiting_since is None:
            drag.waiting_since = now

    def release(self, now: float) -> None:
        self._press = None
        if self._drag is not None and self._drag.released is None:
            self._drag.released = now  # reported at the next wait, with the drop's own time

    # -- inner workings -----------------------------------------------------------------------------------------------------------
    def _belongs(self, current: _Open, start: float) -> bool:
        return start - current.last_end <= self._settle and start - current.started <= self._max

    def _count(self, current: _Open, start: float, end: float) -> None:
        length = end - start
        current.busy += length
        current.stretches += 1
        current.longest = max(current.longest, length)
        current.last_end = end

    def _close_if_over(self, now: float) -> None:
        """At an event: close the open input once no stretch of its own can come any more."""
        current = self._open
        assert current is not None
        if current.first_idle is None:
            return  # still in the input's own first stretch
        stretch = self._stretch_start
        if stretch is not None and stretch - current.last_end <= self._settle and stretch - current.started <= self._max:
            return  # a stretch that may still count is running
        if now - current.last_end > self._settle:
            self._close("settled")
        elif now - current.started > self._max:
            self._close("capped")

    def _close(self, ended: str) -> None:
        current = self._open
        self._open = None
        if current is None:
            return
        end = current.last_end
        self._report(
            "gui.interaction", kind=current.kind, target=current.target, count=current.count,
            response_ms=_ms((current.first_idle if current.first_idle is not None else end) - current.started),
            settled_ms=_ms(end - current.started), busy_ms=_ms(current.busy), stretches=current.stretches,
            longest_ms=_ms(current.longest), ended=ended, busy_before=current.busy_before,
        )

    def _report_drag(self, drag: _Drag, now: float) -> None:
        released = drag.released if drag.released is not None else now
        seconds = max(released - drag.started, 1e-9)
        answers = sorted(drag.answers)
        self._report(
            "gui.drag", target=drag.target, dur_ms=_ms(released - drag.started), moves=drag.moves,
            moves_per_s=round(drag.moves / seconds, 1), move_p50_ms=_ms(_percentile(answers, 0.5)),
            move_p95_ms=_ms(_percentile(answers, 0.95)), move_max_ms=_ms(answers[-1] if answers else 0.0), drop_ms=_ms(now - released),
        )

    @staticmethod
    def _log(event: str, **fields: object) -> None:
        log_event(logger, event, logging.DEBUG, **fields)
