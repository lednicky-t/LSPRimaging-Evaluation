"""The scan of ROI position tuning in worker processes: every frame is read **once** and reduced at every lattice position (2026-11-30).

Why. ROI position tuning moves the selected ROIs over a lattice of centres (``roi_tuning.Lattice``). The first version made one ``CubeJob`` per (position, cube), so a
5x5 lattice read and decoded every frame 25 times, although a 1-2 px shift needs the same chunks of the plane (``docs/roi_position_tuning_performance_audit_2026-11-30.md``).
A :class:`LatticeJob` is the other way round: **one chromatic affine** (in practice one wavelength) x a run of frames. The worker builds the pixel layouts of all positions
for that affine once (layouts belong to an affine, so this is what keeps the layout cache small), then for each frame reads the pixels of the *union* of the layouts
once and reduces them 25 times, with the same ``reduce_frame`` the ordinary scan uses.

Same numbers as before, by construction: a pixel's value does not depend on which pixels are read with it (a chunk read is a gather of the chunk's values), and the
reduction gets, for each position, exactly the values at that position's ``layout.needed_flat``. ``tests/integration/test_lspri_roi_tuning_run.py`` pins the matrix to the
ordinary scan of the moved ROI table, cell for cell, at any worker count. Where a frame cannot be read as chunks (TIFF, rotation, background removal) the plane is
read once and each position is prepared as the ordinary scan does it (the background's ROI exclusion mask depends on the ROIs, so it cannot be shared).

No Qt, nothing from the application: worker processes import this file (see ``scan.py``).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import numpy as np

from .. import plane_reader
from ..image_tools.preprocess import apply_preprocessing_at
from .frame_reduce import RoiSet, reduce_frame

if TYPE_CHECKING:
    from .scan import FrameJob, _Worker

UNIT = "block of frames"
"""What ``scan_cubes`` calls one finished job in its progress text (an ordinary job is a cube)."""

PARTIAL_READ_MAX_SHARE = 1.0  # as in ``scan.py``: always read chunks when chunk reads apply (the union of the layouts' chunks is about those of one layout)
_MAX_PLAN_ENTRIES = 8


@dataclass(frozen=True)
class LatticeJob:
    """A run of frames that share one chromatic affine, and the ROI set of every lattice position.

    ``roi_sets``: the full ROI set at each position (``roi_tuning.shifted_roi_set``), ``roi_subset``: positions of the ROIs to compute (the tuned ones), as in ``CubeJob``.
    ``frames[i]`` is the frame of cube position ``cube_of[i]`` (a position in the plan's cubes) and wavelength column ``column_of[i]`` of that cube's row in the
    matrix. ``cube_pos`` is the job's own number (what ``scan_cubes`` reports back)."""

    cube_pos: int
    roi_sets: tuple[RoiSet, ...]
    roi_subset: tuple[int, ...]
    frames: tuple[FrameJob, ...]
    cube_of: tuple[int, ...]
    column_of: tuple[int, ...]

    UNIT = UNIT


@dataclass
class LatticeResult:
    """Arrays are ``(n_positions, n_rois, n_frames, 2)``, last axis [sample, reference]; ``n_frames`` and the order are those of ``LatticeJob.frames``."""

    cube_pos: int
    values: dict[str, np.ndarray]
    std: np.ndarray
    n_valid: np.ndarray
    n_nominal: np.ndarray
    n_masked: np.ndarray
    cube_of: tuple[int, ...]
    column_of: tuple[int, ...]
    seconds: dict[str, float] = field(default_factory=dict)  # busy time per stage: layout / read / prepare / reduce, as in ``CubeResult``
    partial_frames: int = 0  # frames read as chunks
    index_seconds: float = 0.0
    crc_seconds: float = 0.0
    roi_subset: tuple[int, ...] | None = None


@dataclass(frozen=True)
class _UnionPlan:
    """What is the same for every frame of a job: the pixels of all positions together, how to read them, and where each position's pixels sit among them."""

    layouts: tuple  # kept so that the ids in the cache key stay valid
    union_flat: np.ndarray
    plan: plane_reader.PartialReadPlan | None
    where: tuple[np.ndarray, ...]  # per position: index of its ``needed_flat`` pixels in ``union_flat``


def _union_plan(worker: _Worker, layouts: tuple, grid: plane_reader.ZarrPlaneGrid) -> _UnionPlan:
    key = (tuple(id(layout) for layout in layouts), grid)
    cache = worker._lattice_plans
    cached = cache.get(key)
    if cached is None:
        union_flat = np.unique(np.concatenate([layout.needed_flat for layout in layouts]))
        where = tuple(np.searchsorted(union_flat, layout.needed_flat) for layout in layouts)
        if len(cache) >= _MAX_PLAN_ENTRIES:
            cache.pop(next(iter(cache)))
        cached = cache[key] = _UnionPlan(
            layouts, union_flat, plane_reader.partial_read_plan(grid, union_flat, PARTIAL_READ_MAX_SHARE), where
        )
    return cached


def run_lattice_job(worker: _Worker, job: LatticeJob) -> LatticeResult:
    """Run one :class:`LatticeJob` on ``worker`` (its settings and caches)."""
    s = worker.settings
    subset = tuple(int(i) for i in job.roi_subset)
    run_sets = [worker.subset_rois(rs, subset) for rs in job.roi_sets]
    n_points, n_frames, n_rois = len(run_sets), len(job.frames), len(subset)
    shape4 = (n_points, n_rois, n_frames, 2)
    values = {m: np.full(shape4, np.nan) for m in s.methods}
    std = np.full(shape4, np.nan)
    n_valid = np.zeros(shape4, dtype=np.int32)
    n_nominal = np.zeros(shape4, dtype=np.int32)
    n_masked = np.zeros(shape4, dtype=np.int32)
    seconds = {"layout": 0.0, "read": 0.0, "prepare": 0.0, "reduce": 0.0}
    clock = time.perf_counter
    partial_frames = 0
    index_before = plane_reader.shard_index_seconds()
    held: dict[str, object] = {}  # the layouts of the affine and plane shape being worked on (see ``layouts_of``)

    def layouts_of(affine: np.ndarray, shape: tuple[int, int]) -> tuple:
        """The layout of every position for this affine and shape, built once and **kept for the job**, not asked of ``worker.layouts`` for every frame: that cache holds
        64 subset layouts, a 9 x 9 lattice needs 81, and asking in the same order every frame evicts the layout needed next each time, so every frame rebuilt all of
        them (2026-11-30: 88 % of a 17 min run). The frames of a job share one affine, so this builds the set once; memory is the same set as before."""
        key = (np.ascontiguousarray(affine, dtype=np.float64).tobytes(), (int(shape[0]), int(shape[1])))
        if held.get("key") != key:
            held.pop("layouts", None)  # free the previous set first
            held["layouts"] = tuple(worker.layouts.get(rs, affine, shape, s.exclusion_mode, subset=subset) for rs in job.roi_sets)
            held["key"] = key
        return held["layouts"]  # type: ignore[return-value]

    for k, frame in enumerate(job.frames):
        mark = clock()
        layouts: tuple | None = None
        at_rois: list[np.ndarray] | None = None
        grid = plane_reader.ome_zarr_plane_grid(frame.path) if worker._chunk_reads else None
        if grid is not None:
            # The processed frame is the stored plane: its shape is the grid's, the layouts need no pixels (as in ``_Worker.run_cube``).
            layouts = layouts_of(frame.affine, (grid.height, grid.width))
            union = _union_plan(worker, layouts, grid)
            now = clock()
            seconds["layout"] += now - mark
            mark = now
            if union.plan is not None:
                pixels = plane_reader.read_plane_pixels(frame.path, union.plan)  # float32 at ``union.union_flat``, NaN where the export has no pixel
                if pixels is not None:
                    at_rois = [pixels[where] for where in union.where]
                    partial_frames += 1
                now = clock()
                seconds["read"] += now - mark
                mark = now
        if at_rois is None:
            raw = plane_reader.load_image_array_uncached(frame.path)  # once for all positions
            now = clock()
            seconds["read"] += now - mark
            mark = now
            shape = worker.processed_shape(raw)
            layouts = layouts_of(frame.affine, shape)
            now = clock()
            seconds["layout"] += now - mark
            mark = now
            at_rois = [
                apply_preprocessing_at(
                    raw, layout.needed_flat, s.geometry, s.background, mask_settings=s.detection, external_mask=frame.ignore,
                    roi_exclusion=worker.exclusion(rs, shape), weights_cache=worker.weights,
                )
                for rs, layout in zip(job.roi_sets, layouts, strict=True)
            ]
            now = clock()
            seconds["prepare"] += now - mark
            mark = now
        assert layouts is not None
        for p in range(n_points):
            result = reduce_frame(
                run_sets[p], None, frame.ignore, frame.affine, s.methods, trimmed_fraction=s.trimmed_fraction,
                exclusion_mode=s.exclusion_mode, layout=layouts[p], layout_values=at_rois[p],
            )
            for m in s.methods:
                values[m][p, :, k, :] = result.values[m]
            std[p, :, k, :] = result.std
            n_valid[p, :, k, :] = result.n_valid
            n_nominal[p, :, k, :] = result.n_nominal
            n_masked[p, :, k, :] = result.n_masked
        seconds["reduce"] += clock() - mark
    index_after = plane_reader.shard_index_seconds()
    return LatticeResult(
        job.cube_pos, values, std, n_valid, n_nominal, n_masked, job.cube_of, job.column_of, seconds, partial_frames,
        index_after[0] - index_before[0], index_after[1] - index_before[1], subset,
    )
