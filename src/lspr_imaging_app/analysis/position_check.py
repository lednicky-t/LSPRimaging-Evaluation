"""The position check of a dataset: which frames are read how, and the fan-out over worker processes (2026-12-05). Pure (no Qt).

The measurement is `image_tools/position/engine.py`; this module only feeds it. Planes are the **processed** image (rotate / flip / crop applied, raw
intensities, no background removal), the space ROIs and the chromatic correction live in. Of an OME-Zarr export with no spatial transform only the
chunks under the patches are read (`plane_reader.read_plane_pixels`, the same pixels as a whole read); a frame whose patches have to be looked for
elsewhere is then read whole. The numbers do not depend on how a frame was read, on the number of workers or on the order (pinned by tests).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import dataclass

import numpy as np

from lspr_core.perf import get_runtime, lower_process_priority

from .. import plane_reader
from ..applog.events import log_event  # the events module, not the package: `applog.setup` imports Qt (pure-science contract)
from ..image_tools.geometry.model import GeometrySettings
from ..image_tools.geometry.transform import apply_spatial_preprocessing, spatial_transform_is_identity
from ..image_tools.position import engine
from ..parent_watch import parent_info, start_parent_watch
from ..progress import Cancelled, ProgressCallback

logger = logging.getLogger(__name__)

TASK_KEY = "analysis.position"
_WORKER_BYTES = 350_000_000  # an interpreter with numpy / cv2, the references of one wavelength and a plane or two
_FRAMES_PER_TASK = 24
IN_PROCESS_FRAMES = 384
"""Up to this many frames are measured without starting workers. On the 4-core laptop of 2026-12-05 a frame took 20-30 ms in this process and
starting four workers took 4 s, so a pool breaks even at a few hundred frames. There too, as many workers as physical cores did best (512
frames: 14.5 s without a pool, 11-13 s with 4 workers, 14 s with 7), hence the start hint below."""
_CHUNK_SHARE_LIMIT = 0.7  # patches covering more of a plane's chunks than this: read the plane whole


@dataclass(frozen=True)
class PositionCheckRequest:
    """What to measure. ``paths``: ``(cube, wavelength) -> record path`` of every **spectral** frame of the dataset (the dark frame left out);
    ``frames``: the ones to measure; ``reference_cube``: the cube every one of them is compared with, at its own wavelength."""

    paths: Mapping[tuple[int, float], str]
    frames: tuple[tuple[int, float], ...]
    reference_cube: int
    geometry: GeometrySettings
    params: engine.PositionParams = engine.DEFAULTS
    fast_tiff_decoder: bool = True


DEFAULT_EVERY = 5  # measure one frame in five (maintainer, 2026-12-06): on the bulk run within 0.021 px of measuring all
DEFAULT_SECONDS_PER_FRAME = 0.022  # wall time per measured frame before this machine has measured its own (bulk run, 4 workers, 2026-12-05)


def recording_order(frames: Iterable[tuple[int, float]], times_ms: Mapping[tuple[int, float], int]) -> tuple[tuple[int, float], ...]:
    """``frames`` in the order they were recorded: by acquisition time when every one has a time, else by cube, then wavelength."""
    frames = tuple((int(c), float(w)) for c, w in frames)
    if frames and all(f in times_ms for f in frames):
        return tuple(sorted(frames, key=lambda f: (times_ms[f], f)))
    return tuple(sorted(frames))


def max_every(frames: Iterable[tuple[int, float]]) -> int:
    """The largest density step that still measures every cube: the fewest frames any cube has (1 without frames)."""
    per_cube: dict[int, int] = {}
    for cube, _w in frames:
        per_cube[int(cube)] = per_cube.get(int(cube), 0) + 1
    return max(min(per_cube.values(), default=1), 1)


@dataclass(frozen=True)
class Sampling:
    """Which frames a check at density ``every`` measures: one in every ``every`` of them **in recording order**, from the first. The gap between
    two measured frames is then ``every`` frames everywhere, across the boundary between cubes too (2026-12-06, maintainer: skipped frames are
    skipped time). Each frame is still compared with its own wavelength of the reference cube, so which wavelength is measured does not matter."""

    every: int
    frames: tuple[tuple[int, float], ...]  # the measured frames, in recording order
    total: int  # spectral frames of the dataset
    gap_s: float | None  # median time between two measured frames; None without frame times


def sample_frames(ordered: tuple[tuple[int, float], ...], every: int, times_ms: Mapping[tuple[int, float], int]) -> Sampling:
    """The frames of ``ordered`` (recording order, see `recording_order`) a check at density ``every`` measures."""
    every = max(int(every), 1)
    chosen = tuple(ordered[::every])
    gap = None
    if len(chosen) > 1 and all(f in times_ms for f in chosen):
        gap = float(np.median(np.diff(np.array([times_ms[f] for f in chosen], dtype=np.float64)))) / 1000.0
    return Sampling(every, chosen, len(ordered), gap)


@dataclass(frozen=True)
class _Task:
    wavelength_nm: float
    reference_path: str
    frames: tuple[tuple[int, str], ...]  # (cube, record path)
    tiles: tuple[engine.Tile, ...]


class _Reader:
    """Processed planes of record paths, whole or only under the patches."""

    def __init__(self, geometry: GeometrySettings, params: engine.PositionParams, fast_tiff_decoder: bool) -> None:
        self.geometry, self.params = geometry, params
        self.identity = spatial_transform_is_identity(geometry)
        plane_reader.use_fast_tiff_decoder(fast_tiff_decoder)  # per thread
        self._plans: dict[tuple, plane_reader.PartialReadPlan | None] = {}
        self._canvas: np.ndarray | None = None
        self.partial_frames = self.whole_frames = 0

    def plane(self, path: str) -> np.ndarray:
        return np.asarray(apply_spatial_preprocessing(plane_reader.load_image_array_uncached(path), self.geometry))

    def regions(self, path: str, tiles: tuple[engine.Tile, ...], shape: tuple[int, int]) -> Callable[[int, int, int, int], np.ndarray]:
        """``read_region`` of one frame for `engine.measure_frame`: from the chunks under the patches where that works, else from the whole plane."""
        boxes = {engine.region_box(t, self.params) for t in tiles}
        partial = self._read_boxes(path, tiles, shape) if self.identity else None
        whole: list[np.ndarray] = []

        def read(y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
            if partial is not None and (y0, y1, x0, x1) in boxes:
                return partial[y0:y1, x0:x1]
            if not whole:
                whole.append(self.plane(path))
                self.whole_frames += 1
            return whole[0][y0:y1, x0:x1]

        return read

    def _read_boxes(self, path: str, tiles: tuple[engine.Tile, ...], shape: tuple[int, int]) -> np.ndarray | None:
        grid = plane_reader.ome_zarr_plane_grid(path)
        if grid is None or (grid.height, grid.width) != shape:
            return None
        key = (grid, tiles)
        if key not in self._plans:
            wanted = np.zeros(shape, dtype=bool)
            for tile in tiles:
                y0, y1, x0, x1 = engine.region_box(tile, self.params)
                wanted[y0:y1, x0:x1] = True
            self._plans[key] = plane_reader.partial_read_plan(grid, np.flatnonzero(wanted), _CHUNK_SHARE_LIMIT)
        plan = self._plans[key]
        values = None if plan is None else plane_reader.read_plane_pixels(path, plan)
        if values is None:
            return None
        if self._canvas is None or self._canvas.shape != shape:
            self._canvas = np.full(shape, np.nan, dtype=np.float32)
        self._canvas.reshape(-1)[plan.flat_index] = values  # only these pixels are ever read from it
        self.partial_frames += 1
        return self._canvas


class _Worker:
    """One process's reader and the prepared reference of the wavelength it is on."""

    def __init__(self, geometry: GeometrySettings, params: engine.PositionParams, fast_tiff_decoder: bool) -> None:
        self.reader = _Reader(geometry, params, fast_tiff_decoder)
        self._reference: tuple[tuple, engine.PositionReference] | None = None

    def measure(self, task: _Task) -> list[engine.PositionRecord]:
        key = (task.reference_path, task.tiles)
        if self._reference is None or self._reference[0] != key:
            self._reference = (key, engine.prepare_reference(self.reader.plane(task.reference_path), task.tiles, self.reader.params))
        reference = self._reference[1]
        out = []
        for cube, path in task.frames:
            read = self.reader.regions(path, task.tiles, reference.shape)
            out.append(engine.PositionRecord(cube, task.wavelength_nm, engine.measure_frame(reference, read, self.reader.params)))
        return out


_WORKER: _Worker | None = None


def _init_process(low_priority: bool, parent: tuple[int, float] | None, settings: tuple) -> None:
    global _WORKER
    if low_priority:
        lower_process_priority()
    if parent is not None:
        start_parent_watch(*parent)
    _WORKER = _Worker(*settings)


def _measure_in_process(task: _Task) -> list[engine.PositionRecord]:
    return _WORKER.measure(task)


def _tasks(request: PositionCheckRequest, tiles: tuple[engine.Tile, ...]) -> tuple[list[_Task], list[tuple[int, float]]]:
    """(the work, the frames whose wavelength the reference cube lacks)."""
    by_wavelength: dict[float, list[int]] = {}
    for cube, wavelength in set(request.frames):
        by_wavelength.setdefault(float(wavelength), []).append(int(cube))
    tasks: list[_Task] = []
    without: list[tuple[int, float]] = []
    for wavelength in sorted(by_wavelength):
        cubes = sorted(by_wavelength[wavelength])
        reference = request.paths.get((request.reference_cube, wavelength))
        if reference is None:
            without += [(cube, wavelength) for cube in cubes]
            continue
        for start in range(0, len(cubes), _FRAMES_PER_TASK):
            chunk = cubes[start : start + _FRAMES_PER_TASK]
            tasks.append(_Task(wavelength, reference, tuple((c, request.paths[(c, wavelength)]) for c in chunk), tiles))
    return tasks, without


def run_position_check(request: PositionCheckRequest, *, processes: int | None = None, progress: ProgressCallback | None = None,
               cancelled: Callable[[], bool] | None = None) -> engine.PositionRun:
    """Measure ``request.frames``. ``processes``: None = automatic (`lspr_core.perf`), 0 or 1 = in this process. Raises `Cancelled`,
    ValueError (nothing to measure, no usable reference) and whatever reading an image raises (a frame is never silently skipped)."""
    started = time.perf_counter()
    total = len(set(request.frames))
    if not total:
        raise ValueError("No frames to measure.")

    def check(fraction: float, message: str) -> None:
        if cancelled is not None and cancelled():
            raise Cancelled()
        if progress is not None:
            progress(fraction, message)

    check(0.0, "choosing patches")
    settings = (request.geometry, request.params, request.fast_tiff_decoder)
    here = _Worker(*settings)
    reference_wavelengths = [w for cube, w in request.paths if cube == request.reference_cube]
    tiles, planes = engine.choose_tiles(
        request.reference_cube, reference_wavelengths, [cube for cube, _w in request.paths],
        lambda c, w: here.reader.plane(request.paths[(c, w)]), lambda c, w: (c, w) in request.paths, request.params, cancelled,
    )
    shape = next(iter(planes.values())).shape[:2]
    planes.clear()
    tasks, without = _tasks(request, tiles)
    records = [engine.PositionRecord(c, w, engine.unmeasured(len(tiles))) for c, w in without]

    def finished(batch: list[engine.PositionRecord]) -> None:
        records.extend(batch)
        check(len(records) / total, f"frame {len(records)} of {total}")

    pooled = total > IN_PROCESS_FRAMES and (processes is None or processes > 1)
    if not pooled:
        for task in tasks:
            for frame in task.frames:  # one frame at a time, so that Stop and the progress bar answer quickly
                finished(here.measure(_Task(task.wavelength_nm, task.reference_path, (frame,), task.tiles)))
    else:
        _run_pool(tasks, settings, processes, finished)
    records.sort(key=lambda r: (r.wavelength_nm, r.cube_index))
    out = engine.flag_run(records, request.params)
    log_event(logger, "position.run", logging.INFO, frames=total, patches=len(tiles), pooled=pooled,
              flagged=sum(bool(r.position.flags) for r in out), searched=sum(r.position.searched for r in out),
              total_ms=round((time.perf_counter() - started) * 1e3))
    return engine.PositionRun(int(request.reference_cube), tiles, out, (int(shape[0]), int(shape[1])))


def _run_pool(tasks: Iterable[_Task], settings: tuple, processes: int | None, finished: Callable[[list], None]) -> None:
    waiting = list(tasks)[::-1]
    count = len(waiting)
    run = None if processes is not None else get_runtime().begin(
        TASK_KEY, total_units=count, per_worker_bytes=_WORKER_BYTES, max_useful=count, start_hint=get_runtime().last_system().physical_cores,
    )
    try:
        size = max(int(processes), 1) if run is None else run.maximum
        low_priority = True if run is None else run.low_priority
        pool = ProcessPoolExecutor(max_workers=size, initializer=_init_process, initargs=(low_priority, parent_info(), settings))
        try:
            running: set = set()
            while waiting or running:
                while waiting and len(running) < (size if run is None else run.workers):
                    running.add(pool.submit(_measure_in_process, waiting.pop()))
                done, running = wait(running, timeout=0.2, return_when=FIRST_COMPLETED)
                for future in done:
                    finished(future.result())
                    if run is not None:
                        run.unit_done(1)
                if not done:
                    finished([])  # a place to notice Stop while every worker is busy
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        if run is not None:
            run.finish()
    finally:
        if run is not None:
            run.close()
