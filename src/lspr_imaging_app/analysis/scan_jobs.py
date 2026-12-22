"""Analysis step 1, first half: turn the app's current state into the plain data a scan needs (:class:`ScanPlan`).

Design record: ``docs/analysis_redesign_plan_2026-10-19.md`` (sections 11-15). The scan itself is ``scan.py``; this file only
*resolves inputs*. It is the one place where "which ROI layout, which chromatic affine and which ignore mask belong to frame
(cube, wavelength)" is decided, so a wrong answer here would put a wrong number into every stored cell. The same decisions are
made by ``tools/reference_inputs.py`` (the input gathering of the former ``AnalysisEngine``) and ``tasks.compute_cell`` (the golden
reference); ``tools/scan_golden_check.py`` compares the two on real data.

This takes **callables, not module references**, so the full list of what a scan reads from the app is
visible in :class:`ScanSource`, and the builder is testable with plain fakes. No Qt import (workers and the shell use it).

Call it on the thread that owns the modules (the GUI thread): several module queries hand out live objects. The result is plain
data, safe to give to any thread or process, and a later edit in the app cannot change a running scan (the engine's problem P2).

What is deliberately handled here, not in the scan:

* the dark frame and other non-spectral frames are left out (``is_spectral``), as in the former ``AnalysisEngine._gather_wavelength_inputs`` (now ``tools/reference_inputs.py``);
* the wavelength axis is the **union** over cubes (compared after rounding to 0.01 nm). Cubes with different wavelength sets are not
  expected; if it happens a missing frame stays empty in the result and a warning says how many cubes differ. Two frames of one cube
  that fall on the same rounded wavelength are an error, never silently merged;
* every cube must have the same ROI ids in the same order (the stored result has one ROI axis); otherwise ``ValueError``;
* ignore masks are resolved to processed space here (they need the module's mask and chromatic state) and **shared** between frames
  that use the same authored mask and the same warp, so one persistent mask costs one array per wavelength, not one per frame.
"""

from __future__ import annotations

import copy
import hashlib
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

import numpy as np

from ..image_tools.background.model import BackgroundSettings
from ..image_tools.geometry.model import GeometrySettings
from ..image_tools.preprocess import resolve_external_mask
from ..domain.roi_model import AreaRoi, AreaRoiDetectionSettings
from ..domain.roi_shapes import Border
from .frame_reduce import RoiSet, build_roi_set
from .gil_yield import let_gui_run
from .provenance import DEFAULT_REFERENCE_EXCLUSION_MODE
from .reduction import DEFAULT_TRIMMED_MEAN_FRACTION
from .scan import CubeJob, FrameJob, ScanSettings

logger = logging.getLogger(__name__)

WAVELENGTH_KEY_DECIMALS = 2  # two wavelengths closer than 0.01 nm are the same column of the result
IGNORE_MASK_WARN_BYTES = 2 * 1024**3  # a plan holding more ignore-mask arrays than this logs a warning (it still runs)

Frame = tuple[int, float]


@dataclass
class _FrameDetail:
    """What a snapshot reads for the **spectral frames of one cube**: record paths, chromatic affines (read-only), ignore-mask lookups, mask warps."""

    paths: dict[Frame, str] = field(default_factory=dict)
    affines: dict[Frame, np.ndarray] = field(default_factory=dict)
    masks: dict[Frame, MaskRef | None] = field(default_factory=dict)
    warps: dict[tuple[Frame, Frame], np.ndarray] = field(default_factory=dict)


@dataclass
class _CubeTable:
    """What a snapshot reads for one cube: its wavelengths and which frames are spectral, and (once the cube has been chosen) the :class:`_FrameDetail`."""

    wavelengths: tuple[float, ...]
    spectral: dict[Frame, bool]
    detail: _FrameDetail | None = None


class FrameTableCache:
    """The per-frame tables of :func:`snapshot_source`, kept from one snapshot to the next (2026-11-28).

    **Why.** The snapshot reads five things for each of 71,685 frames on the GUI thread (record path, spectral or not, chromatic affine, ignore mask,
    mask warp): 1.7-2 s on a quiet machine, 3-8 s while the app starts up (log of 2026-11-27; `docs/startup_and_close_2026-11-28.md`), and it runs at
    every launch and after every edit that can change a stored number. Most edits change none of these tables (a ROI moved, the background changed),
    so they are kept and only read again after a change that can alter them.

    **What may change them, and so must call :meth:`invalidate`** (all wired in ``app_rewrite._build_modules``, the same signals that start the
    staleness check, plus the ones that replace the dataset or the session): a dataset loaded or cleared (paths, wavelengths), a change of the frame
    roles or the reference frame (spectral or not), of the chromatic models or the Apply-correction switch (affines, warps), of the masks (mask lookups,
    warps). A new input of the tables needs its signal added there; ``tests/unit/test_lspri_scan_jobs_frame_cache.py`` pins the wiring.

    GUI thread only (like the snapshot itself). Everything inside is plain data; the arrays are read-only, so a consumer cannot change what the next
    snapshot hands out."""

    def __init__(self) -> None:
        self._cubes: dict[int, _CubeTable] = {}
        self.hits = 0  # cubes whose tables were reused / read again, since the last invalidate (diagnostics and tests)
        self.misses = 0
        self.generation = 0  # counts the invalidations: whoever fills the cache in several steps (`warm_frame_tables`) starts over when it changes

    def invalidate(self, *_args: object) -> None:
        """Forget everything (slot-friendly: takes and ignores a signal's arguments)."""
        self._cubes = {}
        self.hits = self.misses = 0
        self.generation += 1

    def invalidate_on(self, *signals) -> None:
        """Forget everything whenever one of these Qt signals is emitted (any arguments)."""
        for signal in signals:
            signal.connect(self.invalidate)

    def table(self, cube: int) -> _CubeTable | None:
        found = self._cubes.get(cube)
        if found is None:
            self.misses += 1
        else:
            self.hits += 1
        return found

    def peek(self, cube: int) -> _CubeTable | None:
        """The tables of ``cube`` if they are here (does not count a hit or a miss)."""
        return self._cubes.get(cube)

    def keep(self, cube: int, table: _CubeTable) -> None:
        self._cubes[cube] = table

    def is_filled_for(self, source: ScanSource) -> bool:
        """Every cube of the dataset has its tables here, and every cube ``source`` would scan has its frame details too: a snapshot of ``source`` would
        read nothing from the app's modules. O(cubes), no module read beyond the two cube lists."""
        chosen = set(source.cube_indices())
        for cube in _dataset_cubes(source):
            table = self._cubes.get(cube)
            if table is None or (cube in chosen and table.detail is None):
                return False
        return True

    def __len__(self) -> int:
        return len(self._cubes)


@dataclass(frozen=True)
class MaskRef:
    """The ignore mask that applies at a frame, **not yet decoded**: masks are stored compressed (a few KB) and a full-frame array is
    1.2 MB, so the lookup is cheap (GUI thread) and ``load()`` (decode) is called later, on the thread that builds the plan."""

    authored_frame: Frame  # the frame the mask was drawn at
    scope: str  # "individual" | "persistent"
    load: Callable[[], np.ndarray]  # the mask as authored (raw image space), read-only
    digest: Callable[[], bytes] | None = None
    """Digest of the authored pixels, made without decoding them (`MaskChange.content_digest`). None = hash what ``load()`` returns."""


@dataclass(frozen=True)
class ScanSource:
    """Everything a scan reads from the app. Each field is one narrow read (plain callables, never module references)."""

    cube_indices: Callable[[], Sequence[int]]  # spectral cubes, in dataset order
    wavelengths_for_cube: Callable[[int], Sequence[float]]  # per cube, never the union (a cube may be short one wavelength)
    is_spectral: Callable[[int, float], bool]  # False for the dark frame and frames the user set aside
    record_path: Callable[[int, float], str]  # the plane's record path, as ``plane_reader.load_image_array_uncached`` takes it
    rois: Callable[[], Sequence[AreaRoi]]
    rois_at: Callable[[int], Sequence[AreaRoi]]  # ROIs as they are on that cube (differs by cube only with a geometry timeline)
    has_timeline: Callable[[], bool]
    chromatic_affine: Callable[[int, float], np.ndarray]  # 2x3, identity when there is no correction
    chromatic_affine_between: Callable[[Frame, Frame], np.ndarray]
    resolve_mask: Callable[[int, float], MaskRef | None]
    geometry: Callable[[], GeometrySettings]
    background: Callable[[], BackgroundSettings]
    detection: Callable[[], AreaRoiDetectionSettings]
    default_border: Callable[[], Border]  # the border (gap, thickness) of a ROI without its own
    # Optional. ``cube_indices`` is what a scan covers by default; a snapshot of a cube subset sets this to every spectral cube of the dataset,
    # so the result file's cube and wavelength axes are the whole dataset's and a partial run fits the same file as a full one.
    all_cube_indices: Callable[[], Sequence[int]] | None = None
    frame_times_ms: Callable[[], Mapping[Frame, int]] | None = None  # (cube, wavelength) -> acquisition time, unix ms; missing = unknown
    # Optional. The app's :class:`FrameTableCache`: ``snapshot_source`` reuses the per-frame tables it holds. None = read everything (tests, tools).
    frame_cache: FrameTableCache | None = None
    # Optional. ``rois_at`` for many cubes at once, same values, cubes with equal ROIs sharing one tuple (`RoiToolbox.rois_for_cubes`). None = ask ``rois_at`` per cube.
    rois_for_cubes: Callable[[Sequence[int]], Mapping[int, Sequence[AreaRoi]]] | None = None


@dataclass(frozen=True)
class ScanPlan:
    """A whole scan as plain data. ``jobs[p]`` is cube ``cube_indices[p]``; its frames are placed on the result's wavelength axis by
    ``axis_positions[p]`` (frame ``k`` of the job -> column ``axis_positions[p][k]``). ``dataset_cubes`` is every spectral cube of the dataset
    (the result file's cube axis; ``cube_indices`` may be a subset of it) and ``acquired_at_unix_ms[p, column]`` the time of each frame (0 = unknown)."""

    settings: ScanSettings
    jobs: tuple[CubeJob, ...]
    cube_indices: tuple[int, ...]
    wavelength_axis_nm: tuple[float, ...]
    axis_positions: tuple[tuple[int, ...], ...]
    roi_ids: tuple[int, ...]
    warnings: tuple[str, ...] = field(default=())
    ignore_mask_bytes: int = 0  # memory held by the distinct ignore-mask arrays of this plan
    masks_resolved: bool = True  # False: made by ``build_scan_plan(resolve_masks=False)``: frames carry ``ignore_key`` but no mask array
    dataset_cubes: tuple[int, ...] = ()
    acquired_at_unix_ms: np.ndarray | None = None
    mask_resolver: Callable[[bytes], np.ndarray] | None = field(default=None, compare=False, repr=False)
    """``ignore_key`` of a frame -> its ignore mask in processed space (decoded, rotated and warped on demand, read-only). Lets the cell hash look at
    the part of a mask a ROI can see (`scan_fingerprint`) without the plan holding 400 MB of masks; None for a plan made without masks to resolve.
    Not sent to workers (only the jobs are) and not part of a plan's identity."""

    @property
    def n_frames(self) -> int:
        return sum(len(job.frames) for job in self.jobs)


def authored_mask_digest(mask: np.ndarray) -> bytes:
    """16-byte digest of a mask's pixels and shape; `MaskChange.content_digest` returns the same value for the same pixels without decoding them."""
    return hashlib.blake2b(np.packbits(np.ascontiguousarray(mask, dtype=bool)).tobytes() + str(tuple(mask.shape)).encode(), digest_size=16).digest()


def ignore_key_of(authored_digest: bytes, warp: np.ndarray | None) -> bytes:
    """What the processed-space ignore mask at a frame is made from: the authored pixels and the chromatic warp that carries them to the frame
    (the geometry that rotates and crops them is in the scan recipe). `scan_fingerprint.cell_hashes` hashes this, so the mask need not be built."""
    return hashlib.blake2b(authored_digest + (b"-" if warp is None else np.ascontiguousarray(warp, dtype=np.float64).tobytes()), digest_size=16).digest()


def _wl_key(wavelength_nm: float) -> float:
    return round(float(wavelength_nm), WAVELENGTH_KEY_DECIMALS)


def _dataset_cubes(source: ScanSource) -> tuple[int, ...]:
    return tuple(int(c) for c in (source.all_cube_indices if source.all_cube_indices is not None else source.cube_indices)())


def _choose_cubes(source: ScanSource, cubes: Sequence[int] | None) -> tuple[int, ...]:
    chosen = tuple(int(c) for c in source.cube_indices()) if cubes is None else tuple(int(c) for c in cubes)
    known = set(_dataset_cubes(source))
    unknown = [c for c in chosen if c not in known]
    if unknown:
        raise ValueError(f"cubes {unknown[:5]} are not spectral cubes of this dataset")
    return chosen


def build_scan_plan(
    source: ScanSource,
    *,
    cubes: Sequence[int] | None = None,
    methods: tuple[str, ...] = ("mean",),
    exclusion_mode: str = DEFAULT_REFERENCE_EXCLUSION_MODE,
    trimmed_fraction: float = DEFAULT_TRIMMED_MEAN_FRACTION,
    fast_tiff_decoder: bool = True,
    resolve_masks: bool = True,
) -> ScanPlan:
    """Resolve the inputs of a scan of ``cubes`` (default: every spectral cube).

    ``resolve_masks=False`` (the staleness check): the ignore masks are not decoded, rotated and warped (that was 3 s of the 3.9 s check on the
    real dataset, 411 masks, 400 MB); every frame gets its ``ignore_key`` instead, which is all the fingerprint reads. Such a plan can be
    hashed but not scanned (``scan_cubes`` refuses it).

    Always every ROI: the reference-ring exclusion uses **all** ROIs of a cube (a stored value must not depend on what else was
    selected), and the frame stage dominates the cost, so a caller who wants some ROIs keeps those rows of the result.

    Stages: `_wavelength_axis` -> `_roi_sets` -> `_frame_jobs` -> `_acquired_times`."""
    chosen = _choose_cubes(source, cubes)
    if not chosen:
        raise ValueError("nothing to scan: no cubes")

    geometry = source.geometry()
    background = source.background()
    detection = source.detection()
    dataset_cubes = _dataset_cubes(source)
    axis = _wavelength_axis(source, dataset_cubes)
    warnings = list(axis.warnings)
    roi_sets, roi_ids = _roi_sets(source, chosen)
    frames = _frame_jobs(source, chosen, axis, roi_sets, geometry, resolve_masks)

    distinct = {id(a): a for a in frames.ignore_cache.values() if a is not None}  # the resolver may already share arrays by content
    ignore_bytes = sum(int(a.nbytes) for a in distinct.values())
    if ignore_bytes > IGNORE_MASK_WARN_BYTES:
        message = f"the scan holds {len(distinct)} distinct ignore masks, {ignore_bytes / 1024**3:.1f} GB"
        warnings.append(message)
        logger.warning(message)

    settings = ScanSettings(geometry, background, detection, methods, exclusion_mode, trimmed_fraction, fast_tiff_decoder)
    return ScanPlan(
        settings, frames.jobs, chosen, axis.wavelengths_nm, frames.positions, roi_ids, tuple(warnings), ignore_bytes,
        dataset_cubes=dataset_cubes, acquired_at_unix_ms=_acquired_times(source, chosen, axis, frames.positions), masks_resolved=resolve_masks,
        mask_resolver=_mask_resolver(frames.mask_table, geometry) if frames.mask_table else None,
    )


@dataclass(frozen=True)
class _WavelengthAxis:
    """The result file's wavelength axis and which of its columns each cube's spectral frames go to."""

    wavelengths_nm: tuple[float, ...]  # the axis, sorted by key
    column_of_key: dict[float, int]  # `_wl_key(wl)` -> column
    frames_of: dict[int, list[float]]  # cube -> its spectral wavelengths, in the order the source lists them
    warnings: tuple[str, ...]


def _wavelength_axis(source: ScanSource, dataset_cubes: tuple[int, ...]) -> _WavelengthAxis:
    """Union of the spectral wavelengths over EVERY cube of the dataset, so a partial scan fits the same result file as a full one."""
    frames_of: dict[int, list[float]] = {}
    axis_by_key: dict[float, float] = {}
    for cube in dataset_cubes:
        seen: dict[float, float] = {}
        for wl in source.wavelengths_for_cube(cube):
            if not source.is_spectral(cube, wl):
                continue
            key = _wl_key(wl)
            if key in seen:
                raise ValueError(
                    f"cube {cube} has two spectral frames at {key} nm ({seen[key]} and {float(wl)}): they would share one result column"
                )
            seen[key] = float(wl)
            axis_by_key.setdefault(key, float(wl))
        frames_of[cube] = list(seen.values())
    if not axis_by_key:
        raise ValueError("no spectral frames in the cubes to scan")
    axis_keys = sorted(axis_by_key)
    axis = tuple(axis_by_key[key] for key in axis_keys)

    warnings: list[str] = []
    differing = [c for c in dataset_cubes if tuple(_wl_key(w) for w in frames_of[c]) != tuple(axis_keys)]
    if differing:
        message = (
            f"{len(differing)} of {len(dataset_cubes)} cubes do not have the same spectral wavelengths as the result axis ({len(axis)} columns); "
            f"their missing frames stay empty (first such cube: {differing[0]})"
        )
        warnings.append(message)
        logger.warning(message)
    return _WavelengthAxis(axis, {key: i for i, key in enumerate(axis_keys)}, frames_of, tuple(warnings))


def _roi_sets(source: ScanSource, chosen: tuple[int, ...]) -> tuple[dict[int, RoiSet], tuple[int, ...]]:
    """One `RoiSet` per distinct ROI layout, and the ROI ids (the result file's ROI axis: the same list in every cube, or ValueError)."""
    default_border = source.default_border()
    timeline = bool(source.has_timeline())
    roi_sets: dict[int, RoiSet] = {}
    shared: RoiSet | None = None
    reference_ids: tuple[int, ...] | None = None
    # With a timeline: one RoiSet per distinct ROI tuple. A snapshot hands the same tuple to every cube whose ROIs are the same
    # (`RoiToolbox.rois_for_cubes`), so 2,655 cubes with 4 timeline ROIs build a handful of sets, not 2,655 (3.8 s of the scan check's
    # plan, 2026-12-01). `build_roi_set` depends only on the ROIs and the default border, so a shared set is the set each cube would get.
    by_tuple: dict[int, tuple[Sequence[AreaRoi], RoiSet]] = {}  # id(tuple) -> (tuple kept alive, its set)
    for cube in chosen:
        let_gui_run()
        if timeline:
            rois = source.rois_at(cube)
            kept = by_tuple.get(id(rois))
            if kept is None:
                kept = by_tuple[id(rois)] = (rois, build_roi_set(list(rois), default_border))
            current = kept[1]
        elif shared is None:
            current = shared = build_roi_set(list(source.rois()), default_border)
        else:
            current = shared
        ids = tuple(int(r.area_roi_id) for r in current.rois)
        if reference_ids is None:
            reference_ids = ids
        elif ids != reference_ids:
            raise ValueError(f"cube {cube} has ROI ids {ids[:6]}... but the first cube has {reference_ids[:6]}...: the ROI axis must be one list")
        roi_sets[cube] = current
    if not reference_ids:
        raise ValueError("nothing to scan: no ROIs")
    return roi_sets, reference_ids


@dataclass(frozen=True)
class _FrameJobs:
    jobs: tuple[CubeJob, ...]
    positions: tuple[tuple[int, ...], ...]  # per chosen cube: the axis column of each of its frames
    ignore_cache: dict[tuple, np.ndarray]  # (authored frame, scope, warp bytes) -> processed-space ignore mask (empty without resolve_masks)
    mask_table: dict[bytes, tuple]  # ignore_key -> (MaskRef, chromatic warp, digest of the authored pixels): what `mask_resolver` needs


def _frame_jobs(
    source: ScanSource,
    chosen: tuple[int, ...],
    axis: _WavelengthAxis,
    roi_sets: dict[int, RoiSet],
    geometry: GeometrySettings,
    resolve_masks: bool,
) -> _FrameJobs:
    """Per frame: its path, chromatic affine and ignore mask in processed space (or only the mask's ``ignore_key``)."""
    ignore_cache: dict[tuple, np.ndarray] = {}
    authored_digests: dict[tuple, bytes] = {}  # (authored frame, scope) -> digest of the authored pixels
    decoded: dict[tuple, np.ndarray] = {}  # (authored frame, scope) -> pixels, for a MaskRef that cannot make its digest without decoding
    mask_table: dict[bytes, tuple] = {}
    jobs: list[CubeJob] = []
    positions: list[tuple[int, ...]] = []
    for cube_pos, cube in enumerate(chosen):
        let_gui_run()  # (a background thread hands the interpreter lock to a waiting GUI thread now and then: gil_yield.py)
        frames: list[FrameJob] = []
        columns: list[int] = []
        for wl in axis.frames_of[cube]:
            frame: Frame = (cube, wl)
            affine = np.array(source.chromatic_affine(cube, wl), dtype=np.float64, copy=True)
            ignore = None
            ignore_key = None
            ref = source.resolve_mask(cube, wl)
            if ref is not None:
                authored_frame = (int(ref.authored_frame[0]), float(ref.authored_frame[1]))
                warp = None
                if authored_frame != frame:
                    # Only when the mask was authored at another frame; same rule as tools/reference_inputs.py.
                    warp = np.asarray(source.chromatic_affine_between(authored_frame, frame), dtype=np.float64)
                key = (authored_frame, ref.scope, None if warp is None else warp.tobytes())
                digest_key = (authored_frame, ref.scope)
                if digest_key not in authored_digests:
                    if ref.digest is not None:
                        authored_digests[digest_key] = ref.digest()
                    else:
                        decoded[digest_key] = ref.load()
                        authored_digests[digest_key] = authored_mask_digest(decoded[digest_key])
                ignore_key = ignore_key_of(authored_digests[digest_key], warp)
                if ignore_key not in mask_table:
                    mask_table[ignore_key] = (ref, warp, authored_digests[digest_key])
                if resolve_masks:
                    if key not in ignore_cache:
                        pixels = decoded.get(digest_key)
                        ignore_cache[key] = resolve_external_mask(
                            ref.load() if pixels is None else pixels, geometry, warp, content_key=authored_digests[digest_key]
                        )
                    ignore = ignore_cache[key]
            frames.append(FrameJob(str(source.record_path(cube, wl)), affine, ignore, ignore_key))
            columns.append(axis.column_of_key[_wl_key(wl)])
        jobs.append(CubeJob(cube_pos, roi_sets[cube], tuple(frames)))
        positions.append(tuple(columns))
    return _FrameJobs(tuple(jobs), tuple(positions), ignore_cache, mask_table)


def _acquired_times(
    source: ScanSource, chosen: tuple[int, ...], axis: _WavelengthAxis, positions: tuple[tuple[int, ...], ...]
) -> np.ndarray:
    """``[cube position, column]`` -> acquisition time of the frame in Unix ms (0 = unknown)."""
    times = source.frame_times_ms() if source.frame_times_ms is not None else {}
    acquired = np.zeros((len(chosen), len(axis.wavelengths_nm)), dtype=np.int64)
    for p, cube in enumerate(chosen):
        for wl, column in zip(axis.frames_of[cube], positions[p]):
            acquired[p, column] = int(times.get((cube, float(wl)), 0))
    return acquired


def _mask_resolver(table: dict[bytes, tuple], geometry: GeometrySettings) -> Callable[[bytes], np.ndarray]:
    """The plan's ``mask_resolver``: the processed-space ignore mask of a frame, made from its ``ignore_key`` (authored pixels, chromatic warp and
    the plan's geometry), the same way ``build_scan_plan`` makes the masks of a plan that resolves them."""

    def resolve(key: bytes) -> np.ndarray:
        ref, warp, digest = table[key]
        return resolve_external_mask(ref.load(), geometry, warp, content_key=digest)

    return resolve


def subset_plan(plan: ScanPlan, cube_indices: Sequence[int]) -> ScanPlan:
    """The same plan restricted to some of its cubes, in the order given (positions renumbered from 0; everything else unchanged)."""
    where = {cube: p for p, cube in enumerate(plan.cube_indices)}
    picked = [where[int(c)] for c in cube_indices]
    return replace(
        plan,
        jobs=tuple(replace(plan.jobs[p], cube_pos=i) for i, p in enumerate(picked)),
        cube_indices=tuple(plan.cube_indices[p] for p in picked),
        axis_positions=tuple(plan.axis_positions[p] for p in picked),
        acquired_at_unix_ms=None if plan.acquired_at_unix_ms is None else plan.acquired_at_unix_ms[picked],
    )


def source_from_modules(
    *,
    dataset,
    frame_roles,
    roi_toolbox,
    geometry,
    background,
    chromatic,
    mask,
    records: dict,
    frame_cache: FrameTableCache | None = None,
) -> ScanSource:
    """The :class:`ScanSource` of the live app modules (the same reads ``tools/reference_inputs.py`` makes for the golden reference).

    ``records`` is ``dataset.io.dataset_record_map(image_dataset)``: (cube, wavelength) -> record with a ``path``. Takes the modules by
    keyword so the call site names what it passes; nothing here keeps a module beyond the lifetime of the returned callables."""
    # One MaskRef per mask change, not per frame (2026-12-01): a mask applies to thousands of frames (69,030 frames, a handful of changes on the
    # LbL session); equal refs make the snapshot small to send to the check's process (`scan_check_process.PackedSnapshot`). Same values.
    refs: dict[int, tuple[object, MaskRef]] = {}  # id(change) -> (the change, kept alive, its ref)

    def resolve_mask(cube: int, wl: float) -> MaskRef | None:
        change = mask.resolve_mask_change((cube, wl))
        if change is None:
            return None
        kept = refs.get(id(change))
        if kept is None:
            kept = refs[id(change)] = (change, _mask_ref(change))
        return kept[1]

    return ScanSource(
        cube_indices=dataset.spectral_cubes,
        wavelengths_for_cube=dataset.wavelengths_for_cube,
        is_spectral=frame_roles.is_spectral,
        record_path=lambda cube, wl: str(records[(cube, wl)].path),
        rois=roi_toolbox.rois,
        rois_at=roi_toolbox.rois_at,
        has_timeline=roi_toolbox.has_timeline,
        chromatic_affine=lambda cube, wl: chromatic.affine_for((cube, wl)),
        # Made fresh with every source, and every consumer snapshots the source at once on the GUI thread, so the memo never outlives an edit
        # of the chromatic models (`affine_between_memo`: same numbers as `affine_between`, 69,029 calls cost 4 s without it).
        chromatic_affine_between=chromatic.affine_between_memo(),
        resolve_mask=resolve_mask,
        geometry=geometry.settings,
        background=background.settings,
        detection=roi_toolbox.detection_settings,
        default_border=lambda: roi_toolbox.detection_settings().default_border(),
        frame_times_ms=dataset.frame_times_unix_ms,
        frame_cache=frame_cache,
        rois_for_cubes=roi_toolbox.rois_for_cubes,
    )


def _mask_ref(change) -> MaskRef | None:
    """A ``MaskModule`` change (immutable, pixels compressed) as a :class:`MaskRef`; decoding waits for ``load()``."""
    if change is None:
        return None
    return MaskRef((int(change.frame[0]), float(change.frame[1])), str(change.scope), _ChangePixels(change), _ChangeDigest(change))


@dataclass(frozen=True)
class _ChangePixels:
    """``MaskRef.load`` of a mask change: the decoded mask. An object, not a lambda, so a snapshot can be pickled (the scan check's process)."""

    change: object

    def __call__(self) -> np.ndarray:
        return self.change.mask


@dataclass(frozen=True)
class _ChangeDigest:
    """``MaskRef.digest`` of a mask change (picklable, as :class:`_ChangePixels`)."""

    change: object

    def __call__(self) -> bytes:
        return self.change.content_digest()


def _read_cube_table(source: ScanSource, cube: int) -> _CubeTable:
    """The wavelengths of ``cube`` and whether each frame is spectral, read from the live modules."""
    wavelengths = tuple(float(w) for w in source.wavelengths_for_cube(cube))
    return _CubeTable(wavelengths, {(cube, wl): bool(source.is_spectral(cube, wl)) for wl in wavelengths})


def _read_frame_detail(source: ScanSource, cube: int, table: _CubeTable) -> _FrameDetail:
    """Path, chromatic affine, ignore-mask lookup and mask warp of every spectral frame of ``cube``, read from the live modules. The affines and
    warps are copies that are made read-only: they may be kept (:class:`FrameTableCache`) and shared between snapshots."""
    detail = _FrameDetail()
    for wl in table.wavelengths:
        if not table.spectral[(cube, wl)]:
            continue
        detail.paths[(cube, wl)] = str(source.record_path(cube, wl))
        matrix = np.array(source.chromatic_affine(cube, wl), dtype=np.float64, copy=True)
        matrix.flags.writeable = False
        detail.affines[(cube, wl)] = matrix
        ref = source.resolve_mask(cube, wl)
        detail.masks[(cube, wl)] = ref
        if ref is not None:
            authored = (int(ref.authored_frame[0]), float(ref.authored_frame[1]))
            if authored != (cube, wl):
                warp = np.array(source.chromatic_affine_between(authored, (cube, wl)), dtype=np.float64, copy=True)
                warp.flags.writeable = False
                detail.warps[(authored, (cube, wl))] = warp
    return detail


def warm_frame_tables(source: ScanSource, budget_s: float) -> bool:
    """Read the per-frame tables of ``source`` into its :class:`FrameTableCache` for about ``budget_s`` seconds and say whether they are all there now.

    The same reads as :func:`snapshot_source` makes, cube by cube, so that the one thing that must happen on the GUI thread can be spread over many short
    steps (``frame_cache_warmer.py``) instead of freezing the window for 1.2-3.3 s; the snapshot that follows then reads nothing from the modules. Call on
    the GUI thread, with a source made after the cache's latest invalidation (``cache.generation`` unchanged since)."""
    cache = source.frame_cache
    if cache is None:
        return True
    started = time.perf_counter()
    chosen = set(source.cube_indices())
    for cube in _dataset_cubes(source):
        table = cache.peek(cube)
        read_something = table is None or (cube in chosen and table.detail is None)
        if table is None:
            table = _read_cube_table(source, cube)
            cache.keep(cube, table)
        if cube in chosen and table.detail is None:
            table.detail = _read_frame_detail(source, cube, table)
        if read_something and time.perf_counter() - started >= budget_s:  # (a cube that was already there costs nothing: no reason to stop at it)
            return cache.is_filled_for(source)
    return True


@dataclass(frozen=True)
class ScanSnapshot:
    """What :func:`take_snapshot` read, as plain data: picklable, so the scan check can send it to its worker process (2026-12-01,
    `scan_check_process.py`). Nothing here is a live module or a live ROI (the ROIs are copies), and the masks are `MaskRef` s over
    immutable ``MaskChange`` s. :meth:`source` gives the :class:`ScanSource` over these tables (what ``snapshot_source`` returns)."""

    chosen: tuple[int, ...]
    dataset_cubes: tuple[int, ...]
    timeline: bool
    wavelengths: dict[int, tuple[float, ...]]
    spectral: dict[tuple[int, float], bool]
    paths: dict[tuple[int, float], str]
    affines: dict[tuple[int, float], np.ndarray]
    masks: dict[tuple[int, float], MaskRef | None]
    warps: dict[tuple[Frame, Frame], np.ndarray]
    shared_rois: tuple[AreaRoi, ...]
    rois_by_cube: dict[int, tuple[AreaRoi, ...]]
    geometry: GeometrySettings
    background: BackgroundSettings
    detection: AreaRoiDetectionSettings
    border: Border
    times: dict

    def source(self) -> ScanSource:
        s = self
        return ScanSource(
            cube_indices=lambda: s.chosen,
            wavelengths_for_cube=lambda cube: s.wavelengths[cube],
            is_spectral=lambda cube, wl: s.spectral[(cube, float(wl))],
            record_path=lambda cube, wl: s.paths[(cube, float(wl))],
            rois=lambda: s.shared_rois,
            rois_at=lambda cube: s.rois_by_cube[cube] if s.timeline else s.shared_rois,
            has_timeline=lambda: s.timeline,
            chromatic_affine=lambda cube, wl: s.affines[(cube, float(wl))],
            chromatic_affine_between=lambda a, b: s.warps[((int(a[0]), float(a[1])), (int(b[0]), float(b[1])))],
            resolve_mask=lambda cube, wl: s.masks[(cube, float(wl))],
            geometry=lambda: s.geometry,
            background=lambda: s.background,
            detection=lambda: s.detection,
            default_border=lambda: s.border,
            all_cube_indices=lambda: s.dataset_cubes,
            frame_times_ms=lambda: s.times,
        )


def snapshot_source(source: ScanSource, cubes: Sequence[int] | None = None) -> ScanSource:
    """Read everything a scan needs from ``source`` **now** and return a :class:`ScanSource` over plain tables.

    Call this on the thread that owns the modules (the GUI thread); it is a few lookups per *frame* (71,685 frames on a 2,655-cube
    dataset: the check after every mask edit froze the window for 3 to 4 s before 2026-11-23). Afterwards
    :func:`build_scan_plan` can run on any thread: nothing it reads is a live module or a live ROI object (the ROIs are copied),
    so an edit made while the scan is being prepared or run cannot change it. The only deferred work is decoding the stored ignore
    masks (``MaskRef.load``), which is the expensive part and is safe off-thread because a ``MaskChange`` is immutable.

    ``cubes`` limits what is read (unknown cubes raise ``ValueError``, as in ``build_scan_plan``)."""
    return take_snapshot(source, cubes).source()


def take_snapshot(source: ScanSource, cubes: Sequence[int] | None = None) -> ScanSnapshot:
    """`snapshot_source`'s reading, returned as a picklable :class:`ScanSnapshot` (same rules: GUI thread, ``cubes`` limits)."""
    chosen = _choose_cubes(source, cubes)
    timeline = bool(source.has_timeline())
    wavelengths: dict[int, tuple[float, ...]] = {}
    spectral: dict[tuple[int, float], bool] = {}
    paths: dict[tuple[int, float], str] = {}
    affines: dict[tuple[int, float], np.ndarray] = {}
    masks: dict[tuple[int, float], MaskRef | None] = {}
    warps: dict[tuple[Frame, Frame], np.ndarray] = {}
    dataset_cubes = _dataset_cubes(source)
    chosen_set = set(chosen)
    cache = source.frame_cache
    for cube in dataset_cubes:  # the wavelength axis of the result covers every cube; the details below only the chosen ones
        table = None if cache is None else cache.table(cube)
        if table is None:
            table = _read_cube_table(source, cube)
            if cache is not None:
                cache.keep(cube, table)
        wavelengths[cube] = table.wavelengths
        spectral.update(table.spectral)
        if cube not in chosen_set:
            continue
        if table.detail is None:
            table.detail = _read_frame_detail(source, cube, table)
        paths.update(table.detail.paths)
        affines.update(table.detail.affines)
        masks.update(table.detail.masks)
        warps.update(table.detail.warps)

    # One copy per live ROI object (rois_at hands out the same stored ROI for many cubes). The dict keeps the original alive next to its
    # copy: a temporary ROI that was freed could otherwise lend its id() to a different ROI and get the wrong copy.
    copies: dict[int, tuple[AreaRoi, AreaRoi]] = {}

    def one_copy(roi: AreaRoi) -> AreaRoi:
        # Look first, copy only a ROI not seen yet. (`dict.setdefault(key, (roi, copy.copy(roi)))` builds the copy *before* it looks, so with 160 ROIs x
        # 2,655 cubes it made 425,000 copies to keep 160: 2.8-4.2 s of frozen window after every ROI edit, 2026-12-01 log; 0.26 s now.)
        kept = copies.get(id(roi))
        if kept is None:
            kept = copies[id(roi)] = (roi, copy.copy(roi))
        return kept[1]

    # One copied tuple per distinct tuple of ROIs: `rois_for_cubes` hands the same tuple to every cube whose ROIs are the same (2026-12-01: copying
    # 160 ROIs for each of 2,655 cubes was 425,000 lookups, 1.4 s, on top of 1.3 s of `rois_at`, with 4 timeline ROIs; the source is kept alive by `seen`).
    seen: dict[int, tuple[Sequence[AreaRoi], tuple[AreaRoi, ...]]] = {}

    def copy_of(rois: Sequence[AreaRoi]) -> tuple[AreaRoi, ...]:
        kept = seen.get(id(rois))
        if kept is None:
            kept = seen[id(rois)] = (rois, tuple(one_copy(r) for r in rois))
        return kept[1]

    shared_rois = () if timeline else copy_of(source.rois())
    if not timeline:
        rois_by_cube = {}
    elif source.rois_for_cubes is not None:
        resolved = source.rois_for_cubes(chosen)
        rois_by_cube = {cube: copy_of(resolved[cube]) for cube in chosen}
    else:
        rois_by_cube = {cube: copy_of(source.rois_at(cube)) for cube in chosen}
    geometry, background, detection = source.geometry(), source.background(), source.detection()
    border = source.default_border()
    times = dict(source.frame_times_ms()) if source.frame_times_ms is not None else {}

    return ScanSnapshot(
        chosen=tuple(chosen), dataset_cubes=tuple(dataset_cubes), timeline=timeline, wavelengths=wavelengths, spectral=spectral, paths=paths,
        affines=affines, masks=masks, warps=warps, shared_rois=tuple(shared_rois), rois_by_cube=rois_by_cube, geometry=geometry,
        background=background, detection=detection, border=border, times=times,
    )
