"""The user's last input (click, key, wheel), for the records that say why the window was slow: "what had the user just done?".

Written on the GUI thread by the input timing (`input_timing.py`, on with ``LSPR_EVENT_TIMING=1``); read by the stall watchdog's thread
(`gui_stall.py`) and the slow-event timing. One tuple, replaced whole (one reference assignment: a reader sees the old or the new one,
never half of each). Times are `time.perf_counter` seconds, the clock of both readers. Without the input timing nothing is noted and
`describe` says ``-``.
"""

from __future__ import annotations

_last: tuple[str, float] | None = None


def note(label: str, at: float) -> None:
    global _last
    _last = (label, at)


def describe(at: float) -> str:
    """``press Sensorgram > QToolButton 'Points' (340 ms before)``: the last input and how long before `at` it came; ``-`` without one."""
    last = _last
    if last is None:
        return "-"
    label, when = last
    return f"{label} ({max(round((at - when) * 1000.0), 0)} ms before)"


def clear() -> None:
    """Forget the last input (tests)."""
    global _last
    _last = None
