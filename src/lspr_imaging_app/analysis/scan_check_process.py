"""The scan file's staleness check in a worker process of its own.

**Why.** The check (which cubes of ``scan.h5`` no longer match the ROIs, masks and settings: plan, cell hashes, comparison) is pure Python and
ran on a thread of the app: 4-13 s after every dataset open and ROI edit on the 71,685-plane LbL session. Only one thread runs Python at a time,
so the window waited for that thread at every step of a paint: wheel-zoom notches of 0.4-1.0 s (`gil_yield.py` shortened that, not removed it).
In a process of its own the check runs on another core and never holds the window's interpreter lock. Same rule as the Sensorgram fits
(`trace_pool.py`): long Python-heavy work runs in a process.

**How.** The GUI thread takes the snapshot as before (`scan_jobs.take_snapshot`, plain data), the check thread hands it with the stored hashes
(:class:`StoredHashes`: the file's axes, cell hashes and recipes) to one worker process and waits; the process runs :func:`check_staleness`,
the same function the thread ran, and sends back the stale cubes. The check hashes only the cubes that can hold a current cell
(`scan_store.cubes_to_hash`: a cell made with another recipe cannot be current). The answer is the same wherever it runs (pinned by a test). The process starts at
the first check (or :meth:`CheckProcess.warm_up`), stays for the next ones (a check comes after every edit), and closes after
``IDLE_CLOSE_S`` without a check (~150 MB). It ends with the app (the scan workers' parent watch) and at quit (:meth:`CheckProcess.shutdown`).
If the process cannot be used (it died, a snapshot does not pickle), the check runs on the thread as before and says so once (WARNING).
"""

from __future__ import annotations

import logging
import multiprocessing
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

import numpy as np

from lspr_core.perf import get_runtime

from .gil_yield import let_gui_run
from .scan import PARENT_WATCH_SECONDS, _init_process, _parent_info, _ping_process
from .scan_fingerprint import cell_hashes
from .scan_jobs import ScanSnapshot, build_scan_plan
from .scan_store import RoiStaleness, compare_staleness, cubes_to_hash, recipes_in_rows

logger = logging.getLogger(__name__)

IDLE_CLOSE_S = 600.0  # no check for this long: the process is closed (the next check starts it again, ~2 s, off the GUI thread)


@dataclass(frozen=True)
class StoredHashes:
    """What the comparison reads from the scan file's header (:class:`scan_store.ScanHeader`: its axes and cell hashes, and which recipes each
    cube's cells were computed with; not its values). Without the recipes (``recipes_in_row`` None) every cube is hashed."""

    cube_indices: tuple[int, ...]
    roi_ids: tuple[int, ...]
    wavelength_nm: tuple[float, ...]
    cell_hash: np.ndarray
    recipes_in_row: np.ndarray | None = None  # `scan_store.recipes_in_rows` of the file's recipe ids
    recipe_digests: dict[int, str] = field(default_factory=dict)

    @classmethod
    def of(cls, stored) -> StoredHashes:
        return cls(
            tuple(stored.cube_indices), tuple(stored.roi_ids), tuple(stored.wavelength_nm), np.asarray(stored.cell_hash),
            recipes_in_rows(stored.recipe_id), dict(stored.recipe_digests),
        )


def _frame_keys(table: dict) -> tuple[np.ndarray, np.ndarray]:
    cubes = np.fromiter((k[0] for k in table), dtype=np.int64, count=len(table))
    wls = np.fromiter((k[1] for k in table), dtype=np.float64, count=len(table))
    return cubes, wls


def _keys_back(cubes: np.ndarray, wls: np.ndarray) -> list[tuple[int, float]]:
    return list(zip(cubes.tolist(), wls.tolist()))  # (Python int, float: exactly the keys they were made from)


def _distinct(values) -> tuple[list, np.ndarray]:
    """(the distinct values, the index of each value in that list); arrays are compared by their bytes, other values by equality (a frozen
    `MaskRef`: same frame, scope and mask change), or identity when they cannot be hashed (-1 = None)."""
    table: list = []
    seen: dict = {}
    by_id: dict[int, int] = {}  # most frames share their value object with others: look at an object once (`values` keeps them alive)
    index = np.empty(len(values), dtype=np.int32)
    for i, value in enumerate(values):
        if not i & 1023:
            let_gui_run()  # (packing runs on the check thread of the app)
        if value is None:
            index[i] = -1
            continue
        position = by_id.get(id(value))
        if position is None:
            if isinstance(value, np.ndarray):
                key = (value.dtype.str, value.shape, value.tobytes())
            else:
                try:
                    hash(value)
                    key = ("value", value)
                except TypeError:
                    key = ("id", id(value))
            position = seen.get(key)
            if position is None:
                position = seen[key] = len(table)
                table.append(value)
            by_id[id(value)] = position
        index[i] = position
    return table, index


def _split_paths(paths) -> tuple[list[str], np.ndarray, str]:
    """(the distinct folders, each path's folder index, the file names joined by newlines): the folder is the same for thousands of frames."""
    folders: dict[str, int] = {}
    index = np.empty(len(paths), dtype=np.int32)
    names = []
    for i, path in enumerate(paths):
        cut = max(path.rfind("/"), path.rfind("\\")) + 1
        folder = path[:cut]
        position = folders.get(folder)
        if position is None:
            position = folders[folder] = len(folders)
        index[i] = position
        names.append(path[cut:])
    return list(folders), index, "\n".join(names)


@dataclass(frozen=True)
class PackedSnapshot:
    """A :class:`ScanSnapshot` for the trip to the process. The snapshot's per-frame tables (71,685 entries each on the LbL session: a path, a
    small affine array, a mask reference) pickled as Python objects took 4.6 s and 41 MB, with the app's interpreter lock held all along: the
    same freeze in another place. Packed, every per-frame table is a few flat arrays (keys as cube / wavelength arrays, paths as one string,
    affines and masks as the distinct ones plus an index per frame), which pickle as plain memory. :meth:`unpack` gives equal tables (equal
    keys, equal values), so the plan and the hashes are the same."""

    small: tuple  # (chosen, dataset_cubes, timeline, wavelengths, shared_rois, rois_by_cube, geometry, background, detection, border)
    spectral: tuple[np.ndarray, np.ndarray, np.ndarray]
    paths: tuple[np.ndarray, np.ndarray, list, np.ndarray, str]
    affines: tuple[np.ndarray, np.ndarray, list, np.ndarray]
    masks: tuple[np.ndarray, np.ndarray, list, np.ndarray]
    warps: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, list, np.ndarray]
    times: tuple[np.ndarray, np.ndarray, np.ndarray]

    @classmethod
    def of(cls, snap: ScanSnapshot) -> PackedSnapshot:
        small = (snap.chosen, snap.dataset_cubes, snap.timeline, snap.wavelengths, snap.shared_rois, snap.rois_by_cube, snap.geometry,
                 snap.background, snap.detection, snap.border)
        spectral = (*_frame_keys(snap.spectral), np.fromiter(snap.spectral.values(), dtype=bool, count=len(snap.spectral)))
        paths = (*_frame_keys(snap.paths), *_split_paths(list(snap.paths.values())))
        affines = (*_frame_keys(snap.affines), *_distinct(list(snap.affines.values())))
        masks = (*_frame_keys(snap.masks), *_distinct(list(snap.masks.values())))
        a_cube = np.fromiter((k[0][0] for k in snap.warps), dtype=np.int64, count=len(snap.warps))
        a_wl = np.fromiter((k[0][1] for k in snap.warps), dtype=np.float64, count=len(snap.warps))
        b_cube = np.fromiter((k[1][0] for k in snap.warps), dtype=np.int64, count=len(snap.warps))
        b_wl = np.fromiter((k[1][1] for k in snap.warps), dtype=np.float64, count=len(snap.warps))
        warps = (a_cube, a_wl, b_cube, b_wl, *_distinct(list(snap.warps.values())))
        if all(isinstance(v, (int, np.integer)) and not isinstance(v, bool) for v in snap.times.values()):
            times = (*_frame_keys(snap.times), np.fromiter(snap.times.values(), dtype=np.int64, count=len(snap.times)))
        else:  # (not whole milliseconds: sent as they are, never rounded)
            times = (np.empty(0, np.int64), np.empty(0, np.float64), dict(snap.times))
        return cls(small, spectral, paths, affines, masks, warps, times)

    def unpack(self) -> ScanSnapshot:
        chosen, dataset_cubes, timeline, wavelengths, shared_rois, rois_by_cube, geometry, background, detection, border = self.small
        s_cube, s_wl, s_flag = self.spectral
        p_cube, p_wl, p_folders, p_index, p_names = self.paths
        a_cube, a_wl, a_table, a_index = self.affines
        m_cube, m_wl, m_table, m_index = self.masks
        w_ac, w_aw, w_bc, w_bw, w_table, w_index = self.warps
        t_cube, t_wl, t_ms = self.times
        return ScanSnapshot(
            chosen=chosen, dataset_cubes=dataset_cubes, timeline=timeline, wavelengths=wavelengths,
            spectral=dict(zip(_keys_back(s_cube, s_wl), s_flag.tolist())),
            paths=dict(zip(_keys_back(p_cube, p_wl), (p_folders[i] + name for i, name in zip(p_index.tolist(), p_names.split("\n") if len(p_cube) else [])))),
            affines=dict(zip(_keys_back(a_cube, a_wl), (a_table[i] for i in a_index.tolist()))),
            masks=dict(zip(_keys_back(m_cube, m_wl), (None if i < 0 else m_table[i] for i in m_index.tolist()))),
            warps=dict(zip(zip(_keys_back(w_ac, w_aw), _keys_back(w_bc, w_bw)), (w_table[i] for i in w_index.tolist()))),
            shared_rois=shared_rois, rois_by_cube=rois_by_cube, geometry=geometry, background=background, detection=detection, border=border,
            times=dict(t_ms) if isinstance(t_ms, dict) else dict(zip(_keys_back(t_cube, t_wl), t_ms.tolist())),
        )


def check_packed(packed: PackedSnapshot, stored: StoredHashes) -> CheckOutcome:
    """:func:`check_staleness` of a packed snapshot (what the worker process runs)."""
    return check_staleness(packed.unpack(), stored)


@dataclass(frozen=True)
class CheckOutcome:
    stale: frozenset[int]
    reason: str
    plan_ms: int
    hash_ms: int
    compare_ms: int
    cpu_ms: int
    hashed_cubes: int  # the cubes whose cells were hashed (the others hold no cell made with the current recipe: out of date without hashing)
    rois: RoiStaleness  # the same answer ROI by ROI


def check_staleness(snapshot: ScanSnapshot, stored: StoredHashes) -> CheckOutcome:
    """The check itself (any thread or process). Raises ``ValueError`` for a setup with nothing to compare (no ROIs, ...)."""
    started, cpu_started = time.perf_counter(), time.thread_time()
    plan = build_scan_plan(snapshot.source(), resolve_masks=False)  # the check hashes what the masks are made from; it does not build them
    t_plan = time.perf_counter()
    cubes = cubes_to_hash(stored.cube_indices, stored.recipes_in_row, stored.recipe_digests, plan)
    hashes = cell_hashes(plan, cubes=cubes)
    t_hash = time.perf_counter()
    stale, reason, rois = compare_staleness(stored, plan, hashes, hashed=cubes)  # type: ignore[arg-type]  (StoredHashes has every field it reads)
    t_end = time.perf_counter()
    return CheckOutcome(
        stale=stale, reason=reason, plan_ms=round((t_plan - started) * 1000), hash_ms=round((t_hash - t_plan) * 1000),
        compare_ms=round((t_end - t_hash) * 1000), cpu_ms=round((time.thread_time() - cpu_started) * 1000),
        hashed_cubes=len(plan.jobs) if cubes is None else len(cubes), rois=rois,
    )


class CheckProcess:
    """One worker process for the check. Thread-safe; :meth:`run` blocks (call it from the check thread, never the GUI thread)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._executor: ProcessPoolExecutor | None = None
        self._idle_timer: threading.Timer | None = None
        self._closed = False
        self._warned = False

    def _executor_now(self) -> ProcessPoolExecutor:
        with self._lock:
            if self._closed:
                raise RuntimeError("the check process has been shut down")
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
            if self._executor is None or getattr(self._executor, "_broken", False):
                self._executor = ProcessPoolExecutor(
                    max_workers=get_runtime().pool_threads(1), mp_context=multiprocessing.get_context("spawn"),
                    initializer=_init_process, initargs=(False, _parent_info(), PARENT_WATCH_SECONDS),
                )
            return self._executor

    def warm_up(self) -> None:
        """Start the process now (from a thread: the start does not block, the imports happen in the process)."""
        try:
            self._executor_now().submit(_ping_process, 0.0)
            self._arm_idle_close()
        except Exception:  # noqa: BLE001 - a warm-up is an extra
            logger.debug("check process warm-up failed", exc_info=True)

    def run(self, snapshot: ScanSnapshot, stored: StoredHashes) -> tuple[CheckOutcome, str]:
        """The check in the process: (outcome, "process"); on the thread as before when the process cannot be used: (outcome, "thread").
        A ``ValueError`` of the check itself is raised either way."""
        try:
            future = self._executor_now().submit(check_packed, PackedSnapshot.of(snapshot), stored)
        except Exception as exc:  # noqa: BLE001 - shut down, or the pool would not start
            return self._on_thread(snapshot, stored, exc)
        try:
            return future.result(), "process"
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 - the process died or the snapshot did not pickle: the thread can still answer
            return self._on_thread(snapshot, stored, exc)
        finally:
            self._arm_idle_close()

    def _on_thread(self, snapshot: ScanSnapshot, stored: StoredHashes, exc: BaseException) -> tuple[CheckOutcome, str]:
        if not self._warned:
            self._warned = True
            logger.warning("The scan check could not use its worker process (%s); it runs in the app, and the window may answer slowly meanwhile.", exc)
        else:
            logger.debug("scan check on the thread: %s", exc)
        return check_staleness(snapshot, stored), "thread"

    def _arm_idle_close(self) -> None:
        with self._lock:
            if self._closed or self._executor is None:
                return
            if self._idle_timer is not None:
                self._idle_timer.cancel()
            self._idle_timer = threading.Timer(IDLE_CLOSE_S, self._close_if_idle)
            self._idle_timer.daemon = True
            self._idle_timer.start()

    def _close_if_idle(self) -> None:
        with self._lock:
            executor, self._executor, self._idle_timer = self._executor, None, None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
            logger.debug("scan check process closed after %.0f s without a check", IDLE_CLOSE_S)

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            executor, self._executor = self._executor, None
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
