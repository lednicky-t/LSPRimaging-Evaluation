"""Keep the long-lived objects of a loaded dataset out of Python's full garbage collections (2026-12-01).

**What this means.** Python frees most objects the moment nothing refers to them. Objects that refer to each other in a loop wait for
the *cyclic garbage collector*, which now and then walks **every** tracked object ("a full collection") and stops every thread while it
does. With the LbL dataset (2,655 cubes x 27 wavelengths, 160 ROIs) open, the app holds about 1.75 million tracked objects (per-plane
records, paths, timings, mask references, ...), and a full collection took 560-670 ms: a frozen window 3-10 times per session, at a
moment nobody chose (`gc.summary` / `gui.stall` records, `docs/perf_resource_sanity_pass_2026-12-01.md`).

**What it does.** `gc.freeze()` moves every object tracked *now* into a permanent generation that collections skip (measured on that
session: 560-670 ms -> 0.0 ms per full collection). Called when a dataset has been opened with its session (`TaskIndicator.task_done`
of the startup and of a session load), so what a dataset loads is set aside once it is loaded; `gc.unfreeze()` when another dataset is
loaded, so the old one's objects can be collected again (unfreezing makes the next full collection walk them once more).

**The cost.** An object frozen here that later becomes garbage *in a loop* (an object cycle) is not freed until the next unfreeze;
garbage without a loop is freed at once, as always (most objects). That is a bounded amount of memory per opened dataset, against a
pause of over half a second several times per session. Objects made after the freeze are collected as before.

``LSPR_GC_FREEZE=0`` switches it off for a run (to compare runs). Pure policy, no Qt: `app_rewrite.build_main_window` wires it, `main()` switches
it on (tests never: they build the window too).
"""

from __future__ import annotations

import gc
import logging
import os
import time
from collections.abc import Mapping

from .applog import log_event

logger = logging.getLogger(__name__)

ENV_VAR = "LSPR_GC_FREEZE"
FREEZE_AFTER_TASKS = frozenset({"app.startup", "session_load"})  # a finished (completed) task of these ids: what the dataset needs is loaded


def enabled(environ: Mapping[str, str] | None = None) -> bool:
    return (os.environ if environ is None else environ).get(ENV_VAR, "1").strip() not in {"0", "off", "false", "no"}


class LongLivedObjects:
    """Off until :meth:`switch_on` (the app's ``main()`` only, as with `gil_tuning`: tests build the window too, and a test process must keep
    collecting what its tests drop)."""

    def __init__(self) -> None:
        self._active = False

    @property
    def active(self) -> bool:
        return self._active

    def switch_on(self, environ: Mapping[str, str] | None = None) -> None:
        """On, unless ``LSPR_GC_FREEZE=0``."""
        self._active = enabled(environ)

    def on_task_done(self, task_id: str, outcome: str) -> None:
        if outcome == "completed" and task_id in FREEZE_AFTER_TASKS:
            self.freeze(task_id)

    def freeze(self, reason: str) -> None:
        if not self._active:
            return
        started = time.perf_counter()
        gc.freeze()
        log_event(
            logger, "gc.freeze", logging.DEBUG,
            reason=reason, frozen=gc.get_freeze_count(), ms=round((time.perf_counter() - started) * 1000.0, 2),
        )

    def thaw(self, reason: str) -> None:
        if not self._active or not gc.get_freeze_count():
            return
        frozen = gc.get_freeze_count()
        gc.unfreeze()
        log_event(logger, "gc.unfreeze", logging.DEBUG, reason=reason, released=frozen)
