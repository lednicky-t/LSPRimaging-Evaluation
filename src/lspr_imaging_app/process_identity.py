"""Is a given process still the one that left a mark on disk? (2026-12-17)

A process id alone is not enough: Windows reuses ids, so a mark left by a process that has ended may name an id a new, unrelated
process now has. A process is identified by its id **and its start time**. Used by the OME-Zarr export's leftover check
(`dataset/export_destination.py`) and the session lock (`storage/session_lock.py`).

Pure (no Qt), bottom import layer.
"""

from __future__ import annotations

import os
import socket

CLOCK_SLACK_S = 2.0
"""How far two readings of one process's start time (or a file time and a start time) may differ and still mean the same process."""


def process_started_s(pid: int) -> float | None:
    """When process ``pid`` started (seconds since the epoch); None when no such process runs. 0.0 when it cannot be told (psutil
    missing): the caller then treats the process as running, the safe side."""
    try:
        import psutil
    except ImportError:  # psutil is a dependency; without it nothing can be told apart
        return 0.0
    try:
        return float(psutil.Process(pid).create_time())
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, ValueError):
        return None


def this_process_started_s() -> float:
    """This process's start time, as `process_started_s` reads it."""
    started = process_started_s(os.getpid())
    return 0.0 if started is None else started


def host_name() -> str:
    """This computer's name, to tell a mark left by another computer (a shared network folder) from one of this computer."""
    return socket.gethostname()


def is_running(pid: int, started_s: float) -> bool:
    """True when process ``pid`` runs and is the one that started at ``started_s`` (on this computer)."""
    now = process_started_s(pid)
    if now is None:
        return False
    if now == 0.0:
        return True  # cannot be told: assume it runs
    return abs(now - started_s) <= CLOCK_SLACK_S
