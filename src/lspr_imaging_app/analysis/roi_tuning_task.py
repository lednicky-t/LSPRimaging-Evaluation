"""``RoiTuningTask``: the lattice scan and the metric fits of ROI position tuning, off the GUI thread (2026-10-29, step C3). Qt only for the task shell.

Two jobs, both reported through the app-wide task indicator (``threaded_task.ThreadedTask``): :meth:`start` scans every lattice position (``roi_tuning_run``,
worker processes from ``lspr_core.perf``), fits the Sensorgram's metric on every shifted copy and reduces them to the objectives; :meth:`refit` redoes only the fits
and the objectives of a matrix already in RAM (the user changed the fit, smoothing, ...). **The fits never run in this task's thread:** a fit loop next to the GUI
starves it of the interpreter lock (``docs/sensorgram_fit_freeze_2026-10-24.md``), so they go to a helper process (``trace_pool.TracePool``, kept for the next run,
closed in :meth:`shutdown`). Frames, masks and the matrix are shared with the GUI thread and never modified in place.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pathlib import Path

import numpy as np
from PyQt6.QtCore import QObject

from ..applog.events import log_event
from ..threaded_task import TaskRefused, ThreadedTask
from .baseline_drift import AnchorCubes
from .roi_tuning import Lattice, LatticeObjectives, TuningRegions, neighbours_within_shift, shifted_roi_set_each
from .roi_tuning_accept import SeedReport, seed_scan_file
from .roi_tuning_objectives import Ranking, rank
from .roi_tuning_run import (
    TuningError,
    TuningMatrix,
    check_tunable,
    compute_traces,
    objectives_for_points,
    objectives_from_traces,
    run_lattice_scan,
    scan_slots,
    SlotScan,
)
from .roi_tuning_search import CompassSettings, run_compass_search
from .scan_fingerprint import cell_hashes
from .scan_jobs import ScanSource, build_scan_plan, snapshot_source
from .scan_pool import WarmPool
from .settings import MetricSettings, StatisticsSettings
from .trace_pool import TracePool

logger = logging.getLogger(__name__)

TASK_ID = "analysis.tuning"
TASK_LABEL = "ROI position tuning"
SCAN_SHARE = 0.9
"""The scan is most of the work (49 s of ~52 s measured for 20 ROIs at 25 positions, 2026-10-28): the first 90 % of the bar. The fits (5-8 % of the time) and the
objectives fill the rest."""


@dataclass(frozen=True)
class TuningRequest:
    """Everything one tuning run is made from, as plain values (read on the GUI thread; the thread touches no module). ``cubes`` is the union of the two steps'
    cubes and the ``extra_cubes``, ascending; ``first_unix_ms`` / ``last_unix_ms`` are the acquisition span of each of them in that order.

    The drift baseline (2026-11-10): ``drift_anchors`` are the Sensorgram's anchor regions for these ROIs as cube numbers (None: it subtracts no curve);
    ``extra_cubes`` are the cubes scanned for them beside the two steps'; ``x_is_time``: the Sensorgram's x axis is time (the curve is fitted against it).
    A refit keeps the ``extra_cubes`` of the scan it refits and takes today's anchors."""

    roi_ids: tuple[int, ...]
    lattice: Lattice
    baseline_cubes: tuple[int, ...]
    signal_cubes: tuple[int, ...]
    formula_key: str
    metric: MetricSettings
    statistics: StatisticsSettings
    first_unix_ms: np.ndarray
    last_unix_ms: np.ndarray
    extra_cubes: tuple[int, ...] = ()
    drift_anchors: AnchorCubes | None = None
    x_is_time: bool = False
    search: CompassSettings | None = None
    """None = scan every position of ``lattice``; else a compass search with these settings (``roi_tuning_search``; the lattice is then not used)."""
    objective_key: str = "snr_smooth"
    """The objective a search follows (a lattice trial ranks afterwards, so it does not need it)."""

    @property
    def cubes(self) -> tuple[int, ...]:
        return tuple(sorted({*self.baseline_cubes, *self.signal_cubes, *self.extra_cubes}))

    @property
    def regions(self) -> TuningRegions:
        return TuningRegions((min(self.baseline_cubes), max(self.baseline_cubes)), (min(self.signal_cubes), max(self.signal_cubes)))


@dataclass
class TuningResult:
    """What a run leaves: the matrix (scan-level numbers), the metric traces made from it, and the objectives of those traces, with the request they were made for."""

    request: TuningRequest
    matrix: TuningMatrix
    traces: np.ndarray  # float64 [position, roi, cube]
    objectives: LatticeObjectives
    seconds: float = 0.0


@dataclass(frozen=True)
class _Refused:
    message: str


class RoiTuningTask(ThreadedTask):
    task_id = TASK_ID
    task_label = TASK_LABEL
    thread_name = "roi-tuning"
    crash_log = "The ROI position tuning crashed"
    stopped_message = "stopped: the dataset or the session changed"

    def __init__(
        self,
        on_result: Callable[[TuningResult], None] | None = None,
        parent: QObject | None = None,
        *,
        helper_process: bool = True,
        on_seeded: Callable[[SeedReport], None] | None = None,
        warm_pool: Callable[[], WarmPool | None] | None = None,
    ) -> None:
        """``helper_process=False`` fits in the task's own thread (tests and the command line only: never next to the GUI). ``on_seeded`` receives the report of
        a finished :meth:`seed` on the GUI thread. ``warm_pool`` (2026-11-30): asked on the GUI thread when a trial starts, answers the Performance mode's worker pool
        (``ScanTask.warm_pool``) or None; the lattice scan then runs on workers that are already started instead of starting its own (5-6 s)."""
        super().__init__(parent)
        self._warm_pool_source = warm_pool
        self._on_result_callback = on_result
        self._on_seeded_callback = on_seeded
        self._helper_process = helper_process
        self._pool: TracePool | None = None

    def set_helper_process(self, on: bool) -> None:
        """Fit in a helper process (True, the app) or in the task's own thread (False: tests and the command line only, never next to the GUI)."""
        self._helper_process = bool(on)
        if not on:
            pool, self._pool = self._pool, None
            if pool is not None:
                pool.shutdown()

    def set_warm_pool_source(self, source: Callable[[], WarmPool | None] | None) -> None:
        """Where a trial gets the Performance mode's worker pool from (None: it always starts its own workers). GUI thread."""
        self._warm_pool_source = source

    def shutdown(self) -> None:
        super().shutdown()
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown()

    # -- GUI thread -----------------------------------------------------------------------------------------------------------

    def start(self, source: ScanSource, request: TuningRequest, *, processes: int | None = None) -> None:
        """Begin a trial. ``processes=None`` (the app) lets ``lspr_core.perf`` choose; a number runs exactly that many (tests: 1 = in the task thread).
        Raises :class:`TuningError` for inputs that cannot be scanned (a cube that is not in the dataset)."""
        if self._running:
            raise RuntimeError("A ROI position trial is already running.")
        try:
            snapshot = snapshot_source(source, request.cubes)  # the only place the modules are read
        except ValueError as exc:
            raise TuningError(str(exc)) from exc
        warm = self._warm_pool_source() if self._warm_pool_source is not None else None  # GUI thread, like the snapshot
        self._begin_run()
        self._start_thread(lambda: self._scan_and_fit(snapshot, request, processes, warm))

    def refit(self, matrix: TuningMatrix, request: TuningRequest) -> None:
        """Redo the fits and objectives for the matrix in hand under the request's metric, formula and statistics. No scan."""
        if self._running:
            raise RuntimeError("A ROI position trial is already running.")
        self._begin_run()
        self._start_thread(lambda: self._fit(matrix, request, 0.0, time.perf_counter()))

    def seed(
        self,
        matrix: TuningMatrix,
        ranking: Ranking,
        before: ScanSource,
        after: ScanSource,
        store_path: Path,
        dataset_label: str = "",
    ) -> None:
        """Accept's second half, off the GUI thread: copy the best positions' numbers of the moved ROIs into the scan file (``roi_tuning_accept``). ``before`` /
        ``after``: snapshots of the app (``snapshot_source`` over the matrix's cubes) taken before and after the ROIs were moved. Always ends with a
        :class:`~.roi_tuning_accept.SeedReport`, also when it writes nothing."""
        if self._running:
            raise RuntimeError("A ROI position trial is already running.")
        self._begin_run()
        self._start_thread(lambda: self._seed(matrix, ranking, before, after, Path(store_path), dataset_label))

    # -- the task thread ------------------------------------------------------------------------------------------------------

    def _seed(self, matrix: TuningMatrix, ranking: Ranking, before: ScanSource, after: ScanSource, store_path: Path, label: str) -> object:
        self._emit_progress(0.0, "Saving the numbers of the moved ROIs")
        try:
            cubes = matrix.cube_indices
            plan_before = build_scan_plan(before, cubes=cubes, resolve_masks=False)
            plan_after = build_scan_plan(after, cubes=cubes, resolve_masks=False)
        except ValueError as exc:
            return SeedReport(False, f"The numbers were not saved ({exc}); the next scan computes the moved ROIs.")
        return seed_scan_file(store_path, matrix, ranking, plan_before, plan_after, dataset_label=label)

    def _scan_and_fit(self, snapshot: ScanSource, request: TuningRequest, processes: int | None, warm: WarmPool | None = None) -> object:
        started = time.perf_counter()
        self._emit_progress(0.0, "Preparing the frames")
        try:
            plan = build_scan_plan(snapshot, cubes=request.cubes)
            ids = list(plan.roi_ids)
            gone = [r for r in request.roi_ids if r not in ids]
            if gone:
                raise TuningError(f"ROI {gone[0]} is no longer in the scan; select the ROIs again.")
            if request.search is not None:
                try:
                    return self._search(plan, request, processes, warm, started)
                finally:
                    if warm is not None:
                        warm.trim()
            try:
                matrix = run_lattice_scan(
                    plan, [ids.index(r) for r in request.roi_ids], request.lattice, processes=processes,
                    progress=lambda fraction, message: self._emit_progress(SCAN_SHARE * fraction, f"Trying positions: {message}"),
                    cancelled=self._cancel_event.is_set, warm=warm,
                )
            finally:
                if warm is not None:
                    warm.trim()  # the workers keep their imports, not the 25 pixel layouts of this trial (as after a scan); also after a cancel or a failure
            return self._fit(matrix, request, SCAN_SHARE, started)
        except TuningError as exc:
            return _Refused(str(exc))

    def _search(self, plan, request: TuningRequest, processes: int | None, warm: WarmPool | None, started: float) -> TuningResult:
        """The compass search (``roi_tuning_search``) on the scan, the fits and the ranking of this task: every pass scans the positions the ROIs still want in one read of the
        frames, fits the new ones in the helper process, and ranks everything visited so far to decide the next block."""
        ids = list(plan.roi_ids)
        selected = [ids.index(r) for r in request.roi_ids]
        check_tunable(plan, selected)
        settings = request.search
        rs = plan.jobs[0].rois
        roi_ids = tuple(int(plan.roi_ids[i]) for i in selected)
        roi_xy = np.column_stack([rs.cx[selected], rs.cy[selected]]).astype(np.float64)
        base_hashes = np.asarray(cell_hashes(plan), dtype=np.uint64)[:, selected]
        reach = settings.limit * settings.finest_step_px * 2 ** 0.5  # the longest move any ROI may make (a corner of the range)
        pairs = tuple((int(plan.roi_ids[a]), int(plan.roi_ids[k])) for a, k in neighbours_within_shift(rs, selected, reach))
        cube_indices, wavelengths = tuple(plan.cube_indices), tuple(plan.wavelength_axis_nm)
        if self._helper_process and self._pool is None:
            self._pool = TracePool()
        runner = None if self._pool is None else self._pool.run
        # One pool of workers for all the passes: a pool per pass paid its start (5-6 s) and its cold caches (layouts, shard indexes) again and again (2026-11-30: 30 s per pass
        # for 8 positions). The Performance mode's warm pool is used when there is one; else the search owns a pool and closes it at the end.
        own_pool = WarmPool() if warm is None and (processes is None or processes > 1) else None
        pool = warm if warm is not None else own_pool

        def scan(offsets: np.ndarray, pass_number: int, progress, active: np.ndarray):
            # Only the ROIs that still look for positions are reduced (a finished ROI would cost as much as an active one); the others stay at their places in the ROI set, as
            # every ROI that is not tuned does, and their columns are left empty.
            columns = np.flatnonzero(active)
            subset = [selected[i] for i in columns]
            sets = [shifted_roi_set_each(rs, subset, offsets[k, columns]) for k in range(len(offsets))]
            relay = None if progress is None else (lambda fraction, message: self._emit_progress(SCAN_SHARE * fraction, f"Searching, {message}"))
            part = scan_slots(plan, subset, sets, processes=processes, progress=relay, cancelled=self._cancel_event.is_set, warm=pool, label=f"search pass {pass_number}")
            shape = (len(offsets), len(cube_indices), len(selected), len(wavelengths), 2)
            full = {name: np.full(shape, np.nan) if name in ("mean", "std") else np.zeros(shape, dtype=np.uint32) for name in ("mean", "std", "n_valid", "n_nominal", "n_masked")}
            for name, array in full.items():
                array[:, :, columns] = getattr(part, name)
            return SlotScan(seconds=part.seconds, **full)

        def traces(scanned, real: np.ndarray) -> np.ndarray:
            part = TuningMatrix(
                Lattice(1, 1.0), roi_ids, roi_xy, cube_indices, wavelengths, scanned.mean, scanned.std, scanned.n_valid, scanned.n_nominal, scanned.n_masked, base_hashes,
                point_offsets=np.zeros((len(real), 2)), visited=real,
            )
            return compute_traces(part, request.formula_key, request.metric, runner=runner, cancelled=self._cancel_event.is_set)

        def objectives(trace_rows: np.ndarray, offsets: np.ndarray) -> LatticeObjectives:
            return objectives_for_points(
                roi_ids, offsets, cube_indices, trace_rows, request.regions, request.first_unix_ms, request.last_unix_ms, request.statistics, request.drift_anchors,
                request.x_is_time,
            )

        try:
            outcome = run_compass_search(
                len(selected), len(cube_indices), len(wavelengths), settings, scan=scan, traces=traces, objectives=objectives,
                best=lambda obj: rank(obj, request.objective_key).best, progress=lambda fraction, message: self._emit_progress(SCAN_SHARE * fraction, f"Searching, {message}"),
                cancelled=self._cancel_event.is_set,
            )
        finally:
            if own_pool is not None:
                own_pool.shutdown()
        matrix = TuningMatrix(
            Lattice(1, 1.0), roi_ids, roi_xy, cube_indices, wavelengths, outcome.mean, outcome.std, outcome.n_valid, outcome.n_nominal, outcome.n_masked, base_hashes, pairs,
            {"wall_s": time.perf_counter() - started, **outcome.busy}, point_offsets=outcome.offsets, visited=outcome.visited, at_limit=outcome.at_limit,
            search_range_px=settings.limit * settings.finest_step_px, search_centres_px=outcome.centres_px, search_window_px=outcome.window_px,
        )
        self._emit_progress(SCAN_SHARE, "Ranking the positions")
        final = objectives(outcome.traces, outcome.offsets)
        seconds = time.perf_counter() - started
        log_event(
            logger, "tuning.fitted", logging.INFO, positions=len(outcome.offsets), rois=len(roi_ids), cubes=len(cube_indices), seconds=round(seconds, 2),
            fit_method=request.metric.fit_method, from_scan=True, drift_baseline=request.drift_anchors is not None, anchor_cubes=len(request.extra_cubes),
            search_passes=outcome.passes, search_slots=outcome.slots, visited=int(outcome.visited.sum()), at_limit=int(outcome.at_limit.sum()),
        )
        return TuningResult(request, matrix, outcome.traces, final, seconds)

    def _fit(self, matrix: TuningMatrix, request: TuningRequest, done: float, started: float) -> object:
        self._emit_progress(done, "Fitting the metric")
        if self._helper_process and self._pool is None:
            self._pool = TracePool()
        traces = compute_traces(
            matrix, request.formula_key, request.metric, runner=None if self._pool is None else self._pool.run, cancelled=self._cancel_event.is_set,
            progress=lambda finished, total: self._emit_progress(done + (1.0 - done) * 0.9 * finished / max(total, 1), "Fitting the metric"),
        )
        objectives = objectives_from_traces(
            matrix, traces, request.regions, request.first_unix_ms, request.last_unix_ms, request.statistics, request.drift_anchors, request.x_is_time
        )
        seconds = time.perf_counter() - started
        log_event(
            logger, "tuning.fitted", logging.INFO, positions=len(matrix.offsets), rois=len(matrix.roi_ids), cubes=len(matrix.cube_indices),
            seconds=round(seconds, 2), fit_method=request.metric.fit_method, from_scan=done > 0.0, drift_baseline=request.drift_anchors is not None,
            anchor_cubes=len(request.extra_cubes),
        )
        return TuningResult(request, matrix, traces, objectives, seconds)

    # -- back on the GUI thread -----------------------------------------------------------------------------------------------

    def _failure_message(self, error: BaseException) -> str:
        return f"The ROI position trial failed: {error}"

    def _on_result(self, result: object) -> tuple[str, object]:
        if isinstance(result, _Refused):
            raise TaskRefused(result.message)
        if isinstance(result, SeedReport):
            if self._on_seeded_callback is not None:
                self._on_seeded_callback(result)
            if result.written:
                return f"Saved the numbers of {len(result.roi_ids)} moved ROIs for {result.cubes} cubes in {result.seconds:.1f} s.", result
            return result.reason, result
        assert isinstance(result, TuningResult)
        if self._on_result_callback is not None:
            self._on_result_callback(result)
        matrix = result.matrix
        return (
            (f"Tried {len(matrix.offsets)} positions of {len(matrix.roi_ids)} ROIs over {len(matrix.cube_indices)} cubes in {result.seconds:.0f} s."
             if not matrix.is_search else
             f"Searched {int(matrix.visited.sum())} positions of {len(matrix.roi_ids)} ROIs ({matrix.visited.sum() / max(len(matrix.roi_ids), 1):.0f} each) over {len(matrix.cube_indices)} cubes in {result.seconds:.0f} s."),
            result,
        )


def cubes_text(cubes: Sequence[int]) -> str:
    """'2-32' for a run of cubes, else '2, 5, 9': for sentences about a step."""
    cubes = sorted(cubes)
    if not cubes:
        return "no cubes"
    return f"{cubes[0]}-{cubes[-1]}" if cubes[-1] - cubes[0] + 1 == len(cubes) and len(cubes) > 1 else ", ".join(str(c) for c in cubes)
