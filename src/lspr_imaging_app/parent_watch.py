"""Helper processes end themselves when the application that started them is gone.

On Windows a child process is not stopped with its parent. A pool worker waits for its next task on a pipe, and when the application ends
without telling the pool (a crash, a kill, or a quit that does not wait for the pool to hear it), that wait never ends: the worker lives on,
idle, holding its memory. Found 2026-12-01: 18 Sensorgram helpers (~0.5 GB of memory each) left over from one day's launches, because the
helper pool was the one pool without this watch (docs/scan_speed_2026-12-01.md).

Every process pool of the app passes :func:`parent_info` (taken in the application) to its worker initializer, which calls
:func:`start_parent_watch`: the scan pools and the scan check (`analysis/scan.py`), the Sensorgram helper (`analysis/trace_pool.py`), the feature map
(`image_tools/mask/feature_map_run.py`) and the OME-Zarr export (`dataset/io.py`; the last two since 2026-12-02). A new pool does the same. This file is on the
lowest layer (not in `analysis/`) because `image_tools` may not import `analysis`. No Qt and nothing heavy is imported here: worker processes import it at start.
"""

from __future__ import annotations

import os
import threading
import time

PARENT_WATCH_SECONDS = 5.0
"""How often a worker process checks that the application that started it is still alive."""


def parent_info() -> tuple[int, float] | None:
    """(pid, start time) of this process, for the workers it starts to watch; None when psutil is not installed (no watch then)."""
    try:
        import psutil

        return os.getpid(), psutil.Process().create_time()
    except Exception:  # noqa: BLE001 - the watch is a safety net, never a reason for a pool to fail
        return None


def start_parent_watch(pid: int, created: float, interval: float = PARENT_WATCH_SECONDS) -> None:
    """In a worker: end this process when the application that started it is gone. The start time is compared too, so a new process that
    got the old pid is not mistaken for the application."""
    try:
        import psutil
    except ImportError:
        return

    def watch() -> None:
        while True:
            time.sleep(interval)
            try:
                alive = psutil.pid_exists(pid) and abs(psutil.Process(pid).create_time() - created) < 1.0
            except psutil.Error:
                alive = False
            if not alive:
                os._exit(0)

    threading.Thread(target=watch, name="parent-watch", daemon=True).start()
