"""The scan as the displays see it, built without holding the scan file in memory. Pure, no Qt.

**Why.** The app used to read the whole ``scan.h5`` into memory (every array as float64) and then make a second, paired copy for the displays. On
the LbL session (1,973 cubes x 3,754 ROIs, 1,996 of them samples) that was 10.9 GB + 5.8 GB; with 4-7 GB of the 32 GB free, Windows swapped, and
the start-up pairing took 116-197 s where the same code takes ~35 s with memory to spare (`docs/scan_results_memory_design_2026-12-23.md`,
2026-12-25). The displays need far less than that, so only that is kept.

**What it holds** (:class:`DisplayScan`), for every cube and every sample ROI: one row per sample ROI, its reference side the sample's effective
reference (`reference_pairing`; the same rows and numbers as ``pair_scan`` gives):

- ``mean`` float64 ``[cube, roi, wavelength, side]``: the mean of the stored reduction (float32 in the file, read back as float64; a pooled
  reference is computed in float64);
- ``has_pixels`` bool ``[cube, roi, wavelength]``: ``n_valid > 0`` on both sides;
- ``sample_pixels`` uint32 ``[cube, roi, wavelength]``: ``n_valid`` of the sample side (the data checks' "pixels change inside the pair");
- ``mask_touched`` bool ``[cube, roi, wavelength]``: ``n_masked > 0`` on either side (the Sensorgram's mask marks);
- ``cell_hash`` uint64 ``[cube, roi]``: 0 where the cell is not complete (the sample, or one of its linked references, never computed).

The standard deviations and pixel counts of both sides come from :meth:`DisplayScan.cube_detail`, **one cube at a time** (the Spectra error bars,
maintainer 2026-12-25): read from the file and paired again, a few milliseconds, with a small cache. 2.3 GB instead of 17 GB on the LbL session;
it grows with sample ROIs x cubes.

**How it is built** (:func:`build_display_scan`): the file is read a block of cubes at a time, only ``mean``, ``n_valid`` and ``n_masked``
(`scan_store.read_scan_cubes`), each block is paired (``apply_pairing`` with one ``plan_pairing`` for the whole file: the same numbers as
``pair_scan``) and only the parts above are kept. One thread reads the blocks in order while up to :data:`PAIR_THREADS_CAP` threads pair them
(numpy lets go of the GIL); each block writes only its own cubes, so the view is the same at any thread count. The file is open for one block
at a time, so a scan's writer is never held up for the whole read; each block's cell
hashes are read with its numbers, and the hashes of the whole file (what the staleness check compares with, :attr:`DisplayScan.file`) are put
together from the blocks, so they always describe the numbers held. A file replaced while it is read raises `scan_store.ScanFileChanged`.

**The trace disk cache's key** (:attr:`DisplayScan.content_key`, maintainer 2026-12-25): a hash of what the numbers are made from (the file's
cell hashes, axes and schema, the reduction and the pairing: each ROI's role and links), not of the numbers. Same hash => same numbers is the
scan's own rule (`scan_fingerprint`), so equal keys mean equal numbers, and no 1.5 GB of arrays has to be hashed.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from lspr_core.perf import get_runtime

from ..domain.roi_links import is_reference
from ..domain.roi_model import AreaRoi
from ..progress import Cancelled
from .reference_pairing import REFERENCE, SAMPLE, PairingPlan, apply_pairing, pair_scan, plan_pairing
from .scan_store import ScanFileChanged, ScanHeader, StoredScan, read_scan_cubes
from .spectral_passband import CorrectionAxis
from .trace_disk_cache import fingerprint_arrays

BLOCK_CELLS = 8_000_000
"""Cells ``[cube, roi, wavelength, side]`` of one array per block read (~64 MB as float64): bounds the memory a build needs beyond the view."""

PAIR_THREADS_CAP = 2
"""Threads that pair the blocks of :func:`build_display_scan` (a small fixed pool, `lspr_core.perf` ``pool_threads``). On the LbL session's file
(2026-12-28, `docs/display_scan_pairing_threads_2026-12-28.md`) the reading (~12 s) sets the time from 2 threads on: 1 thread 14.3 s, 2 / 4 / 8
threads 12.9 s. More threads would only hold more blocks in memory (~250 MB each); 2 keep up with a read down to ~7 s."""

DETAIL_CACHE_CUBES = 32
"""Cubes whose spread and counts :meth:`DisplayScan.cube_detail` keeps (~1 MB each on the LbL session): stepping back and forth reads nothing."""


def primary_method(methods: Sequence[str]) -> str:
    """The stored reduction the displays read: ``mean`` when the file has it, else the first."""
    return "mean" if "mean" in methods else methods[0]


@dataclass(frozen=True)
class CubeDetail:
    """The spread and pixel counts of every row of a :class:`DisplayScan` on one cube: ``std`` float64 and ``n_valid`` uint32, both
    ``[roi, wavelength, side]`` (the paired view's rows and sides)."""

    std: np.ndarray
    n_valid: np.ndarray


class _MemoryDetails:
    """Cube details of a paired scan held in memory (`display_scan_of`)."""

    def __init__(self, paired: StoredScan) -> None:
        self._paired = paired

    def detail(self, cube_row: int) -> CubeDetail:
        return CubeDetail(self._paired.std[cube_row], self._paired.n_valid[cube_row])


class _FileDetails:
    """Cube details read from the file and paired again, one cube at a time; refuses (`ScanFileChanged`) when the file no longer holds the numbers
    the view was built from (a scan wrote that cube since: its cell hashes differ). Thread-safe; the newest ``DETAIL_CACHE_CUBES`` are kept."""

    def __init__(self, file: ScanHeader, plan: PairingPlan, method: str, roi_ids: tuple[int, ...]) -> None:
        self._file, self._plan, self._method, self._roi_ids = file, plan, method, roi_ids
        self._cache: OrderedDict[int, CubeDetail] = OrderedDict()
        self._lock = threading.Lock()

    def detail(self, cube_row: int) -> CubeDetail:
        with self._lock:
            found = self._cache.get(cube_row)
            if found is not None:
                self._cache.move_to_end(cube_row)
                return found
        block = read_scan_cubes(self._file, slice(cube_row, cube_row + 1), methods=(self._method,), spread=True)
        if not np.array_equal(block.cell_hash[0], self._file.cell_hash[cube_row]):
            raise ScanFileChanged(f"{self._file.path.name} holds newer numbers for this cube than the ones shown")
        paired = apply_pairing(block, self._plan).stored  # the view's own plan: the same pairing as its numbers
        if tuple(paired.roi_ids) != self._roi_ids:  # cannot happen for the same file and ROIs; said, never shown against the wrong rows
            raise ScanFileChanged(f"{self._file.path.name}: the rows of this cube do not match the ones shown")
        found = CubeDetail(paired.std[0], paired.n_valid[0])
        with self._lock:
            self._cache[cube_row] = found
            while len(self._cache) > DETAIL_CACHE_CUBES:
                self._cache.popitem(last=False)
        return found


@dataclass(eq=False)
class DisplayScan:
    """The display's view of a scan (module docstring). Arrays are shared and read-only. ``file``: the file's header with its cell hashes as read
    together with the numbers (the staleness check compares with it). ``sources`` / ``problems``: per sample ROI, where its reference comes from
    (``domain.roi_links`` ``SOURCE_*``) and, when it has none, why (`reference_pairing.PairedScan`)."""

    file: ScanHeader
    cube_indices: tuple[int, ...]
    roi_ids: tuple[int, ...]
    wavelength_nm: tuple[float, ...]
    method: str
    mean: np.ndarray
    has_pixels: np.ndarray
    sample_pixels: np.ndarray
    mask_touched: np.ndarray
    cell_hash: np.ndarray
    content_key: str
    details: _MemoryDetails | _FileDetails
    sources: dict[int, str] = field(default_factory=dict)
    problems: dict[int, str] = field(default_factory=dict)
    spectral: CorrectionAxis | None = None
    """The spectral correction the display applies (``spectral_passband.py``): None = none, the nominal wavelengths. Never read from the file: ``ScanResultsModule``
    puts it on the display's copy (``dataclasses.replace``; the arrays are shared), so a changed correction is a different object and every cache that keys on the
    object's identity misses. ``wavelength_nm`` stays the nominal axis (hashes, plan matching); only the spectrum builders read ``abscissa_nm``."""

    @property
    def path(self) -> Path:
        return self.file.path

    @property
    def layout_id(self) -> np.ndarray:
        """int32 ``[cube]``: the ROI layout of the latest write of each cube (`scan_store`)."""
        return self.file.layout_id

    @property
    def layouts(self) -> dict[int, str]:
        return self.file.layouts

    def computed(self) -> np.ndarray:
        """bool [cube, roi]: the cell is complete."""
        return self.cell_hash != 0

    def cube_detail(self, cube_row: int) -> CubeDetail:
        """The spread and pixel counts of every row on the cube at position ``cube_row`` (call off the GUI thread: it may read the file). Raises
        `scan_store.ScanFileChanged` when the file holds newer numbers than the view (a scan wrote that cube since; the view is read again after the
        scan), and `scan_store.ScanFileError` when the file cannot be read."""
        return self.details.detail(int(cube_row))

    def abscissa_nm(self) -> np.ndarray:
        """The x value of each wavelength of the scan for a spectrum: the nominal wavelength, or the centre of gravity of its measured band under a spectral correction."""
        if self.spectral is None:
            return np.asarray(self.wavelength_nm, dtype=np.float64)
        return self.spectral.x_nm

    def passband_moments(self) -> np.ndarray | None:
        """``[wavelength, order + 1]`` central moments of each band when the correction is the full profile, else None."""
        return None if self.spectral is None else self.spectral.moments

    def band_widths(self) -> np.ndarray | None:
        """``[wavelength, 3]`` ``(sigma_nm, mean photon energy eV, energy std eV)`` of each band when the correction is the full profile, else None (what the Gaussian and Voigt fits average over)."""
        return None if self.spectral is None else self.spectral.band

    def spectral_info(self) -> dict:
        """The spectral correction as plain data for the record beside an exported table (``{"mode": "none"}`` without one)."""
        return {"mode": "none"} if self.spectral is None else dict(self.spectral.info)


def content_key(file: ScanHeader, method: str, rois: Sequence[AreaRoi], changed: Collection[int]) -> str:
    """What the numbers of the view are made from (module docstring): the file's schema, axes and cell hashes, the reduction, and the pairing."""
    pairing = tuple(sorted((int(r.area_roi_id), bool(is_reference(r)), tuple(int(i) for i in r.reference_roi_ids)) for r in rois))
    return fingerprint_arrays([
        ("schema_version", str(file.attrs.get("schema_version", ""))), ("method", method),
        ("roi_ids", np.asarray(file.roi_ids, dtype=np.int64)), ("cubes", np.asarray(file.cube_indices, dtype=np.int64)),
        ("wavelengths", np.asarray(file.wavelength_nm, dtype=np.float64)), ("cell_hash", np.asarray(file.cell_hash, dtype=np.uint64)),
        ("pairing", repr(pairing)), ("changed", repr(tuple(sorted(int(i) for i in changed)))),
    ])


class _Parts:
    """The arrays of a view, filled block by block."""

    def __init__(self, n_cube: int, roi_ids: tuple[int, ...], n_wl: int) -> None:
        n_roi = len(roi_ids)
        self.roi_ids = roi_ids
        self.mean = np.empty((n_cube, n_roi, n_wl, 2), dtype=np.float64)
        self.has_pixels = np.empty((n_cube, n_roi, n_wl), dtype=bool)
        self.sample_pixels = np.empty((n_cube, n_roi, n_wl), dtype=np.uint32)
        self.mask_touched = np.empty((n_cube, n_roi, n_wl), dtype=bool)
        self.cell_hash = np.empty((n_cube, n_roi), dtype=np.uint64)

    def put(self, c: slice, paired: StoredScan, method: str) -> None:
        if tuple(paired.roi_ids) != self.roi_ids:  # the same ROIs and file give the same rows in every block
            raise ScanFileChanged("the rows of the scan changed while it was being read")
        n_valid = paired.n_valid
        self.mean[c] = paired.values[method]
        self.has_pixels[c] = (n_valid[..., SAMPLE] > 0) & (n_valid[..., REFERENCE] > 0)
        self.sample_pixels[c] = n_valid[..., SAMPLE]
        # either side, written out: `.any(axis=-1)` over the two sides took 70 ms per block of the LbL session, this ~7 ms (the same array)
        self.mask_touched[c] = (paired.n_masked[..., SAMPLE] > 0) | (paired.n_masked[..., REFERENCE] > 0)
        self.cell_hash[c] = paired.cell_hash


def build_display_scan(
    header: ScanHeader,
    rois: Sequence[AreaRoi],
    changed: Collection[int] = (),
    *,
    cancelled: Callable[[], bool] | None = None,
    progress: Callable[[float, str], None] | None = None,
    stages: dict[str, float] | None = None,
    threads: int | None = None,
) -> DisplayScan:
    """The :class:`DisplayScan` of the file ``header`` was read from (`scan_store.read_scan_header`), paired for ``rois`` (the session's ROIs:
    roles and links; empty = every ROI its own sample) with ``changed`` (`scan_identity.ids_with_changed_identity`). Reads the file block by
    block (module docstring). ``cancelled`` is checked before each block (raises `Cancelled`); ``progress(fraction, message)`` after each.
    ``stages`` (optional) receives ``read_ms`` (this thread reading), ``pair_ms`` (the pairing threads' time added up), ``wait_ms`` (this
    thread waiting for them) and ``threads``. Raises `scan_store.ScanFileChanged` when the file is replaced meanwhile.

    **Threads.** This thread reads the blocks one after another (one reader at a time is what the file's lock allows); each block is paired on
    a small pool (``threads``, None = `lspr_core.perf` ``pool_threads(PAIR_THREADS_CAP)``) while the next one is read. A block writes only its
    own cubes of the view, and the pairing plan is made once and only read, so the view is the same at any thread count and any finishing
    order. At most ``threads`` blocks are being paired and one read, which bounds the memory (~250 MB per block on the LbL session)."""
    rois = tuple(rois)
    method = primary_method(header.methods)
    n_cube, n_roi, n_wl = len(header.cube_indices), len(header.roi_ids), len(header.wavelength_nm)
    block = max(1, BLOCK_CELLS // max(1, n_roi * n_wl * 2))
    cell_hash = np.empty((n_cube, n_roi), dtype=np.uint64)  # the file's own hashes, as read with the numbers
    recipe_id = np.empty((n_cube, n_roi), dtype=np.int32)
    layout_id = np.empty(n_cube, dtype=np.int32)
    plan = plan_pairing(header.roi_ids, rois, changed)  # once: the same for every block (~30 ms of Python per block before)
    parts = _Parts(n_cube, plan.roi_ids if plan.unchanged else plan.samples, n_wl)
    workers = max(1, int(threads)) if threads is not None else get_runtime().pool_threads(PAIR_THREADS_CAP, extra_free=1)
    pair_s = [0.0]
    pair_lock = threading.Lock()

    def pair_block(c: slice, raw: StoredScan) -> None:
        started = time.perf_counter()
        parts.put(c, apply_pairing(raw, plan).stored, method)
        with pair_lock:
            pair_s[0] += time.perf_counter() - started

    read_s = wait_s = 0.0
    pending: deque[tuple[slice, Future]] = deque()

    def finish_oldest() -> None:
        nonlocal wait_s
        c, future = pending.popleft()
        started = time.perf_counter()
        future.result()  # re-raises a block's error here, on the reading thread
        wait_s += time.perf_counter() - started
        if progress is not None:
            progress(min(1.0, c.stop / max(n_cube, 1)), "Reading the scan results")

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="scan-results-pair-block") as pool:
        try:
            for start in range(0, max(n_cube, 1), block):  # (an empty file still gives its rows: one empty block)
                if cancelled is not None and cancelled():
                    raise Cancelled()
                c = slice(start, min(start + block, n_cube))
                t0 = time.perf_counter()
                raw = read_scan_cubes(header, c, methods=(method,), spread=False)
                read_s += time.perf_counter() - t0
                cell_hash[c], recipe_id[c], layout_id[c] = raw.cell_hash, raw.recipe_id, raw.layout_id
                pending.append((c, pool.submit(pair_block, c, raw)))
                del raw
                while len(pending) > workers:  # the oldest block done before another is read: memory stays bounded
                    finish_oldest()
            while pending:
                finish_oldest()
        except BaseException:
            for _c, future in pending:
                future.cancel()  # blocks not started yet; the running ones finish when the pool closes
            raise
    if stages is not None:
        stages.update(read_ms=read_s * 1e3, pair_ms=pair_s[0] * 1e3, wait_ms=wait_s * 1e3, threads=workers)
    file = ScanHeader(
        path=header.path, attrs=header.attrs, cube_indices=header.cube_indices, roi_ids=header.roi_ids, wavelength_nm=header.wavelength_nm,
        methods=header.methods, cell_hash=cell_hash, recipe_id=recipe_id, layout_id=layout_id, recipes=header.recipes, layouts=header.layouts,
        recipe_digests=header.recipe_digests,
    )
    return DisplayScan(
        file=file, cube_indices=header.cube_indices, roi_ids=parts.roi_ids, wavelength_nm=header.wavelength_nm, method=method,
        mean=parts.mean, has_pixels=parts.has_pixels, sample_pixels=parts.sample_pixels, mask_touched=parts.mask_touched, cell_hash=parts.cell_hash,
        content_key=content_key(file, method, rois, changed), details=_FileDetails(file, plan, method, parts.roi_ids),
        sources=dict(plan.sources), problems=dict(plan.problems),
    )


def header_of(stored: StoredScan) -> ScanHeader:
    """The :class:`~.scan_store.ScanHeader` of a whole scan held in memory."""
    return ScanHeader(
        path=stored.path, attrs=stored.attrs, cube_indices=tuple(stored.cube_indices), roi_ids=tuple(stored.roi_ids),
        wavelength_nm=tuple(stored.wavelength_nm), methods=tuple(stored.values), cell_hash=stored.cell_hash, recipe_id=stored.recipe_id,
        layout_id=stored.layout_id, recipes=stored.recipes, layouts=stored.layouts, recipe_digests=stored.recipe_digests,
    )


def display_scan_of(stored: StoredScan, rois: Sequence[AreaRoi] = (), changed: Collection[int] = ()) -> DisplayScan:
    """The :class:`DisplayScan` of a whole scan held in memory (``read_scan``, or made in a test or tool), paired for ``rois`` as
    :func:`build_display_scan` pairs a file: the same parts from the same pairing. ``stored`` must hold ``std`` and ``n_nominal``."""
    rois = tuple(rois)
    file = header_of(stored)
    method = primary_method(file.methods)
    paired = pair_scan(stored, rois, changed)
    parts = _Parts(len(file.cube_indices), tuple(int(r) for r in paired.stored.roi_ids), len(file.wavelength_nm))
    parts.put(slice(None), paired.stored, method)
    return DisplayScan(
        file=file, cube_indices=file.cube_indices, roi_ids=parts.roi_ids, wavelength_nm=file.wavelength_nm, method=method,
        mean=parts.mean, has_pixels=parts.has_pixels, sample_pixels=parts.sample_pixels, mask_touched=parts.mask_touched, cell_hash=parts.cell_hash,
        content_key=content_key(file, method, rois, changed), details=_MemoryDetails(paired.stored),
        sources=dict(paired.sources), problems=dict(paired.problems),
    )
