"""Before / after check of the decoded-plane cache policy (dataset/plane_cache.py, 2026-12-01).

Replays the Image panel's own read pattern against the old cache (``functools.lru_cache(maxsize=160)``) and the new one (planes + bytes):
every view reads the shown plane, then the planes the panel reads ahead (``panels/image/prefetch.prefetch_order``, or Play's next
``_PLAY_READ_AHEAD`` frames). Reports, per frame size and scenario:

* ``wait``: views whose plane was **not** in the cache (the user waits for a disk read; 62-92 ms per 900x1300 TIFF, more for larger planes);
* ``disk``: all disk reads (shown + read-ahead; read-ahead runs while the render thread is idle, so it costs I/O, not waiting);
* ``peak``: the most memory the cache held.

Three policies: the old ``lru_cache(160)``; the byte budget with one least-recently-used order (``read_ahead_first=False``); the byte budget
with read-ahead planes dropped first (the app's policy).

The planes are stand-ins of the right byte size that take no memory (``np.broadcast_to``), so nothing here reads the disk: the policy, not
the disk, decides which reads happen. Deterministic (seeded).

    python tools/plane_cache_policy_check.py
"""

from __future__ import annotations

import random
import sys
from functools import lru_cache
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lspr_imaging_app.dataset.plane_cache import MAX_PLANES, PlaneCache, default_budget_bytes, mark_read_ahead_thread
from lspr_imaging_app.panels.image.prefetch import prefetch_order

CUBES = list(range(314))  # the size of the maintainer's dataset quoted in analysis/scan_pool.py
WAVELENGTHS = [500.0 + 10.0 * i for i in range(27)]  # 27 wavelengths per cube (dataset/io.py comment)
PLAY_READ_AHEAD = 3
FRAME_SIZES = {"900x1300": (900, 1300), "2048x2048": (2048, 2048), "3840x2160": (2160, 3840), "5472x3648": (3648, 5472)}
RAM_GB = (16, 32, 64)


def _view(cube: int, wl: float) -> tuple[str, list[tuple[int, float]]]:
    return "view", [(cube, wl)] + prefetch_order(cube, wl, CUBES, WAVELENGTHS)


def _play(cube: int, wl: float) -> tuple[str, list[tuple[int, float]]]:
    i = CUBES.index(cube)
    return "view", [(cube, wl)] + [(c, wl) for c in CUBES[i + 1 : i + 1 + PLAY_READ_AHEAD]]


def scenarios() -> dict[str, list[tuple[str, list[tuple[int, float]]]]]:
    wl0 = WAVELENGTHS[13]
    sweep = WAVELENGTHS + WAVELENGTHS[::-1]
    out: dict[str, list] = {}
    out["wavelength scrub (1 cube, 3 sweeps)"] = [_view(100, wl) for _ in range(3) for wl in sweep]
    out["cube scrub (+-20 cubes, twice)"] = [_view(c, wl0) for _ in range(2) for c in list(range(100, 121)) + list(range(120, 99, -1))]
    out["compare 2 cubes (5 round trips, sweep each)"] = [_view(c, wl) for _ in range(5) for c in (50, 250) for wl in WAVELENGTHS]
    out["compare 4 cubes (3 round trips, sweep each)"] = [_view(c, wl) for _ in range(3) for c in (20, 90, 160, 230) for wl in WAVELENGTHS]
    out["Play 300 cubes"] = [_play(c, wl0) for c in range(0, 300)]
    out["Play 60, scrub back 20"] = [_play(c, wl0) for c in range(0, 60)] + [_view(c, wl0) for c in range(59, 39, -1)]
    rng = random.Random(7)
    walk, cube, wi = [], 150, 13
    for _ in range(600):  # mostly small slider steps, sometimes a jump
        r = rng.random()
        if r < 0.55:
            wi = min(max(wi + rng.choice((-1, 1)), 0), len(WAVELENGTHS) - 1)
        elif r < 0.9:
            cube = min(max(cube + rng.choice((-1, 1)), 0), len(CUBES) - 1)
        else:
            cube = rng.randrange(len(CUBES))
        walk.append(_view(cube, WAVELENGTHS[wi]))
    out["random walk (600 moves, 10 % jumps)"] = walk
    return out


def _replay(cache, events) -> tuple[int, int]:
    """(wait, disk): ``cache(key)`` returns the plane; misses are counted by the stand-in loader."""
    waits = 0
    for _kind, keys in events:
        before = _replay.reads
        cache(_key(keys[0]))
        if _replay.reads > before:
            waits += 1
        mark_read_ahead_thread(True)  # as `ImageRenderer`'s reader threads do
        try:
            for key in keys[1:]:
                cache(_key(key))
        finally:
            mark_read_ahead_thread(False)
    return waits, _replay.reads


_replay.reads = 0  # type: ignore[attr-defined]


def _key(key: tuple[int, float]) -> str:
    return f"c{key[0]}_wl{key[1]:.0f}"


def _loader(shape: tuple[int, int]):
    def load(_path: str) -> np.ndarray:
        _replay.reads += 1  # type: ignore[attr-defined]
        return np.broadcast_to(np.float32(0.0), shape)  # nbytes = the full plane, memory = none

    return load


class _OldCache:
    """The cache before 2026-12-01: ``lru_cache(maxsize=160)``, bytes tracked only for the report."""

    def __init__(self, load) -> None:
        self._keys: list[str] = []
        self._plane_bytes = 0
        self.peak = 0

        @lru_cache(maxsize=MAX_PLANES)
        def cached(path: str) -> np.ndarray:
            array = load(path)
            self._plane_bytes = int(array.nbytes)
            return array

        self._cached = cached

    def __call__(self, path: str) -> np.ndarray:
        array = self._cached(path)
        self.peak = max(self.peak, self._cached.cache_info().currsize * self._plane_bytes)
        return array


class _NewCache:
    def __init__(self, load, ram_gb: int, read_ahead_first: bool = True) -> None:
        self._cache = PlaneCache(load, budget_bytes=default_budget_bytes(ram_gb * 2**30, environ={}), read_ahead_first=read_ahead_first)
        self.peak = 0

    def __call__(self, path: str) -> np.ndarray:
        array = self._cache(path)
        self.peak = max(self.peak, self._cache.cache_info().nbytes)
        return array


def main() -> None:
    all_scenarios = scenarios()
    print("budgets:", ", ".join(f"{g} GB RAM -> {default_budget_bytes(g * 2**30, environ={}) / 2**30:.2f} GB" for g in RAM_GB))
    for size_name, shape in FRAME_SIZES.items():
        plane_mb = shape[0] * shape[1] * 4 / 2**20
        print(f"\n== {size_name}  ({plane_mb:.1f} MB per float32 plane)")
        columns = [("lru_cache(160)", lambda load: _OldCache(load))]
        for g in RAM_GB:
            columns.append((f"{g} GB, plain LRU", lambda load, g=g: _NewCache(load, g, read_ahead_first=False)))
            columns.append((f"{g} GB, read-ahead 1st", lambda load, g=g: _NewCache(load, g)))
        print(f"{'scenario':46s} {'views':>5s} | " + " | ".join(f"{title:>22s}" for title, _f in columns))
        print(f"{'':46s} {'':5s} | " + " | ".join(f"{'wait   disk  peakGB':>22s}" for _ in columns))
        for name, events in all_scenarios.items():
            cells = []
            for _title, factory in columns:
                _replay.reads = 0  # type: ignore[attr-defined]
                cache = factory(_loader(shape))
                wait, disk = _replay(cache, events)
                cells.append(f"{wait:6d} {disk:6d} {cache.peak / 2**30:7.2f}")
            print(f"{name:46s} {len(events):5d} | " + " | ".join(f"{c:>22s}" for c in cells))


if __name__ == "__main__":
    main()
