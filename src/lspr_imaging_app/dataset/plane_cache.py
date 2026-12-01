"""The decoded-plane cache behind `dataset.io.load_image_array`, limited in bytes as well as in planes (2026-12-01).

**Why.** It was `functools.lru_cache(maxsize=160)`: 160 float32 planes whatever their size. That is 0.75 GB at 900 x 1300, but 5.3 GB at
3840 x 2160 (the planned primary camera) and 12.8 GB at 5472 x 3648 (maintainability audit 2026-11-01, item 6; sanity pass
`docs/perf_resource_sanity_pass_2026-12-01.md`). A plane is now dropped, oldest use first, while **either** limit is exceeded:

* ``max_planes`` (160, as before): small frames hold as many planes as they did;
* ``budget_bytes``: a share of the installed memory (:func:`default_budget_bytes`), so large frames stop at a size the machine can hold,

but never below ``min_planes`` (32 = one cube of 27 wavelengths plus Play's read-ahead): the Image panel reads the viewed cube's other
wavelengths ahead (`panels/image/prefetch.py`), and a cache smaller than that would read the same planes from disk on every slider move.
Measured before / after on the app's own access pattern (`tools/plane_cache_policy_check.py`, numbers in the doc above).

**Planes that were used are kept before read-ahead guesses (a segmented LRU, 2026-12-01, same day).** With one least-recently-used order
the budget made the read-ahead fetch, drop and fetch again the neighbour cubes' planes, and a user flipping between two cubes at 3840 x 2160
waited 10 times instead of 2. So a plane read by a read-ahead thread (:func:`mark_read_ahead_thread`, set by `ImageRenderer`'s reader
threads) starts in *probation*; the first use by any other thread (the render, the Histogram, a scan snapshot) moves it to *protected*. The
protected part may fill the cache **less ``probation_reserve`` (64) planes**; beyond that its oldest planes move back to the young end of
probation (not out). Planes leave the cache only from the old end of probation. The reserve is the point: read-ahead lists are ~31 planes
(26 wavelengths + 4 neighbour cubes) and must fit with room to spare, or the read-ahead drops its own planes before the user gets to them
(a fixed protected *share* was tried: with large frames it made a random walk wait 4x more often). With a cache of the floor's size the
reserve takes everything: plain least recently used, exactly as without the split. Reserves 32 / 48 / 64 / 96 were compared
(`docs/perf_resource_sanity_pass_2026-12-01.md`): 64 keeps the fewer waits with about as many background reads as plain LRU.

Behaves like the `lru_cache` it replaces: thread-safe, the same array object for a hit (read-only, shared by every caller), ``cache_info()``
and ``cache_clear()``. As with `lru_cache`, two threads missing the same plane at once may both read it (the read is outside the lock).
"""

from __future__ import annotations

import logging
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from typing import NamedTuple

import numpy as np

logger = logging.getLogger(__name__)

MAX_PLANES = 160
MIN_PLANES = 32
PROBATION_RESERVE = 64  # planes of the cache kept for read-ahead: two read-ahead lists (each 26 wavelengths + 4 neighbour cubes); see the docstring
RAM_SHARE = 0.10
BUDGET_FLOOR_BYTES = 768 * 1024 * 1024  # what 160 planes of 900 x 1300 always held
BUDGET_CEILING_BYTES = 3 * 1024 * 1024 * 1024
ENV_BUDGET_MB = "LSPR_PLANE_CACHE_MB"  # overrides the budget for one run (comparing runs), like LSPR_OVERLAY_CACHE_MB


class CacheInfo(NamedTuple):
    hits: int
    misses: int
    maxsize: int
    currsize: int
    nbytes: int
    budget_bytes: int


def default_budget_bytes(total_ram_bytes: int, environ: Mapping[str, str] | None = None) -> int:
    """``LSPR_PLANE_CACHE_MB`` if set to a number >= 0, else ``RAM_SHARE`` of the installed memory within
    [``BUDGET_FLOOR_BYTES``, ``BUDGET_CEILING_BYTES``] (the floor when the memory size is unknown). Installed, not free, memory: the free amount
    changes from minute to minute and would make the cache's size depend on what else happened to be running at start-up."""
    raw = (os.environ if environ is None else environ).get(ENV_BUDGET_MB)
    if raw is not None:
        try:
            megabytes = float(raw)
        except ValueError:
            logger.warning("%s=%r is not a number; the plane cache uses its default size", ENV_BUDGET_MB, raw)
        else:
            if megabytes >= 0:
                return int(megabytes * 1024 * 1024)
            logger.warning("%s=%r is negative; the plane cache uses its default size", ENV_BUDGET_MB, raw)
    if total_ram_bytes <= 0:
        return BUDGET_FLOOR_BYTES
    return int(min(max(RAM_SHARE * total_ram_bytes, BUDGET_FLOOR_BYTES), BUDGET_CEILING_BYTES))


_thread_state = threading.local()


def mark_read_ahead_thread(on: bool = True) -> None:
    """Planes this thread reads from now on are read-ahead guesses (probation), until called with False. For threads that only read ahead
    (`ImageRenderer`'s readers); every other thread's reads count as real use."""
    _thread_state.read_ahead = bool(on)


def _is_read_ahead_thread() -> bool:
    return getattr(_thread_state, "read_ahead", False)


def _installed_ram_bytes() -> int:
    from lspr_core.perf import probe_system  # here, not at import: the probe asks psutil, and most imports of this module never fill the cache

    return probe_system().total_ram_bytes


class PlaneCache:
    def __init__(
        self,
        load: Callable[[str], np.ndarray],
        *,
        max_planes: int = MAX_PLANES,
        min_planes: int = MIN_PLANES,
        budget_bytes: int | None = None,
        ram_bytes: Callable[[], int] = _installed_ram_bytes,
        probation_reserve: int = PROBATION_RESERVE,
        read_ahead_first: bool = True,
    ) -> None:
        """``read_ahead_first=False``: one plain least-recently-used order (the policy before the probation split; kept for
        `tools/plane_cache_policy_check.py`'s comparison)."""
        self._load = load
        self._max_planes = int(max_planes)
        self._min_planes = int(min_planes)
        self._budget = budget_bytes  # None: worked out at the first miss (default_budget_bytes)
        self._ram_bytes = ram_bytes
        self._reserve = int(probation_reserve)
        self._read_ahead_first = bool(read_ahead_first)
        self._lock = threading.Lock()
        # Oldest use first in each. A plane is in exactly one of them.
        self._probation: OrderedDict[str, np.ndarray] = OrderedDict()  # read ahead, not used by anything else yet
        self._protected: OrderedDict[str, np.ndarray] = OrderedDict()  # used (shown, analysed) at least once
        self._nbytes = 0
        self._protected_nbytes = 0
        self._hits = 0
        self._misses = 0

    def __len__(self) -> int:
        return len(self._probation) + len(self._protected)

    def __call__(self, path_str: str) -> np.ndarray:
        read_ahead = self._read_ahead_first and _is_read_ahead_thread()
        with self._lock:
            found = self._protected.get(path_str)
            if found is not None:
                self._protected.move_to_end(path_str)
                self._hits += 1
                return found
            found = self._probation.get(path_str)
            if found is not None:
                if read_ahead:
                    self._probation.move_to_end(path_str)  # wanted again by the read-ahead: still a guess, but a fresh one
                else:
                    del self._probation[path_str]
                    self._protected[path_str] = found
                    self._protected_nbytes += int(found.nbytes)
                    self._evict()
                self._hits += 1
                return found
            self._misses += 1
            budget_known = self._budget is not None
        if not budget_known:
            self._set_default_budget()
        array = self._load(path_str)
        with self._lock:
            self._drop(path_str)  # another thread read the same plane meanwhile: keep one copy
            if read_ahead:
                self._probation[path_str] = array
            else:
                self._protected[path_str] = array
                self._protected_nbytes += int(array.nbytes)
            self._nbytes += int(array.nbytes)
            self._evict(keep=path_str)
        return array

    def _set_default_budget(self) -> None:
        try:
            ram = int(self._ram_bytes())
        except Exception:  # noqa: BLE001 - an unknown memory size falls back to the floor, it must not stop a plane read
            logger.debug("Could not read the memory size for the plane cache", exc_info=True)
            ram = 0
        budget = default_budget_bytes(ram)
        with self._lock:
            if self._budget is not None:
                return
            self._budget = budget
        logger.info(
            "Plane cache: up to %d planes and %.0f MB (never fewer than %d planes; installed memory %.1f GB)",
            self._max_planes, budget / 2**20, self._min_planes, ram / 2**30,
            extra={"lspr_event": "dataset.plane_cache", "lspr_fields": {"max_planes": self._max_planes, "budget_mb": round(budget / 2**20), "min_planes": self._min_planes, "ram_gb": round(ram / 2**30, 1)}},
        )

    def _drop(self, path: str) -> None:
        old = self._probation.pop(path, None)
        if old is None:
            old = self._protected.pop(path, None)
            if old is not None:
                self._protected_nbytes -= int(old.nbytes)
        if old is not None:
            self._nbytes -= int(old.nbytes)

    def _capacity_planes(self) -> int:
        """How many planes of the current mean size the limits allow (never fewer than the floor)."""
        budget = self._budget if self._budget is not None else BUDGET_FLOOR_BYTES
        count = len(self)
        mean = self._nbytes / count if count else 0.0
        by_bytes = int(budget // mean) if mean > 0 else self._max_planes
        return min(self._max_planes, max(self._min_planes, by_bytes))

    def _evict(self, keep: str | None = None) -> None:
        """(Caller holds the lock.) First the protected part back within ``capacity - probation_reserve`` planes (its oldest planes move to
        the young end of probation, not out; with a cache of the floor's size that is everything, i.e. plain least recently used), then drop
        the oldest probation planes (protected ones only when probation is empty) while over a limit. ``keep``, the plane just read, stays."""
        if self._read_ahead_first:
            room = max(0, self._capacity_planes() - self._reserve)
            while self._protected and len(self._protected) > room:
                path, array = self._protected.popitem(last=False)
                self._protected_nbytes -= int(array.nbytes)
                self._probation[path] = array
        budget = self._budget if self._budget is not None else BUDGET_FLOOR_BYTES
        while len(self) > 1 and (len(self) > self._max_planes or (self._nbytes > budget and len(self) > self._min_planes)):
            group = self._probation if self._probation else self._protected
            path = next(iter(group))
            if path == keep:  # the only plane of its group is the one just read: take the other group's oldest
                group = self._protected if group is self._probation else self._probation
                path = next(iter(group))
            self._drop(path)

    def set_budget_bytes(self, budget_bytes: int) -> None:
        with self._lock:
            self._budget = max(0, int(budget_bytes))
            self._evict()

    def cache_info(self) -> CacheInfo:
        with self._lock:
            return CacheInfo(self._hits, self._misses, self._max_planes, len(self), self._nbytes, self._budget if self._budget is not None else -1)

    def cache_clear(self) -> None:
        with self._lock:
            self._probation.clear()
            self._protected.clear()
            self._nbytes = self._protected_nbytes = 0
            self._hits = self._misses = 0
