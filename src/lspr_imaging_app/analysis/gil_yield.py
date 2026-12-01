"""Let the GUI thread have the interpreter lock now and then, from long pure-Python work on a background thread (2026-12-01).

**Why.** Only one thread runs Python at a time (the GIL, see `gil_tuning.py`). A background thread that computes in Python without
pause (the scan check: plan, hashes, comparison; 4-13 s after every dataset open and ROI edit on the 71,685-plane LbL session) is asked
to let go only every *switch interval* (5 ms). A paint of the Image panel passes from Qt (C++) back into Python a few hundred times (each
overlay item's ``paint``), and each time the GUI thread waits for the lock: wheel-zoom notches took up to 0.4-1.0 s (p95 ~0.4 s) while the
check ran, ~45-75 ms when it did not (`tools/session_bench.py`, `docs/perf_resource_sanity_pass_2026-12-01.md`).

**What it does.** :func:`let_gui_run` is called in the loops of that work (once per cube or job). On a thread other than the main one,
after every ``INTERVAL_S`` (2 ms) of its own work, it **sleeps** ``SLEEP_S`` (1 ms): for that millisecond the lock is free and nothing
competes for it, so a waiting GUI thread runs. A sleep of 0 was tried first: it lets go of the lock, but the same thread usually takes it
straight back (CPython hands over on request only), and it did not help. On the main thread (tests, tools) it does nothing. Results never
change: it only pauses.

**Measured** (LbL session, wheel zoom while a check runs, two runs each on a quiet machine): p95 372 / 397 ms -> 96 / 111 ms, worst
853 / 1,031 ms -> 408 / 532 ms; the check itself 4.2-4.8 s -> 6.2-6.3 s (it runs in the background and nobody waits on it).
"""

from __future__ import annotations

import threading
import time

INTERVAL_S = 0.002
SLEEP_S = 0.001
_main = threading.main_thread()
_state = threading.local()


def let_gui_run() -> None:
    if threading.current_thread() is _main:
        return
    now = time.perf_counter()
    last = getattr(_state, "last", None)
    if last is None:
        _state.last = now  # the first call starts the clock: the thread has done no work yet
        return
    if now - last >= INTERVAL_S:
        time.sleep(SLEEP_S)  # the lock is free for this long: a waiting GUI thread takes it
        _state.last = time.perf_counter()
