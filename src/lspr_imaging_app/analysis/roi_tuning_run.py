"""ROI position tuning, step C2 (2026-10-29): the heavy part, run once and objective-free. No Qt, nothing stored on disk.

:func:`run_lattice_scan` moves the selected ROIs over a :class:`~.roi_tuning.Lattice` of centres and scans the cubes of the baseline and the signal step at
every lattice position with the real ``scan_cubes``; the result is a :class:`TuningMatrix` holding **the scan-level numbers** (mean, std, pixel counts per
position, cube, ROI, wavelength and side: the same arrays a ``scan.h5`` cell has). :func:`compute_traces` turns a matrix into the Sensorgram's metric
traces; ``roi_tuning.lattice_objectives`` and ``roi_tuning_objectives.rank`` then give the numbers the user ranks by. Keeping the scan-level numbers (not just
traces) is what lets a change of fit method or formula re-rank without a rescan, and lets Accept copy the best position's numbers into ``scan.h5``.

Why a shifted copy is just a ROI at another place: nothing new enters the pixels. The scan, its staleness hash and the fits already do everything; the
position-0 numbers equal the normal scan's, cell for cell (tools/roi_tuning_lab ``--check`` and the tests of this step pin that). ROIs are shifted *together*,
one scan per lattice position for all of them, which equals shifting each alone while no two ROIs are close enough to touch each other's reference ring
(``roi_tuning.neighbours_within_reach``); a matrix lists the pairs that are (``interacting_pairs``) so the screen can say its numbers for those are approximate.

Units and spaces: offsets are in processed image pixels (see ``roi_tuning``); numbers are as stored in ``scan.h5``. Parallel work takes its worker count from
``lspr_core.perf`` through ``scan_cubes(processes=None)``; results are placed by their (cube, wavelength) frame, so the order in which workers finish cannot change them.
Every frame is read once and reduced at every position (``scan_lattice``, 2026-11-30).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

import numpy as np

from ..applog.events import log_event
from ..domain.roi_shapes import MaskShape
from ..progress import Cancelled
from .baseline_drift import AnchorCubes, regions_from_cubes
from .roi_tuning import (
    Lattice,
    LatticeObjectives,
    TuningRegions,
    lattice_objectives,
    neighbours_within_reach,
    region_membership,
    shifted_roi_set,
)
from .scan import scan_cubes
from .scan_lattice import LatticeJob
from .scan_fingerprint import cell_hashes
from .scan_jobs import ScanPlan
from .settings import MetricSettings, StatisticsSettings
from .step_stats import StepMembership, membership_segments
from .trace_fit import TraceInput, traces_from_inputs

logger = logging.getLogger(__name__)

SAMPLE, REFERENCE = 0, 1
BYTES_PER_ELEMENT = 8 + 8 + 4 + 4 + 4
"""mean + std (float64) and n_valid, n_nominal, n_masked (uint32) for one (position, cube, ROI, wavelength, side)."""

TraceRunner = Callable[
    [list[tuple[int, TraceInput]], str, MetricSettings, "Callable[[], bool] | None", "Callable[[int, int], None] | None"],
    "tuple[dict[int, np.ndarray], bool]",
]
"""The shape of ``TracePool.run``: ``(jobs, formula_key, metric, cancelled, progress) -> (traces by job key, cancelled before the end)``."""


class TuningError(ValueError):
    """A run that cannot be made. The message is a plain sentence for the status bar."""


def check_tunable(plan: ScanPlan, selected: Sequence[int]) -> None:
    """Raise :class:`TuningError` unless ``selected`` (positions in the plan's ROI set) can be tuned by moving the centre."""
    if not selected:
        raise TuningError("Select at least one ROI first.")
    if not plan.jobs:
        raise TuningError("There are no cubes to scan.")
    rs = plan.jobs[0].rois
    if any(job.rois.key != rs.key for job in plan.jobs):
        raise TuningError("The ROIs change over the experiment (a ROI geometry timeline); position tuning does not support that yet.")
    if len(set(selected)) != len(selected) or any(not 0 <= i < rs.n for i in selected):
        raise TuningError("The selected ROIs are not part of the scan.")
    free_form = [int(plan.roi_ids[i]) for i in selected if not rs.vectorised[i]]  # not a circle: tuning is built for circles only
    if free_form:
        shown = ", ".join(str(r) for r in free_form[:3]) + (" ..." if len(free_form) > 3 else "")
        only_masks = all(isinstance(rs.rois[i].shape, MaskShape) for i in selected if not rs.vectorised[i])
        if only_masks:
            what = "is a free-form ROI" if len(free_form) == 1 else "are free-form ROIs"
        else:
            what = "is not a circle" if len(free_form) == 1 else "are not circles"
        raise TuningError(f"ROI {shown} {what} and cannot be tuned by moving its centre.")
    if "mean" not in plan.settings.methods:
        raise TuningError("Position tuning needs the 'mean' reduction in the scan settings.")


@dataclass(frozen=True)
class TuningCost:
    """What a run would do, before it starts (the screen shows it and asks before a long one)."""

    positions: int
    rois: int
    cubes: int
    frames: int  # frames read: every position reads the same frames again
    matrix_bytes: int  # RAM the finished matrix holds


def estimate_cost(plan: ScanPlan, n_selected: int, lattice: Lattice) -> TuningCost:
    """Frames and memory of a run of ``lattice`` over the cubes of ``plan`` for ``n_selected`` ROIs."""
    frames = lattice.n_points * plan.n_frames
    shape = lattice.n_points * len(plan.jobs) * n_selected * len(plan.wavelength_axis_nm) * 2
    return TuningCost(lattice.n_points, n_selected, len(plan.jobs), frames, shape * BYTES_PER_ELEMENT)


@dataclass
class TuningMatrix:
    """The scan-level numbers of every lattice position. Arrays are ``[position, cube, roi, wavelength, side]`` (``side``: 0 sample, 1 reference), the ROI
    axis holding only the tuned ROIs (``roi_ids``). ``base_hashes[cube, roi]``: the ordinary scan's cell hash of each tuned ROI at its **unmoved** place, for
    asking later whether what the matrix was made from has changed. A matrix is complete or does not exist (a cancelled run returns nothing)."""

    lattice: Lattice
    roi_ids: tuple[int, ...]
    roi_xy: np.ndarray  # float64 [roi, 2]: the centres (processed px) the offsets are relative to
    cube_indices: tuple[int, ...]
    wavelength_nm: tuple[float, ...]
    mean: np.ndarray
    std: np.ndarray
    n_valid: np.ndarray
    n_nominal: np.ndarray
    n_masked: np.ndarray
    base_hashes: np.ndarray  # uint64 [cube, roi]
    interacting_pairs: tuple[tuple[int, int], ...] = ()  # (ROI id, ROI id) that can touch each other's reference ring over this lattice
    seconds: dict[str, float] = field(default_factory=dict)
    point_offsets: np.ndarray | None = None
    """``float64 [position, 2]`` for a **search** result (``roi_tuning_search``): the positions any ROI visited, (0, 0) among them. None = the lattice's own offsets."""
    visited: np.ndarray | None = None
    """``bool [position, roi]`` for a search result: which ROI was scanned at which position (every other entry of the arrays is NaN / 0 and means "not tried"). None = all."""
    at_limit: np.ndarray | None = None
    """``bool [roi]`` for a search result: the ROI's walk stopped at the search's range limit, so its peak may lie further out."""
    search_range_px: float = 0.0
    search_centres_px: np.ndarray | None = None
    """``float64 [roi, 2]`` for a search result: where each ROI's walk ended. The ranking judges a ROI only in the window of ``search_window_px`` around it (``roi_tuning_search.windowed``)."""
    search_window_px: np.ndarray | None = None

    @property
    def offsets(self) -> np.ndarray:
        return self.lattice.offsets() if self.point_offsets is None else self.point_offsets

    @property
    def is_search(self) -> bool:
        return self.visited is not None

    @property
    def nbytes(self) -> int:
        return int(sum(a.nbytes for a in (self.mean, self.std, self.n_valid, self.n_nominal, self.n_masked, self.base_hashes)))

    def trace_inputs(self) -> list[tuple[int, TraceInput]]:
        """One ``TraceInput`` per (position, ROI), keyed ``position * n_rois + roi``: the same inputs ``scan_trace.trace_input`` makes from a stored scan
        (every cube counts as scanned: the matrix is complete)."""
        n_points, n_cubes, n_rois = self.mean.shape[:3]
        axis = np.asarray(self.wavelength_nm, dtype=np.float64)
        cubes = np.asarray(self.cube_indices, dtype=np.int64)
        scanned = np.ones(n_cubes, dtype=bool)
        jobs: list[tuple[int, TraceInput]] = []
        for k in range(n_points):
            for j in range(n_rois):
                if self.visited is not None and not self.visited[k, j]:
                    continue  # a search did not scan this ROI at this position: no numbers, no fit
                sample, reference = self.mean[k, :, j, :, SAMPLE], self.mean[k, :, j, :, REFERENCE]
                usable = (
                    np.isfinite(sample) & np.isfinite(reference) & (self.n_valid[k, :, j, :, SAMPLE] > 0) & (self.n_valid[k, :, j, :, REFERENCE] > 0)
                )
                jobs.append((k * n_rois + j, TraceInput(axis, sample, reference, usable, scanned, cubes)))
        return jobs


FRAME_WORK_PER_JOB = 80000
"""Roughly how many (position x ROI x frame) reductions one job should hold, about 10 s of work: a job builds the layouts of every position once, so it wants many frames
(real run 2026-11-30, 12 ROIs x 81 positions: 78 jobs of <= 32 frames spent 23 % of the busy time on layouts; a job per wavelength builds each set once), but a job must
stay short enough for progress and cancel. ~0.12 ms per (position x ROI x frame) measured on the real run (1.66 ms per frame and position at 12 ROIs; 14.5 ms at 160
ROIs, 2026-10-28 doc). The numbers never depend on it (pinned by a test)."""
MIN_FRAMES_PER_JOB, MAX_FRAMES_PER_JOB = 8, 128


def frames_per_job(n_points: int, n_rois: int) -> int:
    return max(MIN_FRAMES_PER_JOB, min(MAX_FRAMES_PER_JOB, FRAME_WORK_PER_JOB // max(n_points * n_rois, 1)))


def lattice_jobs(plan: ScanPlan, selected: Sequence[int], sets: Sequence, per_job: int) -> list[LatticeJob]:
    """The :class:`~.scan_lattice.LatticeJob` list of a trial: the frames of every cube grouped by chromatic affine (a layout belongs to an affine; in a real run that is one
    wavelength, the same in every cube), each group cut into runs of at most ``per_job`` frames, groups in order of first appearance."""
    groups: dict[bytes, list[tuple[int, int, object]]] = {}
    for p, job in enumerate(plan.jobs):
        for frame, column in zip(job.frames, plan.axis_positions[p], strict=True):
            groups.setdefault(np.ascontiguousarray(frame.affine, dtype=np.float64).tobytes(), []).append((p, int(column), frame))
    jobs: list[LatticeJob] = []
    for members in groups.values():
        for start in range(0, len(members), per_job):
            chunk = members[start:start + per_job]
            jobs.append(LatticeJob(
                len(jobs), tuple(sets), tuple(selected), tuple(frame for _, _, frame in chunk),
                tuple(p for p, _, _ in chunk), tuple(column for _, column, _ in chunk),
            ))
    return jobs


@dataclass
class SlotScan:
    """The scan-level numbers of a list of ROI sets ("slots"): arrays are ``[slot, cube, roi, wavelength, side]`` like the matrix's, ``seconds`` the busy time per stage."""

    mean: np.ndarray
    std: np.ndarray
    n_valid: np.ndarray
    n_nominal: np.ndarray
    n_masked: np.ndarray
    seconds: dict[str, float]


def scan_slots(
    plan: ScanPlan,
    selected: Sequence[int],
    sets: Sequence,
    *,
    processes: int | None = None,
    progress: Callable[[float, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    warm: object | None = None,
    label: str = "",
) -> SlotScan:
    """Scan every ROI set of ``sets`` over the cubes of ``plan`` for the ROIs at ``selected``: each frame is read once and reduced for every set (``scan_lattice``).
    The sets are whatever the caller wants tried: a lattice (every ROI shifted by the same offset) or a search's slots (a shift of its own per ROI). A cancel raises
    :class:`~..progress.Cancelled` and returns nothing (a partial matrix would rank positions on unequal data)."""
    t_start = time.perf_counter()
    n_points, n_cubes, n_rois, n_wl = len(sets), len(plan.jobs), len(selected), len(plan.wavelength_axis_nm)
    # One job = frames that share a chromatic affine, all slots at once: each frame is read once and reduced in every slot (``scan_lattice``). The ordinary
    # scan's job per (position, cube) read every frame again for every position.
    per_job = frames_per_job(n_points, n_rois)
    jobs = lattice_jobs(plan, selected, sets, per_job)
    # Logged before the scan starts, so a run that is cancelled or never finishes still says how big it was (the summary below is written only at the end).
    log_event(
        logger, "tuning.lattice_start", logging.INFO, positions=n_points, rois=n_rois, cubes=n_cubes, wavelengths=n_wl, frames=sum(len(j.frames) for j in jobs), jobs=len(jobs),
        frames_per_job=per_job, processes=processes if processes is not None else "tuned", warm_pool=warm is not None, step=label,
    )
    shape = (n_points, n_cubes, n_rois, n_wl, 2)
    mean = np.full(shape, np.nan)
    std = np.full(shape, np.nan)
    n_valid = np.zeros(shape, dtype=np.uint32)
    n_nominal = np.zeros(shape, dtype=np.uint32)
    n_masked = np.zeros(shape, dtype=np.uint32)
    placed = np.zeros((n_cubes, n_wl), dtype=bool)  # per (cube, wavelength) frame
    expected = np.zeros((n_cubes, n_wl), dtype=bool)
    for p in range(n_cubes):
        expected[p, np.asarray(plan.axis_positions[p], dtype=np.intp)] = True
    busy: dict[str, float] = {}
    frame_reads = partial = jobs_done = 0
    for result in scan_cubes(jobs, plan.settings, processes=processes, cubes_per_task=1, progress=progress, cancelled=cancelled, warm=warm):
        for i, (p, column) in enumerate(zip(result.cube_of, result.column_of, strict=True)):
            if placed[p, column]:
                raise RuntimeError(f"cube position {p}, wavelength column {column} was returned twice")
            mean[:, p, :, column, :] = result.values["mean"][:, :, i, :]  # [position, roi, side]
            std[:, p, :, column, :] = result.std[:, :, i, :]
            n_valid[:, p, :, column, :] = result.n_valid[:, :, i, :]
            n_nominal[:, p, :, column, :] = result.n_nominal[:, :, i, :]
            n_masked[:, p, :, column, :] = result.n_masked[:, :, i, :]
            placed[p, column] = True
        frame_reads += len(result.cube_of)
        partial += result.partial_frames
        jobs_done += 1
        log_event(  # one line per finished job (a run of frames, all positions): where the busy time of a slow run goes
            logger, "tuning.lattice_job", logging.DEBUG, job=jobs_done, of=len(jobs), frames=len(result.cube_of), partial_frames=result.partial_frames,
            elapsed_s=round(time.perf_counter() - t_start, 2), **{f"busy_{k}_s": round(v, 3) for k, v in result.seconds.items()},
        )
        for name, seconds in result.seconds.items():
            busy[name] = busy.get(name, 0.0) + seconds
    if cancelled is not None and cancelled():
        raise Cancelled()
    if (placed != expected).any():
        raise RuntimeError(f"{int((expected & ~placed).sum())} of {int(expected.sum())} (cube, wavelength) frames are missing")
    wall = time.perf_counter() - t_start
    log_event(
        logger, "tuning.lattice_scan", logging.INFO, positions=n_points, rois=n_rois, cubes=n_cubes, frames=frame_reads * n_points, frame_reads=frame_reads, partial_frames=partial, jobs=len(jobs),
        wall_s=round(wall, 2), frames_per_s=round(frame_reads * n_points / wall, 1) if wall > 0 else 0.0,
        processes=processes if processes is not None else "tuned", warm_pool=warm is not None, step=label, **{f"busy_{k}_s": round(v, 2) for k, v in busy.items()},
    )
    return SlotScan(mean, std, n_valid, n_nominal, n_masked, {"wall_s": wall, **busy})


def run_lattice_scan(
    plan: ScanPlan,
    selected: Sequence[int],
    lattice: Lattice,
    *,
    processes: int | None = None,
    progress: Callable[[float, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    warm: object | None = None,
) -> TuningMatrix:
    """Scan every lattice position of the ROIs at ``selected`` (positions in the plan's ROI set, ``plan.roi_ids`` order) over the cubes of ``plan``.

    ``plan``: a scan plan of just the cubes of the two steps (``build_scan_plan(source, cubes=...)``) with its masks resolved. ``processes``: None = the
    tuned count of ``lspr_core.perf`` (the app), a number = exactly that many (<= 1 runs in this process: tests). ``progress(fraction, message)`` is called
    once per finished job (a run of frames, all positions: ``scan_lattice``); ``cancelled()`` is checked as often and a True raises :class:`~..progress.Cancelled` (nothing is returned: a
    partial matrix would rank positions on unequal data). Raises :class:`TuningError` for a selection that cannot be tuned. No file is touched."""
    selected = [int(i) for i in selected]
    check_tunable(plan, selected)
    rs = plan.jobs[0].rois
    offsets = lattice.offsets()
    roi_ids = tuple(int(plan.roi_ids[i]) for i in selected)
    pairs = tuple((int(plan.roi_ids[a]), int(plan.roi_ids[k])) for a, k in neighbours_within_reach(rs, selected, lattice))
    sets = [shifted_roi_set(rs, selected, float(dx), float(dy)) for dx, dy in offsets]
    base_hashes = np.asarray(cell_hashes(plan), dtype=np.uint64)[:, selected]
    scanned = scan_slots(plan, selected, sets, processes=processes, progress=progress, cancelled=cancelled, warm=warm, label="lattice")
    return TuningMatrix(
        lattice, roi_ids, np.column_stack([rs.cx[selected], rs.cy[selected]]).astype(np.float64), tuple(plan.cube_indices),
        tuple(plan.wavelength_axis_nm), scanned.mean, scanned.std, scanned.n_valid, scanned.n_nominal, scanned.n_masked, base_hashes, pairs, scanned.seconds,
    )


def compute_traces(
    matrix: TuningMatrix,
    formula_key: str,
    metric: MetricSettings,
    *,
    runner: TraceRunner | None = None,
    cancelled: Callable[[], bool] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> np.ndarray:
    """The Sensorgram's metric trace of every (position, ROI): ``float64 [position, roi, cube]`` in nm, NaN where a fit has no value.

    ``runner`` (the app passes ``TracePool.run``) does the fits in a helper process, so they never compete with the window for the interpreter lock; None fits in
    **this** thread (tests, the lab, a command line - never next to the GUI). Raises :class:`~..progress.Cancelled` if ``runner`` reports a cancel.

    A template-shift metric needs its reference cubes among the cubes of the matrix; where they are not, its traces are gaps."""
    if metric.uses_response:
        raise TuningError("ROI position tuning cannot use the response shape (it is learned from a whole group, not from one ROI): pick another fit method for tuning.")
    n_points, n_cubes, n_rois = matrix.mean.shape[:3]
    jobs = matrix.trace_inputs()
    out = np.full((n_points, n_rois, n_cubes), np.nan)
    if runner is not None:
        done, was_cancelled = runner(jobs, formula_key, metric, cancelled, progress)
        if was_cancelled:
            raise Cancelled()
        for key, trace in done.items():
            out[divmod(key, n_rois)] = trace
        return out
    fitted = traces_from_inputs([data for _, data in jobs], formula_key, metric)
    for (key, _), trace in zip(jobs, fitted, strict=True):
        out[divmod(key, n_rois)] = trace
    if progress is not None:
        progress(len(jobs), len(jobs))
    return out


def objectives_from_traces(
    matrix: TuningMatrix,
    traces: np.ndarray,
    regions: TuningRegions,
    first_unix_ms: Sequence[float] | np.ndarray,
    last_unix_ms: Sequence[float] | np.ndarray,
    statistics: StatisticsSettings,
    drift_anchors: AnchorCubes | None = None,
    x_is_time: bool = False,
) -> LatticeObjectives:
    """The statistical numbers of every (position, ROI) from the metric ``traces`` of ``matrix``: the Sensorgram's own post-processing (``statistics``), then the
    baseline and signal step statistics (``roi_tuning.lattice_objectives``). ``first_unix_ms`` / ``last_unix_ms``: acquisition span of each cube of the matrix
    (same order as ``matrix.cube_indices``). Cheap (no scan, no fit): the step that runs again when the user changes the fit, formula or smoothing.

    **The baseline.** Without ``drift_anchors`` the baseline switch of ``statistics`` is turned off: the Range method's mean is one number per ROI, and
    subtracting it changes neither the delta nor the noise. With them (2026-11-10: the Sensorgram subtracts a drift *curve*, ``baseline_drift.anchor_cubes_by_roi``)
    the curve is fitted to every shifted copy's trace and taken off first, because a curve does change the delta (by the drift between the two steps) and the
    scatter (by the drift inside a step). The matrix must then hold every anchor cube (``baseline_drift.cubes_needed``; the caller checks, a missing cube would
    give an anchor another level than the Sensorgram's). ``x_is_time``: the Sensorgram's x axis is time, so the curve is fitted against the cubes' start times
    as it is there (the result is the same for any zero and unit of time); else against the cube number."""
    return objectives_for_points(
        matrix.roi_ids, matrix.offsets, matrix.cube_indices, traces, regions, first_unix_ms, last_unix_ms, statistics, drift_anchors, x_is_time
    )


def objectives_for_points(
    roi_ids: Sequence[int],
    offsets: np.ndarray,
    cube_indices: Sequence[int],
    traces: np.ndarray,
    regions: TuningRegions,
    first_unix_ms: Sequence[float] | np.ndarray,
    last_unix_ms: Sequence[float] | np.ndarray,
    statistics: StatisticsSettings,
    drift_anchors: AnchorCubes | None = None,
    x_is_time: bool = False,
) -> LatticeObjectives:
    """:func:`objectives_from_traces` for any list of positions (``offsets`` ``[position, 2]``, ``traces`` ``[position, roi, cube]``): a search holds its visited positions
    this way, before it has a finished matrix. Each (position, ROI) is judged on its own trace, so a position nobody visited (all NaN) just has no value."""
    membership = region_membership(regions, cube_indices, first_unix_ms, last_unix_ms)
    cubes = np.asarray(cube_indices, dtype=np.int64)
    if drift_anchors is None:
        return lattice_objectives(roi_ids, offsets, traces, membership, cubes.astype(np.float64), replace(statistics, baseline_enabled=False))
    first = np.asarray(first_unix_ms, dtype=np.float64)
    x = (first - np.nanmin(first)) / 1000.0 if x_is_time and np.isfinite(first).any() else cubes.astype(np.float64)
    return lattice_objectives(
        roi_ids, offsets, traces, membership, x, statistics, regions_from_cubes(cubes, drift_anchors), _smoothing_pieces(membership, cubes)
    )


def _smoothing_pieces(membership: StepMembership, cubes: np.ndarray) -> np.ndarray:
    """The pieces "smooth inside the steps" works on when the matrix holds anchor cubes beside the two steps': each step is a piece (as without anchors),
    and the cubes outside both are cut wherever their numbers are not consecutive, so two anchors far apart in the experiment are never smoothed as one
    stretch. (The Sensorgram cuts at the plan's step boundaries; a run of consecutive anchor cubes that crosses one is the only difference.)"""
    labels = membership_segments(membership)
    outside = labels == -1
    run = np.concatenate(([0], np.cumsum(np.diff(cubes) != 1)))
    labels[outside] = len(membership.steps) + run[outside]
    return labels
