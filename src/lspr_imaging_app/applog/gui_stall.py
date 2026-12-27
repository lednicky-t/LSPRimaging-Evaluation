"""What is the GUI thread doing while the window does not answer?

**Why.** A launch log showed the GUI thread busy for ~2.4 s (`analysis.scan_checked handover_ms=2407`) with *nothing logged*
in between: the work was Python code on the GUI thread that nobody had put a timer around. Looking for it one suspect at a time is slow;
this records it whatever it is.

**How it works.** The GUI thread proves it is alive by calling :meth:`GuiStallWatchdog.beat` from a 50 ms `QTimer` (the app wires the
timer, as it does for `gc_trace.flush`). A plain thread wakes every 100 ms and compares the clock with the last beat. When the beat is
more than ``threshold_s`` late (300 ms), the GUI thread is *stalled*: the thread looks at the Python stack of the GUI thread
(``sys._current_frames()``) at every wake-up while the stall lasts, and when the beat comes back it writes **one** DEBUG record,
``gui.stall``: how long it lasted, the application function where most samples were taken (``where``), the next most common ones, and the
call stack of one sample in it. The stack names Python functions only; a stall inside a native call (Qt painting, a numpy call) shows the
Python line that made the call.

**Who else was running.** A stall is not always the GUI thread's own work: another thread that keeps Python's interpreter lock (a C call
that does not release it, a garbage collection) stops the GUI thread from running any Python, and the watching thread too. So each look
also notes where every *other* thread is (``threads``: the busiest ones, each with its commonest place; threads that only wait on a lock,
an event, a queue, a socket or a pipe are left out), and the record says how long the watching thread itself had to wait between two
looks (``watch_gap_ms``): about ``POLL_S`` when it could run freely; far more means something held the interpreter lock (or the CPU)
that long. Seeing a thread somewhere does not prove it held the lock (a thread in a file read or a numpy call usually lets it go); the
two fields together point at the candidates. ``last_input`` names the user's last click / key / wheel turn before the stall and how
long before it (`last_input.py`; ``-`` unless the input timing is on, ``LSPR_EVENT_TIMING=1``).

**Cost.** Ten wake-ups per second on a thread that does a dictionary lookup; no wake-up needs more than a few microseconds of the
interpreter lock. Only while a stall lasts does a look walk the stacks of the other threads too (the app's ~50 threads: well under a
millisecond). A stall is logged after it ends, so a freeze that never ends is not reported here (`faulthandler` is for that).
Installed by the app only (`app_rewrite.main`); tests never get it.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from types import FrameType

from . import last_input
from .events import log_event

logger = logging.getLogger(__name__)

BEAT_MS = 50  # how often the GUI thread is asked to beat (the app's QTimer)
POLL_S = 0.1  # how often the watching thread looks
THRESHOLD_S = 0.3  # a beat later than this is a stall
_PACKAGE = "lspr_imaging_app"
_MAX_DEPTH = 60  # frames walked per sample
_STACK_FRAMES = 10  # application frames in the logged stack
_TOP_PLACES = 3
_TOP_THREADS = 4  # other threads named in a record
_WAIT_MODULES = frozenset({
    "threading", "queue", "selectors", "socket", "subprocess", "multiprocessing.connection", "multiprocessing.queues",
    "multiprocessing.synchronize", "concurrent.futures._base", "concurrent.futures.thread", "asyncio.base_events",
    "asyncio.windows_events", "logging.handlers",
})  # a thread whose innermost Python frame is in one of these is waiting, not working


def _label(frame: FrameType) -> str:
    code = frame.f_code
    module = frame.f_globals.get("__name__", "?")
    short = module.split(f"{_PACKAGE}.", 1)[-1] if _PACKAGE in module else module
    return f"{short}.{getattr(code, 'co_qualname', code.co_name)}:{frame.f_lineno}"


def _thread_names() -> dict[int, str]:
    return {thread.ident: thread.name for thread in threading.enumerate() if thread.ident is not None}


def describe_other(frame: FrameType) -> str | None:
    """Where another thread is, in one short text: its innermost application frame, and the innermost frame of any kind when that is
    elsewhere (``analysis.scan_store.read:88 [in h5py._hl.dataset.__getitem__:758]``); None when it only waits (`_WAIT_MODULES`)."""
    if str(frame.f_globals.get("__name__", "")) in _WAIT_MODULES:
        return None
    innermost = _label(frame)
    walk: FrameType | None = frame
    depth = 0
    while walk is not None and depth < _MAX_DEPTH:
        if _PACKAGE in str(walk.f_globals.get("__name__", "")):
            own = _label(walk)
            return own if own == innermost else f"{own} [in {innermost}]"
        walk = walk.f_back
        depth += 1
    return innermost


def describe_stack(frame: FrameType | None) -> tuple[str, list[str]]:
    """(where, stack) of one sample. ``stack`` lists the application's own frames, innermost first (the standard library, Qt
    glue and numpy are left out so the line is short); ``where`` is its first entry, or the innermost frame of any kind when the
    thread is outside the application (an event loop, a library call)."""
    own: list[str] = []
    first_any = ""
    depth = 0
    while frame is not None and depth < _MAX_DEPTH:
        if not first_any:
            first_any = _label(frame)
        if _PACKAGE in str(frame.f_globals.get("__name__", "")):
            own.append(_label(frame))
        frame = frame.f_back
        depth += 1
    where = own[0] if own else first_any or "?"
    return where, own[:_STACK_FRAMES]


@dataclass
class _Stall:
    started: float  # the last beat before the stall: the stall began somewhere after it
    places: Counter = field(default_factory=Counter)
    stacks: dict[str, list[str]] = field(default_factory=dict)  # one sample's stack per place
    others: dict[str, Counter] = field(default_factory=dict)  # thread name -> its places, one count per look it was seen working
    watch_gap: float = 0.0  # the longest time between two looks of the watching thread while the stall lasted

    def sample(self, where: str, stack: list[str]) -> None:
        self.places[where] += 1
        self.stacks[where] = stack

    def sample_other(self, thread: str, where: str) -> None:
        self.others.setdefault(thread, Counter())[where] += 1

    def threads_text(self) -> str:
        busiest = sorted(self.others.items(), key=lambda item: -sum(item[1].values()))[:_TOP_THREADS]
        return " | ".join(f"{name}: {places.most_common(1)[0][0]} x{sum(places.values())}" for name, places in busiest) or "-"


class GuiStallWatchdog:
    def __init__(
        self,
        main_ident: int | None = None,
        *,
        clock: Callable[[], float] = time.perf_counter,
        frames: Callable[[], dict[int, FrameType]] = sys._current_frames,
        names: Callable[[], dict[int, str]] = _thread_names,
        threshold_s: float = THRESHOLD_S,
        poll_s: float = POLL_S,
    ) -> None:
        self._main_ident = main_ident if main_ident is not None else threading.main_thread().ident
        self._clock = clock
        self._frames = frames
        self._names = names
        self._threshold = threshold_s
        self._poll = poll_s
        self._last_beat = clock()
        self._last_look: float | None = None
        self._watch_ident: int | None = None  # the watching thread's own (left out of ``threads``)
        self._stall: _Stall | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- GUI thread --------------------------------------------------------------------------------------------------------
    def beat(self) -> None:
        """Called from the GUI thread's timer: "the event loop is running"."""
        self._last_beat = self._clock()

    # -- watching thread ---------------------------------------------------------------------------------------------------
    def check(self) -> None:
        """One look (the watching thread calls it every ``poll_s``; tests call it directly with a fake clock)."""
        last_beat = self._last_beat
        now = self._clock()
        gap = 0.0 if self._last_look is None else now - self._last_look
        self._last_look = now
        late = now - last_beat
        if late >= self._threshold:
            if self._stall is None:
                self._stall = _Stall(started=last_beat)
            stall = self._stall
            stall.watch_gap = max(stall.watch_gap, gap)
            frames = self._frames()
            where, stack = describe_stack(frames.get(self._main_ident))
            stall.sample(where, stack)
            names = self._names()
            for ident, frame in frames.items():
                if ident in (self._main_ident, self._watch_ident):
                    continue
                place = describe_other(frame)
                if place is not None:
                    stall.sample_other(names.get(ident, f"thread {ident}"), place)
        elif self._stall is not None:
            stall, self._stall = self._stall, None
            self._report(stall, ended=last_beat)

    def _report(self, stall: _Stall, *, ended: float) -> None:
        top = stall.places.most_common(_TOP_PLACES)
        where = top[0][0]
        total = sum(stall.places.values())
        log_event(
            logger, "gui.stall", logging.DEBUG,
            dur_ms=round((ended - stall.started) * 1000.0), samples=total, where=where,
            others=" | ".join(f"{place} x{count}" for place, count in top[1:]) or "-",
            stack=" < ".join(stall.stacks[where]),
            watch_gap_ms=round(stall.watch_gap * 1000.0), threads=stall.threads_text(),
            last_input=last_input.describe(stall.started),  # what the user had just done (only with the input timing on, else "-")
        )

    def start(self) -> None:
        if self._thread is not None:
            return
        self._last_beat = self._clock()
        self._thread = threading.Thread(target=self._run, name="gui-stall-watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        self._watch_ident = threading.get_ident()
        while not self._stop.wait(self._poll):
            try:
                self.check()
            except Exception:  # noqa: BLE001 - a diagnostic must never take the app down
                logger.debug("gui stall watchdog check failed", exc_info=True)
