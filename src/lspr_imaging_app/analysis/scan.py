"""Analysis step 1 over a whole run: for every frame, read -> prepare -> reduce every ROI, in worker processes.

Design record: ``docs/analysis_redesign_plan_2026-10-19.md`` (sections 11-14). No Qt import allowed in this file, nor in
anything it imports: worker processes start from it (Windows "spawn" start), and a Qt import costs seconds per worker.

Everything a worker needs arrives as plain data (:class:`ScanSettings`, :class:`CubeJob`); workers never touch an app
module. Per worker process, three caches make repeated work free without changing any result:

* :class:`~.frame_reduce.LayoutCache`: which pixels every ROI reads, per (ROI layout, chromatic affine). A real run has
  one affine per wavelength, the same in every cube.
* :class:`~..image_tools.background.estimate.BackgroundWeightsCache`: the valid-mask half of the background estimate,
  the same for every frame without an ignore mask.
* the ROI part of the background exclusion mask, per ROI layout.

The final divide by the background is done only at the pixels the ROIs read (``apply_preprocessing_at``).

Why processes, not threads: the per-ROI and bookkeeping work is many small numpy calls that hold the GIL; 4 threads gave
about 1.3x, 4 processes about 2x on a 4-core laptop (plan doc section 11). Never ``QThreadPool`` (zarr crash rule).
"""

from __future__ import annotations

import gc
import itertools
import os
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field

import numpy as np
from lspr_core.perf import RunReport, get_runtime, lower_process_priority

from .. import plane_reader
from ..image_tools.background.estimate import BackgroundWeightsCache, RoiExclusion, grown_roi_exclusion
from ..image_tools.corrections.field_of_view import WorkingField
from ..image_tools.background.model import BackgroundSettings
from ..image_tools.geometry.model import GeometrySettings
from ..image_tools.geometry.transform import spatial_transform_is_identity
from ..image_tools.preprocess import apply_preprocessing_at, apply_spatial_preprocessing
from ..progress import Cancelled
from ..domain.roi_model import AreaRoiDetectionSettings
from .frame_reduce import IgnoreLookup, LayoutCache, RoiSet, ignore_lookup, reduce_frame, release_scratch
from ..parent_watch import PARENT_WATCH_SECONDS, parent_info, start_parent_watch
from .provenance import DEFAULT_REFERENCE_EXCLUSION_MODE
from .reduction import DEFAULT_TRIMMED_MEAN_FRACTION


PARTIAL_READ_MAX_SHARE = 1.0
"""A frame is read as chunks only when the pixels it needs lie in at most this share of the plane's chunks; otherwise the whole plane is read.
1.0 (maintainer): always, when chunk reads apply at all, so a full scan of an OME-Zarr uses the chunk reader too. On three real
exports (50, 128 and 256 px chunks) it was faster than the whole-plane reader at every share up to 94 %, mostly because it checks a shard's
index once per shard instead of once per plane. It was 0.3 for the first day; the cost of 1.0 is memory (a read plan for 160 ROIs holds
~4.6 MB per layout and wavelength, measured in docs/roi_nudge_partial_scan_proposal_2026-10-26.md section 8), so lower it again if a
machine runs short. It never changes a result."""


@dataclass(frozen=True)
class ScanSettings:
    """The run-wide inputs (one copy per run, sent to every worker once)."""

    geometry: GeometrySettings
    background: BackgroundSettings
    detection: AreaRoiDetectionSettings
    methods: tuple[str, ...] = ("mean",)
    exclusion_mode: str = DEFAULT_REFERENCE_EXCLUSION_MODE
    trimmed_fraction: float = DEFAULT_TRIMMED_MEAN_FRACTION
    fast_tiff_decoder: bool = True  # native decoder, verified against tifffile at runtime by plane_reader (maintainer OK)
    partial_reads: bool = True
    """Read only the chunks around the ROIs of an OME-Zarr plane when that is possible (background removal off, no rotation / flip /
    crop, an export of this app, few enough chunks). Same numbers either way (pinned by tests), so like ``fast_tiff_decoder`` it is not
    in the recipe and never makes a stored cell stale; False reads every plane whole."""
    read_ahead: bool = True
    """Each worker reads the next frames of a cube in a thread of its own while it reduces the current one (:class:`_FrameReads`).
    Changes when a frame is read, never what is read or computed (pinned by tests), so it is not in the recipe either; False reads each frame
    when it is needed, as before."""


@dataclass(frozen=True)
class FrameJob:
    path: str  # the plane's record path, as plane_reader.load_image_array_uncached takes it
    affine: np.ndarray  # the frame's 2x3 chromatic matrix (identity when there is none)
    ignore: np.ndarray | None = None  # ignore mask in processed space, already warped to this frame; None = none
    ignore_key: bytes | None = None
    """What the ignore mask is made from, for the staleness fingerprint (`scan_fingerprint.cell_hashes`): a digest of the *authored* mask pixels
    and of the chromatic warp that carries it to this frame (the geometry that rotates / crops it is in the recipe). The processed-space mask is
    a function of exactly these, so a plan made only to be checked (``build_scan_plan(resolve_masks=False)``) has the key and no array. None =
    no key was made (a hand-built job): the fingerprint then hashes ``ignore`` itself."""


@dataclass(frozen=True)
class CubeJob:
    """One cube: its ROIs (as they are in this cube) and its frames in wavelength order.

    ``roi_subset``: positions (in ``rois``, increasing) of the only ROIs to compute; None = all. The ROIs that are left out still count where
    they must: the reference rings leave out every ROI's sample disk. The numbers of a ROI are the same whether or not others are computed
    with it (pinned by a test), so a cube whose other cells are current can be refreshed for just the stale ROIs."""

    cube_pos: int
    rois: RoiSet
    frames: tuple[FrameJob, ...]
    roi_subset: tuple[int, ...] | None = None


@dataclass
class CubeResult:
    """Arrays are ``(n_rois, n_frames_of_the_cube, 2)``, last axis [sample, reference]. For a job with a ``roi_subset`` the first axis has one row
    per subset ROI, in the subset's order (``roi_subset`` echoes it)."""

    cube_pos: int
    values: dict[str, np.ndarray]
    std: np.ndarray
    n_valid: np.ndarray
    n_nominal: np.ndarray
    n_masked: np.ndarray
    seconds: dict[str, float] = field(default_factory=dict)  # busy time per stage, this cube
    roi_subset: tuple[int, ...] | None = None
    partial_frames: int = 0  # frames of this cube that were read as chunks instead of as whole planes
    index_seconds: float = 0.0  # time this cube spent reading and checking shard indexes (part of ``seconds["read"]``); KNOWN BOTTLENECK, see dataset/plane_reader.py
    crc_seconds: float = 0.0  # of which the CRC32C


IGNORE_LOOKUPS_KEPT = 64
"""How many (layout, ignore mask) lookups a worker keeps at most (~0.35 MB each for 336 k ROI pixels). A persistent mask needs one per wavelength, so
this covers a whole run; frames that each have their own mask just miss and cost what they would without the cache. A lookup is also
dropped as soon as its layout leaves the worker's `LayoutCache` (see `_Worker._watch`)."""
READ_PLANS_KEPT = 64
"""How many chunk-read plans a worker keeps at most (one per ROI layout and plane grid). Was unbounded: harmless at ~27 layouts per run, but with
the position correction there is one layout per wavelength and distinct shift, and an unbounded cache ran a worker out of memory (2026-12-06,
`docs/corrections_unification_plan_2026-12-06.md` section 11). Same numbers either way.

**A read plan or ignore lookup never keeps its layout alive**: holding the layout (~9 MB for 160 ROIs) to keep the
``id(layout)`` key valid would keep up to 64 + 64 layouts per worker alive beside the `LayoutCache`'s 40: with the position correction
on (a new layout per wavelength and position) that is ~1 GB per worker, 5.9 -> 13.2 GB for an LbL scan (plan doc section 16). So the entries
of a layout are dropped when the layout itself is freed (it left the `LayoutCache` and no cube uses it), so the layouts alive are the cache's.
Without the correction (26 layouts per run, all in the cache) nothing is dropped that was kept before."""

READ_AHEAD_FRAMES = 2
"""How many frames the reader thread may have read beyond the one being reduced (a frame of 160 ROIs is ~2-3 MB of pixels)."""


class _FrameReads:
    """The pixels of one cube's frames, frame by frame: ``get(k)`` gives ``(values at the ROIs or None, whole raw plane or None, seconds spent
    reading)``, exactly what the worker used to read itself (a chunk read when there is a plan, the whole plane when there is none or it fails).

    With ``ahead`` a thread of this worker process reads them in order, up to :data:`READ_AHEAD_FRAMES` before the frame being reduced, so the
    disk wait and the decoding (file reads and the blosc decoder release the interpreter lock) overlap the reduction of the frame before
    (docs/scan_speed_2026-12-01.md). Only *when* a frame is read changes: each read is the same call on the same plan, and every
    frame is reduced in order on the worker's own thread, so the numbers are the same bytes (pinned by tests/unit/test_lspri_scan_read_ahead.py).
    A read that raises is raised again by ``get`` of that frame, as before. Always ``close()`` it (the worker does, in a ``finally``)."""

    def __init__(self, paths: Sequence[str], plans: Sequence[plane_reader.PartialReadPlan | None], fast_tiff: bool, *, ahead: bool = True) -> None:
        self._paths, self._plans, self._fast_tiff = list(paths), list(plans), bool(fast_tiff)
        self._done: dict[int, object] = {}
        self._wanted = 0  # the frame the worker is on: the thread stays within READ_AHEAD_FRAMES of it
        self._stop = False
        self._cond = threading.Condition()
        self._thread: threading.Thread | None = None
        if ahead and len(self._paths) > 1:
            self._thread = threading.Thread(target=self._run, name="scan-read-ahead", daemon=True)
            self._thread.start()

    def _read(self, k: int) -> tuple[np.ndarray | None, np.ndarray | None, float]:
        started = time.perf_counter()
        plan = self._plans[k]
        at_rois = plane_reader.read_plane_pixels(self._paths[k], plan) if plan is not None else None
        raw = plane_reader.load_image_array_uncached(self._paths[k]) if at_rois is None else None
        return at_rois, raw, time.perf_counter() - started

    def _run(self) -> None:
        plane_reader.use_fast_tiff_decoder(self._fast_tiff)  # per thread: this one reads as the worker's own thread did
        for k in range(len(self._paths)):
            with self._cond:
                while not self._stop and k > self._wanted + READ_AHEAD_FRAMES:
                    self._cond.wait()
                if self._stop:
                    return
            try:
                item: object = self._read(k)
            except BaseException as exc:  # noqa: BLE001 - handed to the worker's thread, which raises it at this frame
                item = exc
            with self._cond:
                self._done[k] = item
                self._cond.notify_all()
            if isinstance(item, BaseException):
                return

    def get(self, k: int) -> tuple[np.ndarray | None, np.ndarray | None, float]:
        if self._thread is None:
            return self._read(k)
        with self._cond:
            self._wanted = k
            self._cond.notify_all()
            while k not in self._done:
                self._cond.wait()
            item = self._done.pop(k)
        if isinstance(item, BaseException):
            raise item
        return item  # type: ignore[return-value]

    def close(self) -> None:
        if self._thread is None:
            return
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        self._thread.join()  # at most the one read in progress
        self._done.clear()


def _forget_layout(worker_ref: weakref.ref, key: int) -> None:
    worker = worker_ref()
    if worker is not None:
        worker._forget(key)


class _Worker:
    """One worker's settings and caches."""

    def __init__(self, settings: ScanSettings) -> None:
        self.settings = settings
        self.layouts = LayoutCache()
        self.weights = BackgroundWeightsCache()
        self._exclusion: dict[tuple[str, tuple[int, int]], RoiExclusion] = {}
        self._processed_shape: dict[tuple[int, ...], tuple[int, int]] = {}
        self._subset_rois: dict[tuple[str, tuple[int, ...]], RoiSet] = {}
        # Chunk reads need the plane to be the processed frame as it is (no rotation / flip / crop) and no background estimate, which
        # looks at the whole frame. Layout -> read plan (None: too many chunks, read whole planes); the layout is kept so its id stays valid.
        self._chunk_reads = bool(
            settings.partial_reads and not settings.background.flatten_background_enabled and spatial_transform_is_identity(settings.geometry)
        )
        # (id(layout), grid) -> read plan, oldest first, READ_PLANS_KEPT; (id(layout), ignore_key) -> lookup, oldest first, IGNORE_LOOKUPS_KEPT.
        # Keyed by the layout's id without keeping the layout: `_watch` drops a layout's entries when it is freed, before its id can be reused.
        self._read_plans: OrderedDict[tuple, plane_reader.PartialReadPlan | None] = OrderedDict()
        self._ignore_lookups: OrderedDict[tuple[int, bytes], IgnoreLookup] = OrderedDict()
        self._watched: dict[int, weakref.finalize] = {}
        self.ignore_lookup_hits = self.ignore_lookup_misses = 0  # counted for the tests (not logged)

    def _watch(self, layout) -> int:
        """``id(layout)``, after making sure that the layout's read plans and lookups are dropped when it is freed (a weak reference: the
        entries never keep it alive). The finalizer runs when CPython frees the layout, so no new object can have its id meanwhile."""
        key = id(layout)
        if key not in self._watched:
            # The finalizer holds the worker only weakly: a strong reference would keep a dropped worker (and its LayoutCache, so the
            # layouts, so the finalizers) alive for good (`_trim_process` frees the worker between scans).
            done = weakref.finalize(layout, _forget_layout, weakref.ref(self), key)
            done.atexit = False
            self._watched[key] = done
        return key

    def _forget(self, key: int) -> None:
        self._watched.pop(key, None)
        for cache in (self._read_plans, self._ignore_lookups):
            for k in [k for k in cache if k[0] == key]:
                del cache[k]

    def mask_lookup(self, layout, frame: FrameJob) -> IgnoreLookup | None:
        """The ignore-mask lookup of ``frame`` on ``layout``, reused while the mask stays the same (a persistent mask: every cube at one
        wavelength). Keyed by the frame's ``ignore_key`` (a digest of the authored mask and its chromatic warp; the geometry is the run's), so two
        frames share a lookup only when their masks are the same pixels. None (the reduction asks the mask itself) without a key or a mask."""
        if frame.ignore is None or frame.ignore_key is None:
            return None
        key = (self._watch(layout), frame.ignore_key)
        cached = self._ignore_lookups.get(key)
        if cached is not None:
            self._ignore_lookups.move_to_end(key)
            self.ignore_lookup_hits += 1
            return cached
        self.ignore_lookup_misses += 1
        lookup = ignore_lookup(layout, frame.ignore)
        self._ignore_lookups[key] = lookup
        while len(self._ignore_lookups) > IGNORE_LOOKUPS_KEPT:
            self._ignore_lookups.popitem(last=False)
        return lookup

    def _read_plan(self, layout, grid: plane_reader.ZarrPlaneGrid) -> plane_reader.PartialReadPlan | None:
        key = (self._watch(layout), grid)
        if key in self._read_plans:
            self._read_plans.move_to_end(key)
            return self._read_plans[key]
        plan = self._read_plans[key] = plane_reader.partial_read_plan(grid, layout.needed_flat, PARTIAL_READ_MAX_SHARE)
        while len(self._read_plans) > READ_PLANS_KEPT:
            self._read_plans.popitem(last=False)
        return plan

    def processed_shape(self, raw: np.ndarray) -> tuple[int, int]:
        key = raw.shape
        if key not in self._processed_shape:
            self._processed_shape[key] = tuple(apply_spatial_preprocessing(raw, self.settings.geometry).shape[:2])
        return self._processed_shape[key]

    def exclusion(self, rs: RoiSet, shape: tuple[int, int]) -> RoiExclusion:
        """The ROI part of the background exclusion, grown by the dilatation once per ROI set and shape (the settings are fixed for a
        worker's run; the key's ROI set covers the roles, which decide what is excluded)."""
        key = (rs.key, shape)
        if key not in self._exclusion:
            dilation = int(self.settings.background.flatten_background_exclusion_dilation_px)
            self._exclusion[key] = grown_roi_exclusion(shape, list(rs.rois), dilation)
        return self._exclusion[key]

    def subset_rois(self, rs: RoiSet, subset: tuple[int, ...]) -> RoiSet:
        key = (rs.key, subset)
        if key not in self._subset_rois:
            self._subset_rois[key] = rs.subset(subset)
        return self._subset_rois[key]

    def run_job(self, job: CubeJob) -> CubeResult:
        """One job: an ordinary cube."""
        return self.run_cube(job)

    def run_cube(self, job: CubeJob) -> CubeResult:
        s = self.settings
        rs = job.rois
        subset = None if job.roi_subset is None else tuple(int(i) for i in job.roi_subset)
        run_rois = rs if subset is None else self.subset_rois(rs, subset)  # the ROIs this call computes
        n_frames = len(job.frames)
        values = {m: np.full((run_rois.n, n_frames, 2), np.nan) for m in s.methods}
        std = np.full((run_rois.n, n_frames, 2), np.nan)
        n_valid = np.zeros((run_rois.n, n_frames, 2), dtype=np.int32)
        n_nominal = np.zeros((run_rois.n, n_frames, 2), dtype=np.int32)
        n_masked = np.zeros((run_rois.n, n_frames, 2), dtype=np.int32)
        # Stage timing: "layout" is the pixel layout of the ROIs (built once per ROI set and affine, then cached) and the read plan made from it;
        # "read" is only the pixel fetch (chunks or whole plane); "prepare" the preprocessing of a whole plane; "reduce" the ROI means. Before, a chunk read's
        # layout time was inside "read" and a whole-plane read's inside "prepare", so the cost of the layouts was not visible on its own.
        # With read-ahead "read" is the reader thread's time and "read_wait" the part of it this thread had to wait for (the rest overlapped).
        seconds = {"layout": 0.0, "read": 0.0, "read_wait": 0.0, "prepare": 0.0, "reduce": 0.0}
        clock = time.perf_counter
        partial_frames = 0
        index_before = plane_reader.shard_index_seconds()
        # The chunk-read plan of every frame first (layouts are cached, so after the first cube this is lookups), so that the reads can run ahead.
        mark = clock()
        layouts: list = []
        plans: list[plane_reader.PartialReadPlan | None] = []
        for frame in job.frames:
            grid = plane_reader.ome_zarr_plane_grid(frame.path) if self._chunk_reads else None
            layout = plan = None
            if grid is not None:
                # The processed frame is the stored plane, so its shape is the grid's and the layout needs no pixels.
                layout = self.layouts.get(rs, frame.affine, (grid.height, grid.width), s.exclusion_mode, subset=subset)
                plan = self._read_plan(layout, grid)
            layouts.append(layout)
            plans.append(plan)
        seconds["layout"] += clock() - mark
        reads = _FrameReads([f.path for f in job.frames], plans, s.fast_tiff_decoder, ahead=s.read_ahead)
        cube_matrices = tuple(f.affine for f in job.frames)  # the cube's spectral frames: what each frame's working field is made from
        try:
            for k, frame in enumerate(job.frames):
                frame_layout = frame_prepare = 0.0
                mark = clock()
                at_rois, raw, frame_read = reads.get(k)
                now = clock()
                seconds["read_wait"] += now - mark
                mark = now
                layout = layouts[k]
                whole_counts = False  # the raw counts unchanged (chunk reads of an integer export): the reduction may take exact, faster sums
                if at_rois is not None:
                    partial_frames += 1
                    whole_counts = plane_reader.ome_zarr_chunks_are_small_integers(frame.path)
                else:
                    shape = self.processed_shape(raw)
                    layout = self.layouts.get(rs, frame.affine, shape, s.exclusion_mode, subset=subset)
                    now = clock()
                    frame_layout, mark = frame_layout + now - mark, now
                    at_rois = apply_preprocessing_at(
                        raw, layout.needed_flat, s.geometry, s.background, mask_settings=s.detection, external_mask=frame.ignore,
                        roi_exclusion=self.exclusion(rs, shape), weights_cache=self.weights,
                        working_field=WorkingField.of(frame.affine, cube_matrices),
                    )
                    raw = None  # the whole plane is not needed any more
                    now = clock()
                    frame_prepare, mark = frame_prepare + now - mark, now
                result = reduce_frame(
                    run_rois, None, frame.ignore, frame.affine, s.methods, trimmed_fraction=s.trimmed_fraction,
                    exclusion_mode=s.exclusion_mode, layout=layout, layout_values=at_rois, whole_counts=whole_counts,
                    mask_lookup=self.mask_lookup(layout, frame),
                )
                seconds["reduce"] += clock() - mark
                for m in s.methods:
                    values[m][:, k, :] = result.values[m]
                std[:, k, :] = result.std
                n_valid[:, k, :] = result.n_valid
                n_nominal[:, k, :] = result.n_nominal
                n_masked[:, k, :] = result.n_masked
                seconds["layout"] += frame_layout
                seconds["read"] += frame_read
                seconds["prepare"] += frame_prepare
        finally:
            reads.close()
        index_after = plane_reader.shard_index_seconds()
        return CubeResult(
            job.cube_pos, values, std, n_valid, n_nominal, n_masked, seconds, subset, partial_frames,
            index_after[0] - index_before[0], index_after[1] - index_before[1],
        )


_WORKER: _Worker | None = None  # the worker of this process (multiprocessing path)
_WORKER_RUN: int | None = None  # the run `_WORKER` belongs to: a task of another run gets a fresh worker (caches never leak between scans)
_SCAN_WORKER_BYTES = 600 * 1024 * 1024  # memory one scan worker process may need, for the automatic worker limit
_SCAN_WORKER_BYTES_VARYING = 1300 * 1024 * 1024  # the same when the cubes need different layouts (position correction; measured)
# The parent watch (a worker ends itself when the application is gone) lives in parent_watch.py, shared with the Sensorgram
# helper; these names stay for scan_pool.py and scan_check_process.py.
_parent_info = parent_info
_start_parent_watch = start_parent_watch

_run_numbers = itertools.count(1)


# Set in a worker of a warm pool by `_init_process` (a `multiprocessing.Barrier` for the pool's size, made by `scan_pool.WarmPool`): see `_ping_process`.
_START_BARRIER = None
START_BARRIER_WAIT_S = 120.0  # a worker waits this long for the others to be up (they import ~1,000 modules each: 2-6 s, far more on a busy machine)


def _init_process(
    low_priority: bool = False, parent: tuple[int, float] | None = None, watch_interval: float = PARENT_WATCH_SECONDS, start_barrier=None,
) -> None:
    global _START_BARRIER
    _START_BARRIER = start_barrier
    if low_priority:
        lower_process_priority()  # the window and the rest of the computer keep their turn (Preferences, default on)
    if parent is not None:
        _start_parent_watch(parent[0], parent[1], watch_interval)


def _run_in_process(run_number: int, settings: ScanSettings, jobs: tuple[CubeJob, ...]) -> list[CubeResult]:
    """Run some cubes of scan number ``run_number`` in this worker process. Settings travel with the task (a pool that stays warm serves
    several scans); the first task of a new scan makes a fresh :class:`_Worker`, which drops the caches of the previous one."""
    global _WORKER, _WORKER_RUN
    if _WORKER is None or _WORKER_RUN != run_number:
        _WORKER = None  # free the old caches before the new ones are built
        plane_reader.use_fast_tiff_decoder(settings.fast_tiff_decoder)
        _WORKER, _WORKER_RUN = _Worker(settings), run_number
    return [_WORKER.run_job(job) for job in jobs]


def _ping_process(pause: float = 0.0) -> int:
    """Start-up check of a warm pool: returns this worker's pid. A batch of pings must reach every worker once, so each ping keeps its worker busy:
    with a start barrier (a warm pool, `_init_process`) until every worker has taken one, else for ``pause`` seconds. The pause alone fails when a
    worker is slow to start (a busy machine): the first worker is free again before the last one is up and takes its ping too (6 of 8
    starts of a 2-worker pool gave one pid with 12 busy processes on 8 cores). A barrier that is broken (a worker never came) falls back to the pause."""
    barrier = _START_BARRIER
    if barrier is not None:
        try:
            barrier.wait(START_BARRIER_WAIT_S)
            return os.getpid()
        except threading.BrokenBarrierError:
            pass  # the pause below is what every ping did before the barrier
    time.sleep(pause)
    return os.getpid()


def _trim_process(pause: float = 0.0) -> int:
    """Between scans of a warm pool: drop this worker's caches (layouts, read plans, ...) so that an idle worker holds the imports only.
    Best effort: ``pause`` makes a batch of these reach each worker once; a worker that misses one drops its caches at its next scan."""
    global _WORKER, _WORKER_RUN
    _WORKER, _WORKER_RUN = None, None
    release_scratch()  # the reduction's work arrays (a few MB)
    gc.collect()
    time.sleep(pause)
    return os.getpid()


TASK_CUBES_MAX = 64  # the largest task measured; bigger gains nothing and makes progress and Cancel coarse
_TASK_BUSY_STAGES = ("layout", "read_wait", "prepare", "reduce")  # what the worker's own thread spends on a cube ("read" runs ahead of it)


def next_task_cubes(seconds_per_cube: float | None, target_seconds: float, remaining: int, workers: int, start: int) -> int:
    """How many cubes the next task holds when tasks are sized by time (``docs/roi_subset_scan_task_size_2026-12-02.md``).

    ``target_seconds / seconds_per_cube`` cubes, so a task lasts about ``target_seconds`` of a worker's time whatever a cube costs (1 ROI or all of
    them, chunk reads or whole planes, fast or slow disk); ``start`` while nothing has been measured. Never more than ``TASK_CUBES_MAX``. Near the
    end tasks shrink towards half a fair share of the ``remaining`` cubes, so one worker is not left with a long task while the others are idle, but
    never below a quarter of the timed size: shrinking all the way brought the small-task starvation back (1 ROI, 768 cubes: 50 tasks, 900 frames/s)."""
    size = start if seconds_per_cube is None else round(target_seconds / max(seconds_per_cube, 1e-6))
    size = max(1, min(size, TASK_CUBES_MAX))
    fair = -(-remaining // (2 * max(workers, 1)))  # ceiling division
    floor = -(-size // 4)
    return int(max(1, min(size, max(fair, floor), remaining)))


def layout_groups(jobs: Sequence[CubeJob]) -> list[list[CubeJob]]:
    """The jobs in groups that need the same pixel layouts (see :func:`group_by_layouts`); one group per job for other kinds of job."""
    if not all(isinstance(job, CubeJob) for job in jobs):
        return [[job] for job in jobs]
    groups: dict[tuple, list[CubeJob]] = {}
    for job in jobs:
        key = (job.rois.key, job.roi_subset, b"".join(np.ascontiguousarray(f.affine, dtype=np.float64).tobytes() for f in job.frames))
        groups.setdefault(key, []).append(job)
    return list(groups.values())


def group_by_layouts(jobs: Sequence[CubeJob]) -> list[CubeJob]:
    """``jobs`` with the cubes that need the same pixel layouts next to each other: same ROIs, same ROI subset, same affine for every
    frame. Groups keep the order of their first cube, cubes keep their order inside a group, so a run where every cube has the same layouts (no
    position correction, the usual case) keeps its order exactly.

    **Why.** Workers get a few neighbouring cubes at a time and build a layout (~0.1 s for 160 ROIs) the first time they meet it. With the
    position correction on, each snapped position has its own 26 layouts, and the slowly drifting position flips between neighbouring grid
    points from cube to cube, so a worker kept meeting "new" positions and rebuilt layouts: 475 s of layout work against 26 s without the
    correction, for 300 LbL cubes. Grouped: 193 s, the scan 120 -> 75 s (plan doc section 16). The order is only when a cube is computed: each
    result carries its ``cube_pos`` and its numbers do not depend on what ran before (the caches never change a result)."""
    return [job for group in layout_groups(jobs) for job in group]


def scan_cubes(
    jobs: Sequence[CubeJob],
    settings: ScanSettings,
    *,
    processes: int | None = None,
    cubes_per_task: int = 4,
    task_seconds: float | None = None,
    progress: Callable[[float, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    on_finished: Callable[[RunReport | None], None] | None = None,
    warm: object | None = None,
) -> Iterator[CubeResult]:
    """Run step 1 over ``jobs``, yielding one :class:`CubeResult` per cube **in completion order** (use ``cube_pos``).

    ``task_seconds`` (the app) sizes the tasks by measured time (:func:`next_task_cubes`); ``cubes_per_task`` is then only the size before the
    first measurement. None: every task holds ``cubes_per_task`` cubes. The numbers are the same either way.

    ``processes``: None (the default) = automatic: ``lspr_core.perf`` picks the number of worker processes and tunes it while the
    scan runs (the pool is created once at the largest size; the number of tasks in flight is the tuned count). A number = exactly
    that many (<= 1 runs in this process: tests and debugging). The results are identical at any count. Workers get ``cubes_per_task`` neighbouring
    cubes at a time, after :func:`group_by_layouts` has put the cubes that share their layouts next to each other: neighbours then share a ROI layout, so each worker builds a pixel layout once and keeps reusing it
    (handing out single cubes in any order made workers rebuild layouts). ``progress(fraction, message)`` is called
    once per finished cube; ``cancelled()`` is checked as often, and on True the remaining cubes are dropped and
    :class:`~..progress.Cancelled` is raised (cubes already yielded stay valid: each is complete). ``on_finished`` is called once after the
    last cube of a run that completed, with the ``lspr_core.perf`` report (workers, mode, rate) or None when ``processes`` was given.

    ``warm`` (performance mode, ``scan_pool.WarmPool``): run on worker processes that were started before and stay alive afterwards, instead of
    starting a pool for this scan and closing it at the end. Starting the workers costs 5-6 s (each imports ~1,000 modules), which is most of the
    time of a short refresh. The numbers are the same; a pool that breaks is discarded and the scan fails as it always did."""
    total = len(jobs)
    if total == 0:
        return
    groups = layout_groups(jobs)
    jobs = [job for group in groups for job in group]  # cubes that share their layouts run next to each other (`group_by_layouts`)
    # A worker keeps up to a cache's worth of layouts, and with layouts that change between cubes (the position correction) also builds new
    # ones while the old are still held: ~1.25 GB per worker against ~0.6 GB (LbL, 160 ROIs, plan doc section 16), so fewer workers fit.
    worker_bytes = _SCAN_WORKER_BYTES if len(groups) <= 1 or not isinstance(jobs[0], CubeJob) else _SCAN_WORKER_BYTES_VARYING
    unit = getattr(jobs[0], "UNIT", "cube")  # what one finished job is called in the progress text
    if any(f.ignore_key is not None and f.ignore is None for job in jobs for f in job.frames):
        raise ValueError("a frame has an ignore-mask key but no mask: this plan was built to be checked (resolve_masks=False), not to be scanned")
    if processes is not None and processes <= 1:
        plane_reader.use_fast_tiff_decoder(settings.fast_tiff_decoder)
        worker = _Worker(settings)
        for done, job in enumerate(jobs, start=1):
            if cancelled is not None and cancelled():
                raise Cancelled()
            yield worker.run_job(job)
            if progress is not None:
                progress(done / total, f"{unit} {done} of {total}")
        if on_finished is not None:
            on_finished(None)
        return
    step = max(int(cubes_per_task), 1)
    units = -(-total // step)  # the work as the worker-count tuner counts it: one unit = ``step`` cubes, whatever size the tasks have
    # Per-process memory: the interpreter with numpy/cv2 and the three caches, plus a few float32 planes (a guess to bound the pool, not a
    # promise; checked in docs/performance_tuning.md).
    run = None if processes is not None else get_runtime().begin(
        "analysis.scan", total_units=units, per_worker_bytes=worker_bytes, max_useful=units,
    )
    pool_size = max(int(processes), 1) if run is None else run.maximum
    in_flight = (lambda: pool_size) if run is None else (lambda: run.workers)
    low_priority = True if run is None else run.low_priority
    run_number = next(_run_numbers)
    try:
        if warm is not None:
            pool = warm.acquire(pool_size, low_priority)
        else:
            pool = ProcessPoolExecutor(max_workers=pool_size, initializer=_init_process, initargs=(low_priority, _parent_info()))
    except BaseException:
        if run is not None:
            run.close()  # no pool, no work: the cores go back to the other jobs
        raise
    try:
        position = 0  # cubes handed out
        seconds_per_cube: float | None = None  # measured on the finished tasks (``task_seconds`` only)
        pending: set = set()

        def top_up() -> None:
            nonlocal position
            while len(pending) < in_flight() and position < total:
                size = step if task_seconds is None else next_task_cubes(seconds_per_cube, task_seconds, total - position, pool_size, step)
                chunk = tuple(jobs[position:position + size])
                position += len(chunk)
                pending.add(pool.submit(_run_in_process, run_number, settings, chunk))

        done = 0
        try:
            try:
                top_up()
            except BrokenProcessPool:
                if warm is None or pending:
                    raise
                # A worker of the warm pool died while it was idle (killed, out of memory): start a new pool and try once more.
                warm.discard()
                pool = warm.acquire(pool_size, low_priority)
                top_up()
            while pending:
                finished, still = wait(pending, return_when=FIRST_COMPLETED)
                pending.clear()
                pending.update(still)
                for future in finished:
                    results = future.result()
                    for result in results:
                        done += 1
                        yield result
                        if progress is not None:
                            progress(done / total, f"{unit} {done} of {total}")
                    if task_seconds is not None and results:
                        measured = sum(r.seconds.get(stage, 0.0) for r in results for stage in _TASK_BUSY_STAGES) / len(results)
                        # Averaged with what came before: a worker's first cubes also build its pixel layouts.
                        seconds_per_cube = measured if seconds_per_cube is None else 0.5 * (seconds_per_cube + measured)
                    if run is not None:
                        run.unit_done(len(results) / step)
                if cancelled is not None and cancelled():
                    raise Cancelled()
                top_up()
        except BaseException as exc:
            for future in pending:
                future.cancel()
            if warm is not None and isinstance(exc, BrokenProcessPool):
                warm.discard()  # never hand the next scan a broken pool
            raise
    finally:
        if warm is None:
            pool.shutdown(wait=True)  # a pool made for this scan: wait for the workers that are still running a task, then close it
        if run is not None:
            run.close()  # a failed or cancelled scan gives its share of the cores back (a finished one is reported just below)
    report = run.finish() if run is not None else None
    if on_finished is not None:
        on_finished(report)
