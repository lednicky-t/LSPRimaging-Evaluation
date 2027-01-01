"""The scan result file ``analysis/scan.h5`` (schema ``lspri_scan`` 1.2). Layout and decisions: plan doc section 15. No Qt.

Holds only what step 1 produces: per cube, ROI, wavelength and side the reduced pixel **mean**, **STD**, ``n_valid``, ``n_nominal`` and ``n_masked``
(absorbance, fits and metrics are recomputed from these, never stored). Readable with plain ``h5py`` / ``xarray`` / pandas (HDF5 1.10 or later,
see "Storage")::

    /processed/scan/value/mean  float32 [cube, roi, wavelength, side]    side 0 = sample, 1 = reference; NaN = no value
    /processed/scan/std         float32 [same]      spread of the valid pixels (SEM = std / sqrt(n_valid))
    /processed/scan/n_valid     uint32  [same]      pixels with a value
    /processed/scan/n_nominal   uint32  [same]      pixels in the aperture after the exclusions
    /processed/scan/n_masked    uint32  [same]      aperture pixels the ignore mask removed (> 0: a mask touched this ROI side; the Sensorgram marks it)
    /axes/   cube_index, roi_id, wavelength_nm, side (HDF5 dimension scales), acquired_at_unix_ms int64 [cube, wavelength] (0 = unknown)
    /metadata/recipes/<n>, /metadata/roi_layouts/<n>   readable JSON (what produced the numbers; see scan_fingerprint)
    /state/  cell_hash uint64 [cube, roi] (0 = never computed), recipe_id int32 [cube, roi], layout_id int32 [cube]

The axes are the whole dataset's (every spectral cube, the wavelength union, the ROI ids), so a partial run and a full run share one file.

**Crash safety.** A cube is written in this order: its ``cell_hash`` row is set to 0, the values are written and flushed, then the real
hash, ``recipe_id`` and ``layout_id`` are written. A crash at any point leaves a cube either complete or marked "never computed"; a stale
hash can never sit on half-written values. The file is created under a temporary name and renamed, so a half-made file is never taken for a
result. One writer at a time (the scan task's thread); readers open it read-only.

**One opening at a time** (:func:`scan_file_access`). HDF5 refuses to open a file for writing while another handle of the same process has it
open for reading ("file is already open for read-only"), so a reader of the display (`display_scan`: a block of cubes at start-up, one cube for
the Spectra error bars) could make the scan's writer fail. Every opening of the scan file in the app, and every rename onto it, holds the
file's lock for as long as the file is open; readers hold it for one short read, the writer for one batch.

``write_batch`` writes several cubes with one opening of the file, in the same order for the whole batch (all their hashes to 0,
all values, all real hashes); ``ScanWriter`` runs it on a thread of its own so the collector of results never waits for the disk.
``write_cells`` refreshes only some ROI rows of a cube, in the same order (those hashes to 0, values flushed, real hashes last);
the other rows of the cube are not touched. ``state/layout_id`` of such a cube then names the layout of the latest write: still true for every
cell, because a cell that was not rewritten depends only on geometry that is identical in the old and the new layout (``scan_fingerprint``).

**Storage** (``docs/scan_file_compression_2026-12-23.md``): one chunk per cube; the big arrays are compressed (shuffle + gzip 1) and ``mean`` /
``std`` are float32, about 31 % of the plain float64 size on real sessions. float32 changes a stored value by at most 6e-8 of itself (1/6,000 of its
SEM); the Sensorgram metric moves by at most 0.02 pm against 100-200 pm of cube-to-cube noise. Readers get float64 back (:func:`read_scan`), so
everything after the file computes as before. A rewritten compressed chunk can change size and move; the file is made with persisted free-space
tracking (:data:`_FILE_SPACE`), so HDF5 reuses the old space in later openings and a refresh does not make the file grow beyond a one-time slack.
That setting is why readers need HDF5 1.10 or later (MATLAB R2021b or later). A file of an older layout (plain float64, or gzip without the
free-space setting) is converted once by ``prepare`` (:meth:`ScanStore._convert_to_current_layout`): copied into a new file, compared array for
array (floats against their float32 rounding), and only then swapped in.

**When the file does not fit** (other ROI ids, wavelength axis, cube list or reduction methods; or an unknown schema) the old file is
moved to ``scan.previous.h5`` (one backup slot) and a new one is made; nothing is deleted without a copy.

**Added, deleted or reordered ROIs keep their numbers.** When only the ROI list differs, or the same ids now name other
ROIs, ``prepare`` (given the current cell hashes) carries every cell whose stored hash proves it is still current into its ROI's new row
(``scan_carry``), under the new hash. The other cells of the new file are "never computed".

**A run limited to selected ROIs** also reads the ROIs the selected ones' edit put out of date (``scan_neighbours``) and
leaves the other rows of a cube as they were, possibly out of date. Their hash says so;
``state/layout_id`` and the acquisition times of such a cube describe the latest write only.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import h5py
import numpy as np

from ..applog.events import log_event
from ..domain.roi_shapes import Circle, Rectangle
from ..progress import Cancelled
from ..version import APP_NAME, APP_VERSION
from .frame_reduce import RoiSet
from .scan_carry import Carry, candidate_rows, find_carry
from .scan_chunks import read_rows
from .scan_disk_space import growth_bound_bytes
from .scan_arrays import CubeNumbers
from .scan_fingerprint import recipe_digest, recipe_json, recipe_of, stamped_by_previous_formula
from .scan_jobs import WAVELENGTH_KEY_DECIMALS, ScanPlan
from .spectral_passband import CorrectionAxis

logger = logging.getLogger(__name__)

FILE_NAME = "scan.h5"
BACKUP_NAME = "scan.previous.h5"
SCHEMA_NAME = "lspri_scan"
SCHEMA_VERSION = "1.2"  # 1.1: + n_masked (a 1.0 file is replaced like any file that does not fit); 1.2: float32 mean / std, compressed (a 1.1 file is converted)
SCHEMA_MAJOR = 1
SCHEMA_MINOR = 2
STORED_FLOAT = np.dtype(np.float32)
"""The type ``mean`` and ``std`` are stored in; :func:`read_scan` gives them back as float64."""
_COMPRESSION = {"compression": "gzip", "compression_opts": 1, "shuffle": True}
"""The filters of the big per-cube arrays: shuffle makes gzip 1 smaller and faster than gzip alone (measured on real scans), level 4 gains < 2 %."""
_FILE_SPACE = {"fs_strategy": "fsm", "fs_persist": True, "libver": ("v110", "latest")}
"""The file keeps its free-space list across openings, so the space of a rewritten (moved) compressed chunk is used again."""
_IDENTITY_ATTRS = ("schema_version", "schema_major", "schema_minor")
"""Attributes that describe the layout: a converted copy keeps its own (the current ones)."""
CONVERTING_TEXT = "Converting the scan file to the smaller format (once)"
"""The progress message of the one-time conversion (:meth:`ScanStore._convert_to_current_layout`); the Sensorgram's header shows it too."""
_COPY_SHARE = 0.73
"""Share of a conversion's time that is the copy (the rest: the comparison): 6.9 of 9.4 s on the real LbL file (626 MB), see the compression doc."""
FORMAT_NAME = "lspri_scan_hdf5"
FORMAT_VERSION = 1
SIDE_LABELS = ("sample", "reference")
DIM_LABELS = ("cube", "roi", "wavelength", "side")
_STRING = h5py.string_dtype("utf-8")


class ScanFileError(Exception):
    """The file is not a scan file this version can read (unknown schema, newer major version, damaged)."""


class ScanFileChanged(ScanFileError):
    """The file no longer has the axes it had when it was first read (another scan replaced it meanwhile): what was read from it before does not
    go with what it holds now. The reader drops what it has; the file is read again after the scan."""


_FILE_LOCKS: dict[str, threading.RLock] = {}
_FILE_LOCKS_GUARD = threading.Lock()


@contextmanager
def scan_file_access(path: Path) -> Iterator[None]:
    """Hold the lock of the scan file at ``path`` (see "One opening at a time" in the module docstring). Re-entrant: a thread that holds it may
    open the file again inside."""
    key = os.path.normcase(os.path.abspath(path))
    with _FILE_LOCKS_GUARD:
        lock = _FILE_LOCKS.setdefault(key, threading.RLock())
    with lock:
        yield


@contextmanager
def _open(path: Path, mode: str, **kwargs) -> Iterator[h5py.File]:
    """``h5py.File(path, mode)`` while holding :func:`scan_file_access`."""
    with scan_file_access(path), h5py.File(path, mode, **kwargs) as f:
        yield f


@dataclass
class StoredScan:
    """A scan file, or a block of its cubes (:func:`read_scan_cubes`), read into memory. ``std`` and ``n_nominal`` are None when they were not
    read (``spread=False``: the display view needs neither)."""

    path: Path
    attrs: dict[str, object]
    cube_indices: tuple[int, ...]
    roi_ids: tuple[int, ...]
    wavelength_nm: tuple[float, ...]
    acquired_at_unix_ms: np.ndarray
    values: dict[str, np.ndarray]
    std: np.ndarray | None
    n_valid: np.ndarray
    n_nominal: np.ndarray | None
    n_masked: np.ndarray
    cell_hash: np.ndarray
    recipe_id: np.ndarray
    layout_id: np.ndarray
    recipes: dict[int, str] = field(default_factory=dict)
    layouts: dict[int, str] = field(default_factory=dict)
    recipe_digests: dict[int, str] = field(default_factory=dict)  # recipe id -> the digest (hex) its cells' hashes were made with; empty: not known
    spectral: CorrectionAxis | None = None
    """The spectral correction the display applies (``spectral_passband.py``): None = none, the nominal wavelengths. Never read from the file: ``ScanResultsModule``
    puts it on the display's copy, so a changed correction is a different object (every cache that keys on the object's identity misses) and the file's own object, which the
    staleness check compares with, is untouched. ``wavelength_nm`` stays the nominal axis (hashes, plan matching); only the spectrum builders read ``abscissa_nm``."""

    def computed(self) -> np.ndarray:
        """bool [cube, roi]: the cell was written completely."""
        return self.cell_hash != 0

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


def _shape_json(shape) -> dict:
    """A ROI's shape for the readable layout record (a mask is described by its box, not its pixels)."""
    if isinstance(shape, Circle):
        return {"kind": "circle", "diameter_px": float(shape.diameter_px)}
    if isinstance(shape, Rectangle):
        return {"kind": "rectangle", "width_px": float(shape.width_px), "height_px": float(shape.height_px), "angle_deg": float(shape.angle_deg)}
    return {"kind": "mask", "x0": int(shape.mask.x0), "y0": int(shape.mask.y0), "shape": list(shape.mask.mask.shape[:2])}


def layout_entry(roi, is_reference: bool) -> dict:
    """One ROI of the readable layout record: its number and geometry as the scan uses them. The one place that writes it (`layout_json`), and the one the
    identity check (`scan_identity`) describes a current ROI with, so the two are always the same text."""
    return {
        "roi_id": int(roi.area_roi_id), "center_x": float(roi.center_x), "center_y": float(roi.center_y),
        "shape": _shape_json(roi.shape),
        "border": None if roi.border is None else {"gap_px": roi.border.gap_px, "thickness_px": roi.border.thickness_px, "enabled": roi.border.enabled},
        **({"role": "reference"} if is_reference else {}),  # written only for a reference ROI: an all-sample layout reads as before
    }


def layout_json(rs: RoiSet) -> str:
    """The ROI table of one layout, readable (ids and geometry as the scan used them)."""
    rows = [layout_entry(r, bool(rs.is_ref[i])) for i, r in enumerate(rs.rois)]
    return json.dumps(
        {"default_border": {"gap_px": rs.default_border.gap_px, "thickness_px": rs.default_border.thickness_px, "enabled": rs.default_border.enabled},
         "rois": rows},
        indent=1, default=str,
    )


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _wl_keys(values) -> tuple[float, ...]:
    return tuple(round(float(v), WAVELENGTH_KEY_DECIMALS) for v in values)


def _read_identity(handle: h5py.File) -> None:
    name = handle.attrs.get("schema_name")
    if name != SCHEMA_NAME:
        raise ScanFileError(f"not a scan file (schema_name {name!r}, expected {SCHEMA_NAME!r})")
    major = int(handle.attrs.get("schema_major", -1))
    if major != SCHEMA_MAJOR:
        raise ScanFileError(f"scan file schema {handle.attrs.get('schema_version')!r} is not supported (this version reads {SCHEMA_MAJOR}.x)")


def _strings(group: h5py.Group) -> dict[int, str]:
    return {int(name): group[name].asstr()[()] for name in group}


def _digests(group: h5py.Group) -> dict[int, str]:
    """Recipe id -> its ``digest`` attribute (what :meth:`ScanStore.prepare` looks a recipe up by, and the recipe part of its cells' hashes)."""
    return {int(name): _text(group[name].attrs.get("digest", "")) for name in group}


def _as_float64(dataset: h5py.Dataset, rows: slice) -> np.ndarray:
    """Rows of a stored float array as float64 (everything after the file computes in float64; the cast is exact), decoded on a few threads
    (`scan_chunks`)."""
    return read_rows(dataset, rows, np.float64)


@dataclass(frozen=True, eq=False)
class ScanHeader:
    """Everything of a scan file but its numbers: the axes, the cell hashes, the layout of each cube and the readable records (a few MB at most).
    What the staleness check (`scan_check_process.StoredHashes`) and the identity check (`scan_identity`) read, and what a block read
    (:func:`read_scan_cubes`) is checked against. ``methods``: the stored reductions (``processed/scan/value``)."""

    path: Path
    attrs: dict[str, object]
    cube_indices: tuple[int, ...]
    roi_ids: tuple[int, ...]
    wavelength_nm: tuple[float, ...]
    methods: tuple[str, ...]
    cell_hash: np.ndarray
    recipe_id: np.ndarray
    layout_id: np.ndarray
    recipes: dict[int, str] = field(default_factory=dict)
    layouts: dict[int, str] = field(default_factory=dict)
    recipe_digests: dict[int, str] = field(default_factory=dict)  # recipe id -> the digest (hex) its cells' hashes were made with; empty: not known


def _header_of(f: h5py.File, path: Path) -> ScanHeader:
    _read_identity(f)
    scan = f["processed/scan"]
    if "n_masked" not in scan:
        raise ScanFileError(f"{Path(path).name} is from an older version (no mask counts): scan again to replace it")
    return ScanHeader(
        path=Path(path),
        attrs={k: (v.item() if hasattr(v, "item") else v) for k, v in f.attrs.items()},
        cube_indices=tuple(int(c) for c in f["axes/cube_index"][()]),
        roi_ids=tuple(int(r) for r in f["axes/roi_id"][()]),
        wavelength_nm=tuple(float(w) for w in f["axes/wavelength_nm"][()]),
        methods=tuple(scan["value"]),
        cell_hash=f["state/cell_hash"][()], recipe_id=f["state/recipe_id"][()], layout_id=f["state/layout_id"][()],
        recipes=_strings(f["metadata/recipes"]), layouts=_strings(f["metadata/roi_layouts"]), recipe_digests=_digests(f["metadata/recipes"]),
    )


def _cubes_of(f: h5py.File, header: ScanHeader, cubes: slice, methods: Collection[str] | None, spread: bool) -> StoredScan:
    """The cube rows ``cubes`` of the open file ``f``, which must still have ``header``'s axes (else :class:`ScanFileChanged`). Its cell hashes,
    layout and recipe ids are read with the numbers, so they always describe them (the header's may be older when a scan wrote meanwhile)."""
    same_axes = (
        tuple(int(c) for c in f["axes/cube_index"][()]) == header.cube_indices and tuple(int(r) for r in f["axes/roi_id"][()]) == header.roi_ids
        and tuple(f["processed/scan/value"]) == header.methods and f["axes/wavelength_nm"].shape[0] == len(header.wavelength_nm)
    )
    if not same_axes:
        raise ScanFileChanged(f"{header.path.name} was replaced while it was being read")
    scan = f["processed/scan"]
    names = header.methods if methods is None else tuple(m for m in header.methods if m in methods)
    return StoredScan(
        path=header.path, attrs=header.attrs, cube_indices=header.cube_indices[cubes], roi_ids=header.roi_ids, wavelength_nm=header.wavelength_nm,
        acquired_at_unix_ms=f["axes/acquired_at_unix_ms"][cubes],
        values={name: _as_float64(scan["value"][name], cubes) for name in names},
        std=_as_float64(scan["std"], cubes) if spread else None, n_valid=read_rows(scan["n_valid"], cubes),
        n_nominal=read_rows(scan["n_nominal"], cubes) if spread else None, n_masked=read_rows(scan["n_masked"], cubes),
        cell_hash=f["state/cell_hash"][cubes], recipe_id=f["state/recipe_id"][cubes], layout_id=f["state/layout_id"][cubes],
        recipes=header.recipes, layouts=header.layouts, recipe_digests=header.recipe_digests,
    )


def read_scan_header(path: Path) -> ScanHeader:
    """The file's :class:`ScanHeader` (no numbers: milliseconds even for a large file)."""
    try:
        with _open(path, "r") as f:
            return _header_of(f, path)
    except (OSError, KeyError) as exc:
        raise ScanFileError(f"cannot read {path}: {exc}") from exc


def read_scan_cubes(header: ScanHeader, cubes: slice, *, methods: Collection[str] | None = None, spread: bool = True) -> StoredScan:
    """The cube rows ``cubes`` (a slice of the file's cube axis) of the file ``header`` was read from, as a :class:`StoredScan` of those cubes.
    ``methods``: the stored reductions to read (None: all). ``spread`` False: ``std`` and ``n_nominal`` are not read (None). The file is open only
    for this read, so a scan's writer can write between two blocks. Raises :class:`ScanFileChanged` when the file no longer has ``header``'s axes."""
    try:
        with _open(header.path, "r") as f:
            return _cubes_of(f, header, cubes, methods, spread)
    except (OSError, KeyError) as exc:
        raise ScanFileError(f"cannot read {header.path}: {exc}") from exc


def read_scan(path: Path) -> StoredScan:
    """Read a whole scan file into memory (tests and tools; the app reads it block by block into the display view, `display_scan`)."""
    try:
        with _open(path, "r") as f:
            header = _header_of(f, path)
            return _cubes_of(f, header, slice(None), None, True)
    except (OSError, KeyError) as exc:
        raise ScanFileError(f"cannot read {path}: {exc}") from exc


@dataclass(frozen=True)
class ScanFileFacts:
    """What the Analysis tab's line and the Sensorgram's header say about a scan file (`read_file_facts`). ``error`` non-empty: the file
    exists but cannot be read, and only ``path`` and ``size_bytes`` are meaningful."""

    path: Path
    size_bytes: int
    cubes_saved: int = 0
    cubes: int = 0
    rois: int = 0
    wavelengths: int = 0
    schema_version: str = ""
    error: str = ""

    def line(self) -> str:
        """The Analysis tab's one line."""
        if self.error:
            return f"{self.path.name} cannot be read: {self.error}"
        return (f"{self.path.name}: {self.cubes_saved} of {self.cubes} cubes saved ({self.rois} ROIs, {self.wavelengths} wavelengths, "
                f"{self.size_bytes / 1e6:.0f} MB)")

    def needs_conversion(self) -> bool:
        """True for a readable file of an older schema: the next scan converts it (:meth:`ScanStore.prepare`)."""
        return not self.error and self.schema_version != SCHEMA_VERSION


def read_file_facts(path: Path) -> ScanFileFacts | None:
    """The facts of an existing scan file; None when there is no file. Opens it read-only and reads only the ``cell_hash`` table
    (8 bytes per cube and ROI), so it is cheap enough to call when a session is opened or a scan has finished. Call off the GUI thread
    (`scan_file_line.ScanFileLine`)."""
    path = Path(path)
    if not path.exists():
        return None
    try:
        with _open(path, "r") as f:
            _read_identity(f)
            done = int((f["state/cell_hash"][()] != 0).all(axis=1).sum())
            n_cube, n_roi = f["state/cell_hash"].shape
            n_wl = f["axes/wavelength_nm"].shape[0]
            schema = _text(f.attrs.get("schema_version", ""))
    except (OSError, KeyError, ScanFileError) as exc:
        return ScanFileFacts(path, _size_or_zero(path), error=str(exc))
    return ScanFileFacts(path, _size_or_zero(path), done, int(n_cube), int(n_roi), int(n_wl), schema)


def _size_or_zero(path: Path) -> int:
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0


def describe_file(path: Path) -> str | None:
    """One line about an existing scan file for the Analysis tab; None when there is no file (:func:`read_file_facts`)."""
    facts = read_file_facts(path)
    return None if facts is None else facts.line()


def stale_cell_matrix(stored: np.ndarray, current: np.ndarray) -> np.ndarray:
    """``bool [cube, roi]``: True where the stored cell differs from what the current inputs would give (never computed counts: its hash is 0).
    Both arguments are ``[cube, roi]`` uint64. Shapes that differ: everything is stale."""
    if stored.shape != current.shape:
        return np.ones(current.shape, dtype=bool)
    return stored != current


def stale_cube_positions(stored: np.ndarray, current: np.ndarray) -> list[int]:
    """Positions (rows) of the cubes where any cell differs from what the current inputs would give. Both ``[cube, roi]`` uint64."""
    return [int(p) for p in np.flatnonzero(stale_cell_matrix(stored, current).any(axis=1))]


@dataclass(frozen=True)
class _StaleIndex:
    """Lookups that make :class:`RoiStaleness` answers cost what is asked, not the setup's size. ``stale_by_roi`` holds only the ROIs with
    an out-of-date cell, one contiguous row each, so picking them is a copy of rows rather than a gather of columns. Building it transposes
    the cells (~90 ms at 2,921 cubes x 3,374 ROIs all out of date, ~5 ms with none), so it is built with the answer, where the check runs."""

    column: dict[int, int]  # ROI id -> its column in `RoiStaleness.cells`
    row_of_cube: dict[int, int]  # dataset cube -> its row in `RoiStaleness.cells`
    stale_row: dict[int, int]  # ROI id with any out-of-date cell -> its row in `stale_by_roi`
    stale_by_roi: np.ndarray  # bool [ROI with any out-of-date cell, cube]

    @classmethod
    def of(cls, cube_indices: tuple[int, ...], roi_ids: tuple[int, ...], cells: np.ndarray) -> _StaleIndex:
        stale_columns = np.flatnonzero(cells.any(axis=0))
        return cls(
            column={roi_id: k for k, roi_id in enumerate(roi_ids)},
            row_of_cube={cube: p for p, cube in enumerate(cube_indices)},
            stale_row={roi_ids[k]: n for n, k in enumerate(stale_columns)},
            stale_by_roi=np.ascontiguousarray(cells[:, stale_columns].T),
        )


@dataclass(frozen=True, eq=False)
class RoiStaleness:
    """Which ROIs' cells are not current, cube by cube (a display judges only the ROIs it shows). Plain data: it travels back
    from the check process, its lookups (`_StaleIndex`) with it. ``roi_ids`` are the ROIs of the current setup; empty when the whole file
    cannot be compared."""

    cube_indices: tuple[int, ...]  # the dataset cubes of the rows
    roi_ids: tuple[int, ...]  # the ROIs of the columns
    cells: np.ndarray  # bool [cube, roi]: the stored cell is not what the current inputs would give
    every_cube: frozenset[int]  # the answer for a ROI that is not among the columns (deleted since, or nothing can be compared)
    _index: _StaleIndex = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_index", _StaleIndex.of(self.cube_indices, self.roi_ids, self.cells))

    def cubes(self, roi_ids: Collection[int] | None = None) -> frozenset[int]:
        """The cubes where any of ``roi_ids`` (None: any ROI of the setup) is out of date. Time grows with the ROIs asked about, not with
        the setup's (`_StaleIndex`): displays ask once per line or per ROI shown."""
        if roi_ids is None:
            if not self.roi_ids:
                return self.every_cube
            rows = self.cells.any(axis=1)
            return frozenset(self.cube_indices[p] for p in np.flatnonzero(rows))
        wanted = {int(i) for i in roi_ids}
        index = self._index
        if not wanted <= index.column.keys():
            return self.every_cube
        picked = [index.stale_row[i] for i in wanted if i in index.stale_row]
        if not picked:
            return frozenset()
        rows = index.stale_by_roi[picked].any(axis=0)
        return frozenset(self.cube_indices[p] for p in np.flatnonzero(rows))

    def out_of_date_in(self, cube: int, roi_ids: Collection[int]) -> frozenset[int]:
        """Those of ``roi_ids`` whose own cell in ``cube`` is out of date: ``{i for i in roi_ids if cube in self.cubes((i,))}`` in one pass."""
        index = self._index
        row = index.row_of_cube.get(int(cube))
        stale_here = set() if row is None else {self.roi_ids[k] for k in np.flatnonzero(self.cells[row])}
        unknown_counts = int(cube) in self.every_cube  # a ROI not among the columns is out of date in every cube of `every_cube`
        return frozenset(i for i in (int(r) for r in roi_ids) if i in stale_here or (unknown_counts and i not in index.column))


def recipes_in_rows(recipe_id: np.ndarray) -> np.ndarray | None:
    """``bool [file cube row, recipe id]``: the recipes the cells of each cube row were computed with (id 0: never computed). None when the ids
    cannot be used this way (negative). A few kB instead of the ``int32 [cube, roi]`` ids, for the trip to the check process."""
    ids = np.asarray(recipe_id)
    if ids.ndim != 2 or (ids.size and int(ids.min()) < 0):
        return None
    if ids.shape[1] == 0:
        return np.zeros((ids.shape[0], 1), dtype=bool)
    # A row's lowest and highest id cover a row of one or two recipes (nearly always); only a row with ids in between is looked at whole.
    # Runs on the app's check thread: ~10 ms on 7.4 million cells, where marking every cell took ~330 ms with the interpreter lock held.
    low, high = ids.min(axis=1), ids.max(axis=1)
    rows = np.arange(ids.shape[0])
    present = np.zeros((ids.shape[0], int(high.max()) + 1), dtype=bool)
    present[rows, low] = True
    present[rows, high] = True
    for r in np.flatnonzero(high - low > 1):
        present[r, np.unique(ids[r])] = True
    return present


def cubes_to_hash(
    cube_indices: tuple[int, ...], recipes_in_row: np.ndarray | None, recipe_digests: dict[int, str], plan: ScanPlan,
) -> list[int] | None:
    """Positions in ``plan.jobs`` of the cubes that can hold a current cell; None: every cube (nothing known about the file's recipes).

    A cell computed with another recipe than the current one cannot be current: the recipe digest is the first input of every cell hash
    (`scan_fingerprint.cell_hashes`, under this formula and the previous one), so its stamp cannot equal the current hash. A cube whose stored
    cells all have another recipe (or none) is out of date in every cell, and the check need not hash it: after any change to a scan setting,
    or a new scan version, that is every cube (37 s -> ~5 s on the 7.4 million cells of the LbL session). A recipe whose digest is not known
    (an entry without its ``digest`` attribute) may be the current one: its cubes are hashed."""
    if recipes_in_row is None:
        return None
    current = recipe_digest(recipe_of(plan.settings)).hex()
    may_be_current = np.array([rid != 0 and recipe_digests.get(rid, "") in ("", current) for rid in range(recipes_in_row.shape[1])], dtype=bool)
    row_may = recipes_in_row[:, may_be_current].any(axis=1)
    file_row = {int(c): r for r, c in enumerate(cube_indices)}
    rows = [file_row.get(int(c)) for c in plan.cube_indices]
    return [p for p, r in enumerate(rows) if r is None or r >= len(row_may) or bool(row_may[r])]


def compare_staleness(
    stored: ScanHeader | StoredScan, plan: ScanPlan, hashes: np.ndarray, hashed: Collection[int] | None = None,
) -> tuple[frozenset[int], str, RoiStaleness]:
    """:func:`stale_cube_indices` and the same answer ROI by ROI. When only the ROI list differs, every cube has something to scan (the file
    must be made again), but a ROI whose stored cell under its number is what its current inputs give is current (same hash => same numbers;
    its number and place in the list are part of the hash).

    ``hashed``: the positions in ``plan.jobs`` whose rows of ``hashes`` were made (``cell_hashes(plan, cubes=hashed)``, from
    :func:`cubes_to_hash`); every cell of another row is out of date. None: every row was hashed."""
    everything = frozenset(int(c) for c in plan.cube_indices)
    nothing_to_compare = RoiStaleness((), (), np.zeros((0, 0), dtype=bool), everything)
    if _wl_keys(plan.wavelength_axis_nm) != _wl_keys(stored.wavelength_nm):
        reason = "the wavelengths changed"
    elif tuple(plan.dataset_cubes) != stored.cube_indices:
        reason = "the cubes changed"
    else:
        reason = ""
    roi_ids = tuple(int(i) for i in plan.roi_ids)
    same_rois = roi_ids == tuple(stored.roi_ids)
    if reason:
        return everything, reason if same_rois else "the ROIs changed (added, deleted or renumbered)", nothing_to_compare
    rows = [stored.cube_indices.index(int(c)) for c in plan.cube_indices]
    if same_rois:
        stored_hashes = stored.cell_hash[rows]
    else:
        column = {int(roi_id): k for k, roi_id in enumerate(stored.roi_ids)}
        stored_hashes = np.zeros(hashes.shape, dtype=np.uint64)  # a ROI the file does not know: never computed
        for k, roi_id in enumerate(roi_ids):
            if roi_id in column:
                stored_hashes[:, k] = stored.cell_hash[rows, column[roi_id]]
    stale = stale_cell_matrix(stored_hashes, hashes)
    if hashed is not None:
        unhashed = np.ones(len(plan.jobs), dtype=bool)
        unhashed[list(hashed)] = False
        if unhashed.any():
            stale[unhashed] = True
            stored_hashes = stored_hashes.copy()
            stored_hashes[unhashed] = 0  # (no old stamp to look for there: their recipe is not the current one)
    if same_rois and stale.any():
        stale &= ~stamped_by_previous_formula(stored_hashes, hashes, plan)  # an old stamp on unchanged inputs is current
    marks = RoiStaleness(tuple(int(c) for c in plan.cube_indices), roi_ids, stale, everything)
    if not same_rois:
        return everything, "the ROIs changed (added, deleted or renumbered)", marks
    return marks.cubes(), "", marks


def stale_cube_indices(stored: ScanHeader | StoredScan, plan: ScanPlan, hashes: np.ndarray) -> tuple[frozenset[int], str]:
    """Which cubes of ``plan`` hold results that are not current, as dataset cube indices, and why when the whole file is affected.

    ``hashes`` is ``scan_fingerprint.cell_hashes(plan)``. If the file's axes (ROI ids, wavelengths, cubes) differ from the plan's, every cube
    of the plan is stale and the second value says which axis changed; otherwise it is empty and only cubes with a differing or missing cell
    are returned. Pure comparison, milliseconds."""
    return compare_staleness(stored, plan, hashes)[:2]


_ROWS_PER_COPY = 16
_STATE_PATHS = ("state/cell_hash", "state/recipe_id", "state/layout_id")
_METADATA_GROUPS = ("metadata/recipes", "metadata/roi_layouts")


def _text(value) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)


def _float_paths(f: h5py.File) -> list[str]:
    """The arrays stored as :data:`STORED_FLOAT`."""
    return [f"processed/scan/value/{m}" for m in f["processed/scan/value"]] + ["processed/scan/std"]


def _array_paths(f: h5py.File) -> list[str]:
    """The large per-cube datasets of a scan file: the ones stored with :data:`_COMPRESSION`."""
    return _float_paths(f) + ["processed/scan/n_valid", "processed/scan/n_nominal", "processed/scan/n_masked", "axes/acquired_at_unix_ms"]


def _in_current_layout(f: h5py.File) -> bool:
    """True when ``f`` is stored as this version writes it: float32 floats, every big array compressed and shuffled, free space persisted."""
    try:
        persisted = bool(f.id.get_create_plist().get_file_space_strategy()[1])
    except (AttributeError, RuntimeError, ValueError):  # an HDF5 that cannot tell: treat as the old layout (converting is always safe)
        persisted = False
    if not persisted:
        return False
    for path in _array_paths(f):
        ds = f[path]
        if ds.compression != _COMPRESSION["compression"] or ds.compression_opts != _COMPRESSION["compression_opts"] or not ds.shuffle:
            return False
    return all(f[path].dtype == STORED_FLOAT for path in _float_paths(f))


def _copy_scan_content(old: h5py.File, new: h5py.File, step: Callable[[int], None] | None = None) -> None:
    """Everything an ``old`` scan file holds into the empty skeleton ``new`` (same axes): attributes, arrays (floats rounded to the stored type
    of ``new``), state and metadata. ``new`` keeps its own layout attributes and records which version it was converted from. ``step(rows)``
    is called after each block of rows copied (progress and Cancel of a conversion)."""
    for key, value in old.attrs.items():
        if key not in _IDENTITY_ATTRS:
            new.attrs[key] = value
    new.attrs["converted_from_schema_version"] = _text(old.attrs.get("schema_version", "unknown"))
    new.attrs["converted_at_utc"] = _utc_now()
    for path in _array_paths(old) + list(_STATE_PATHS):
        source, target = old[path], new[path]
        if source.ndim == 0 or source.shape[0] == 0:
            continue
        for start in range(0, source.shape[0], _ROWS_PER_COPY):
            target[start:start + _ROWS_PER_COPY] = source[start:start + _ROWS_PER_COPY]
            if step is not None:
                step(min(_ROWS_PER_COPY, source.shape[0] - start))
    for group in _METADATA_GROUPS:
        for name in old[group]:
            old.copy(f"{group}/{name}", new[group], name=name)


def _same_scan_content(old: h5py.File, new: h5py.File, step: Callable[[int], None] | None = None) -> bool:
    """True when ``new`` holds exactly what ``old`` holds: every array (NaN equal to NaN; a float array of ``old`` as its rounding to the stored
    type of ``new``, the only change a conversion may make), the state, the metadata entries and their attributes, and every attribute but the
    layout ones (:data:`_IDENTITY_ATTRS`, and the conversion record). ``step(rows)`` as in :func:`_copy_scan_content`."""
    floats = set(_float_paths(old))
    for path in _array_paths(old) + list(_STATE_PATHS):
        source, target = old[path], new[path]
        rounded = path in floats and source.dtype.kind == "f" and target.dtype == STORED_FLOAT
        if source.shape != target.shape or (source.dtype != target.dtype and not rounded):
            return False
        if source.ndim == 0 or source.shape[0] == 0:
            continue
        for start in range(0, source.shape[0], _ROWS_PER_COPY):
            expected = source[start:start + _ROWS_PER_COPY]
            if rounded:
                expected = expected.astype(target.dtype)
            if not np.array_equal(expected, target[start:start + _ROWS_PER_COPY], equal_nan=source.dtype.kind == "f"):
                return False
            if step is not None:
                step(min(_ROWS_PER_COPY, source.shape[0] - start))
    for group in _METADATA_GROUPS:
        if set(old[group]) != set(new[group]):
            return False
        for name in old[group]:
            a, b = old[f"{group}/{name}"], new[f"{group}/{name}"]
            if a[()] != b[()] or dict(a.attrs) != dict(b.attrs):
                return False
    layout = set(_IDENTITY_ATTRS) | {"converted_from_schema_version", "converted_at_utc"}
    return ({k: _plain(v) for k, v in old.attrs.items() if k not in layout}
            == {k: _plain(v) for k, v in new.attrs.items() if k not in layout})


def _plain(value):
    return value.tolist() if isinstance(value, np.ndarray) else value


class ScanStore:
    """The scan file of one session. ``prepare`` once per run, then ``write_cube`` per finished cube."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._cube_row: dict[int, int] = {}
        self._recipe_id = 0
        self._layout_ids: dict[str, int] = {}
        self.replaced = False  # the last `prepare` moved an existing file to the backup and made a new one
        self.carried_cells = 0  # cells that `prepare` took over into the new file

    # -- preparing a run -------------------------------------------------------------------------------------------------------

    def prepare(
        self, plan: ScanPlan, *, dataset_label: str = "", hashes: np.ndarray | None = None,
        progress: Callable[[float, str], None] | None = None, cancelled: Callable[[], bool] | None = None,
    ) -> np.ndarray:
        """Make the file ready for a run of ``plan`` and return the cell hashes it holds for the plan's cubes (``uint64 [cube, roi]``, 0 =
        never computed). Creates the file (or replaces an incompatible one, see the module docstring) and records the plan's recipe and ROI
        layouts. Call on the task thread, never while another writer has the file open. ``hashes`` (``cell_hashes(plan)``): lets cells of
        ROIs that were renumbered, or of a file with another ROI list, be carried over (`scan_carry`); without it nothing is carried.
        ``progress`` / ``cancelled``: only the one-time conversion of an older file reports and checks them (it takes ~30 s for 600 MB);
        a Cancel there raises :class:`~..progress.Cancelled` with the original file untouched."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.replaced, self.carried_cells = False, 0
        with scan_file_access(self.path):  # the whole preparation: no reader sees the file half replaced
            return self._prepare(plan, dataset_label, hashes, progress, cancelled)

    def _prepare(
        self, plan: ScanPlan, dataset_label: str, hashes: np.ndarray | None,
        progress: Callable[[float, str], None] | None, cancelled: Callable[[], bool] | None,
    ) -> np.ndarray:
        if self.path.exists():
            compatible = self._compatible(plan)
            if hashes is not None:
                self._carry_over(plan, dataset_label, hashes, only_if_rows_moved=compatible)
            if not compatible and not self.replaced:
                backup = self.path.with_name(BACKUP_NAME)
                os.replace(self.path, backup)
                self.replaced = True
                logger.warning("scan file does not fit this dataset or session any more; the old one is kept as %s", backup.name)
        if not self.path.exists():
            self._create(plan, dataset_label)
        elif self._needs_conversion():
            self._convert_to_current_layout(plan, dataset_label, progress, cancelled)
        self._cube_row = {int(c): i for i, c in enumerate(plan.dataset_cubes)}
        recipe = recipe_of(plan.settings)
        recipe_text, recipe_hex = recipe_json(recipe), recipe_digest(recipe).hex()
        layouts: dict[str, str] = {}
        for job in plan.jobs:  # most plans share one ROI set between all their cubes: describe each distinct layout once (314 x 1 ms before)
            if job.rois.key not in layouts:
                layouts[job.rois.key] = layout_json(job.rois)
        rows = [self._cube_row[int(c)] for c in plan.cube_indices]
        with _open(self.path, "r") as f:  # read-only first: a run with nothing to do must not touch the file
            self._recipe_id = self._find(f["metadata/recipes"], "digest", recipe_hex)
            self._layout_ids = {key: self._find(f["metadata/roi_layouts"], "key", key) for key in layouts}
            stored = f["state/cell_hash"][()][rows]
        if self._recipe_id is None or any(v is None for v in self._layout_ids.values()):
            with _open(self.path, "r+") as f:
                if self._recipe_id is None:
                    self._recipe_id = self._add(f["metadata/recipes"], recipe_text, "digest", recipe_hex)
                for key, rid in self._layout_ids.items():
                    if rid is None:
                        self._layout_ids[key] = self._add(f["metadata/roi_layouts"], layouts[key], "key", key)
        return stored

    def _compatible(self, plan: ScanPlan) -> bool:
        try:
            with _open(self.path, "r") as f:
                return self._same_frames(f, plan) and tuple(int(r) for r in f["axes/roi_id"][()]) == tuple(plan.roi_ids)
        except (OSError, KeyError, ScanFileError) as exc:
            logger.warning("existing scan file cannot be used: %s", exc)
            return False

    @staticmethod
    def _same_frames(f: h5py.File, plan: ScanPlan) -> bool:
        """Everything but the ROI list fits: schema, cubes, wavelengths, reduction methods."""
        _read_identity(f)
        return (
            tuple(int(c) for c in f["axes/cube_index"][()]) == tuple(plan.dataset_cubes)
            and _wl_keys(f["axes/wavelength_nm"][()]) == _wl_keys(plan.wavelength_axis_nm)
            and set(f["processed/scan/value"]) == set(plan.settings.methods)
            and "n_masked" in f["processed/scan"]
        )

    def history(self, plan: ScanPlan) -> tuple[np.ndarray, list[str]] | None:
        """What the existing file holds before :meth:`prepare` touches it, as far as a scan of selected ROIs needs it (``scan_neighbours``):
        ``bool [cube of plan, roi of plan]``, the cells that have numbers under their ROI number, and every ROI layout (JSON) it recorded.
        None: no file, or one whose axes other than the ROI list do not fit."""
        try:
            with _open(self.path, "r") as f:
                if not self._same_frames(f, plan):
                    return None
                file_row = {int(c): i for i, c in enumerate(plan.dataset_cubes)}
                stored = f["state/cell_hash"][()][[file_row[int(c)] for c in plan.cube_indices]]
                column = {int(roi_id): k for k, roi_id in enumerate(f["axes/roi_id"][()])}
                layouts = [_text(f["metadata/roi_layouts"][name][()]) for name in f["metadata/roi_layouts"]]
        except (OSError, KeyError, ScanFileError) as exc:
            if self.path.exists():
                logger.warning("could not read what the scan file holds (%s)", exc)
            return None
        had = np.zeros((len(plan.jobs), len(plan.roi_ids)), dtype=bool)
        for k, roi_id in enumerate(plan.roi_ids):
            if int(roi_id) in column:
                had[:, k] = stored[:, column[int(roi_id)]] != 0
        return had, layouts

    # -- the ROI list changed ----------------------------------------------------------------------------------------------------

    def _carry_over(self, plan: ScanPlan, dataset_label: str, hashes: np.ndarray, *, only_if_rows_moved: bool) -> None:
        """Replace the file by one on the plan's ROI axis holding every cell `scan_carry` can prove current, the old one kept as the backup.
        ``only_if_rows_moved`` (the ROI ids are the same): act only when a cell is found under another ROI's row, i.e. the ids were
        reassigned. Anything that goes wrong leaves the existing file untouched."""
        tmp = self.path.with_name(self.path.name + ".carry.tmp")
        try:
            with _open(self.path, "r") as old:
                if not self._same_frames(old, plan):
                    return
                file_row = {int(c): i for i, c in enumerate(plan.dataset_cubes)}
                rows = np.asarray([file_row[int(c)] for c in plan.cube_indices], dtype=np.intp)
                old_ids = [int(r) for r in old["axes/roi_id"][()]]
                old_hash = old["state/cell_hash"][()][rows]
                if only_if_rows_moved and not ((old_hash != 0) & (old_hash != hashes)).any():
                    return  # nothing differs: no ROI can sit in another row (the usual case, and it costs one comparison)
                new_layouts = {job.rois.key: job.rois for job in plan.jobs}
                new_texts = [(key, layout_json(rs)) for key, rs in new_layouts.items()]
                old_texts = [_text(old["metadata/roi_layouts"][name][()]) for name in old["metadata/roi_layouts"]]
                candidates = candidate_rows(plan, new_texts, old_ids, old_texts)
                if only_if_rows_moved and all(not found or found[0] == k for k, found in enumerate(candidates)):
                    return  # every ROI that has a stored shape has it in its own row
                carry = find_carry(plan, hashes, old_ids, old_hash, candidates)
                if not carry.cells or (only_if_rows_moved and not carry.rows_moved):
                    return
                self._write_skeleton(plan, dataset_label, tmp)
                with h5py.File(tmp, "r+") as new:
                    self._copy_carried(old, new, plan, rows, hashes, carry, new_texts)
            backup = self.path.with_name(BACKUP_NAME)
            os.replace(self.path, backup)
            os.replace(tmp, self.path)
        except (OSError, KeyError, ValueError, ScanFileError) as exc:
            logger.warning("could not take over the unchanged results of the old scan file (%s)", exc, exc_info=True)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return
        self.replaced, self.carried_cells = True, carry.cells
        logger.info("the ROI list changed: %d unchanged cells taken over; the old scan file is kept as %s", carry.cells, BACKUP_NAME)

    def _copy_carried(self, old: h5py.File, new: h5py.File, plan: ScanPlan, rows: np.ndarray, hashes: np.ndarray, carry: Carry, new_texts) -> None:
        """The carried cells of ``old`` into the empty file ``new``, one cube at a time; their hashes are the current ones."""
        for group in _METADATA_GROUPS:
            for name in old[group]:
                old.copy(f"{group}/{name}", new[group], name=name)
        layout_ids: dict[str, int] = {}
        for key, text in new_texts:
            found = self._find(new["metadata/roi_layouts"], "key", key)
            layout_ids[key] = found if found is not None else self._add(new["metadata/roi_layouts"], text, "key", key)
        paths = [path for path in _array_paths(old) if path != "axes/acquired_at_unix_ms"]
        for p in np.flatnonzero(carry.carried.any(axis=1)):
            row, here = int(rows[p]), np.flatnonzero(carry.carried[p])
            source = carry.source_row[p, here]
            for path in [*paths, "state/recipe_id"]:
                values = new[path][row]
                values[here] = old[path][row][source]
                new[path][row] = values
            stamps = new["state/cell_hash"][row]
            stamps[here] = hashes[p, here]
            new["state/cell_hash"][row] = stamps
            new["axes/acquired_at_unix_ms"][row] = old["axes/acquired_at_unix_ms"][row]
            new["state/layout_id"][row] = layout_ids[plan.jobs[p].rois.key]

    @staticmethod
    def _find(group: h5py.Group, attr: str, value: str) -> int | None:
        for name in group:
            if group[name].attrs.get(attr) == value:
                return int(name)
        return None

    @staticmethod
    def _add(group: h5py.Group, text: str, attr: str, value: str) -> int:
        """Store ``text`` as the next numbered entry (readable JSON) and return its id."""
        new_id = max((int(name) for name in group), default=0) + 1
        entry = group.create_dataset(str(new_id), data=text, dtype=_STRING)
        entry.attrs[attr] = value
        entry.attrs["added_at_utc"] = _utc_now()
        return new_id

    def _create(self, plan: ScanPlan, dataset_label: str) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        self._write_skeleton(plan, dataset_label, tmp)
        os.replace(tmp, self.path)

    @staticmethod
    def _write_skeleton(plan: ScanPlan, dataset_label: str, tmp: Path) -> None:
        """A new, empty scan file (every cell "never computed") at ``tmp``."""
        n_cube, n_roi, n_wl = len(plan.dataset_cubes), len(plan.roi_ids), len(plan.wavelength_axis_nm)
        shape = (n_cube, n_roi, n_wl, 2)
        chunks = (1, n_roi, n_wl, 2)  # one cube per chunk: the unit that is written
        if tmp.exists():
            tmp.unlink()
        now = _utc_now()
        with h5py.File(tmp, "w", **_FILE_SPACE) as f:
            f.attrs.update({
                "schema_name": SCHEMA_NAME, "schema_version": SCHEMA_VERSION, "schema_major": SCHEMA_MAJOR, "schema_minor": SCHEMA_MINOR,
                "format_name": FORMAT_NAME, "format_version": FORMAT_VERSION, "app_name": APP_NAME, "app_version": APP_VERSION,
                "created_by": f"{APP_NAME} analysis scan", "created_at_utc": now, "started_at_utc": now,
                "dataset": dataset_label, "dims": ",".join(DIM_LABELS), "side_labels": json.dumps(list(SIDE_LABELS)),
                "methods": json.dumps(list(plan.settings.methods)),
            })
            axes = f.create_group("axes")
            scales = [
                axes.create_dataset("cube_index", data=np.asarray(plan.dataset_cubes, dtype=np.int32)),
                axes.create_dataset("roi_id", data=np.asarray(plan.roi_ids, dtype=np.int32)),
                axes.create_dataset("wavelength_nm", data=np.asarray(plan.wavelength_axis_nm, dtype=np.float64)),
                axes.create_dataset("side", data=np.asarray(SIDE_LABELS, dtype=object), dtype=_STRING),
            ]
            for scale, name in zip(scales, DIM_LABELS):
                scale.make_scale(name)
            axes.create_dataset("acquired_at_unix_ms", shape=(n_cube, n_wl), dtype=np.int64, fillvalue=0, chunks=(1, n_wl), **_COMPRESSION)
            scan = f.create_group("processed/scan")

            def array(group: h5py.Group, name: str, dtype, fill) -> None:
                ds = group.create_dataset(name, shape=shape, dtype=dtype, fillvalue=fill, chunks=chunks, **_COMPRESSION)  # see "Storage" in the module docstring
                for i, (scale, label) in enumerate(zip(scales, DIM_LABELS)):
                    ds.dims[i].attach_scale(scale)
                    ds.dims[i].label = label

            values = scan.create_group("value")
            for method in plan.settings.methods:
                array(values, method, STORED_FLOAT, np.nan)
            array(scan, "std", STORED_FLOAT, np.nan)
            array(scan, "n_valid", np.uint32, 0)
            array(scan, "n_nominal", np.uint32, 0)
            array(scan, "n_masked", np.uint32, 0)
            f.create_group("metadata/recipes")
            f.create_group("metadata/roi_layouts")
            state = f.create_group("state")
            state.create_dataset("cell_hash", shape=(n_cube, n_roi), dtype=np.uint64, fillvalue=0, chunks=(1, n_roi))
            state.create_dataset("recipe_id", shape=(n_cube, n_roi), dtype=np.int32, fillvalue=0, chunks=(1, n_roi))
            state.create_dataset("layout_id", shape=(n_cube,), dtype=np.int32, fillvalue=0)

    # -- a file of an older layout -----------------------------------------------------------------------------------------

    def _needs_conversion(self) -> bool:
        try:
            with _open(self.path, "r") as f:
                return not _in_current_layout(f)
        except (OSError, KeyError):
            return False  # unreadable: the other checks of `prepare` have already dealt with it

    def _convert_to_current_layout(
        self, plan: ScanPlan, dataset_label: str, progress: Callable[[float, str], None] | None = None, cancelled: Callable[[], bool] | None = None,
    ) -> None:
        """Replace a file of an older layout (plain float64, or gzip without persisted free space) by one in the current layout with the same
        content, floats rounded to :data:`STORED_FLOAT`. The copy is compared array for array before it is swapped in; on any problem (a reader
        holds the file open, the disk is full, a difference) the original stays as it is and the run goes on with it. Cell hashes are kept: a new
        scan of the same inputs stores the same float32 numbers, so "same hash => same numbers" holds.

        ``progress(fraction, CONVERTING_TEXT)`` after each block of rows, copy then compare (:data:`_COPY_SHARE` of the time is the copy);
        ``cancelled`` is checked there too: a Cancel removes the copy, keeps the original and raises :class:`Cancelled`."""
        tmp = self.path.with_name(self.path.name + ".convert.tmp")
        started = time.perf_counter()
        old_size = self.path.stat().st_size
        swapped = False
        try:
            self._write_skeleton(plan, dataset_label, tmp)
            with _open(self.path, "r") as old, h5py.File(tmp, "r+") as new:
                rows = sum(old[p].shape[0] for p in _array_paths(old) + list(_STATE_PATHS) if old[p].ndim and old[p].shape[0])
                done = {"copy": 0, "compare": 0}

                def stepper(stage: str, base: float, share: float) -> Callable[[int], None]:
                    def step(n_rows: int) -> None:
                        done[stage] += n_rows
                        if cancelled is not None and cancelled():
                            raise Cancelled()
                        if progress is not None:
                            progress(base + share * done[stage] / max(rows, 1), CONVERTING_TEXT)
                    return step

                if progress is not None:
                    progress(0.0, CONVERTING_TEXT)
                _copy_scan_content(old, new, stepper("copy", 0.0, _COPY_SHARE))
                copied = time.perf_counter()
                same = _same_scan_content(old, new, stepper("compare", _COPY_SHARE, 1.0 - _COPY_SHARE))
            if not same:
                raise ScanFileError("the converted copy differs from the original")
            os.replace(tmp, self.path)
            swapped = True
        except Cancelled:
            logger.info("conversion of the scan file stopped; it stays as it is")
            raise
        except (OSError, KeyError, ScanFileError) as exc:
            logger.warning("could not convert the scan file to the current layout (%s); it stays as it is", exc)
            return
        finally:
            if not swapped:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        finished = time.perf_counter()
        log_event(logger, "scan.file_converted", logging.INFO, schema_version=SCHEMA_VERSION, old_mb=round(old_size / 1e6, 1),
                  new_mb=round(self.path.stat().st_size / 1e6, 1), convert_s=round(finished - started, 1),
                  copy_s=round(copied - started, 1), compare_s=round(finished - copied, 1))

    def bytes_to_add(self, plan: ScanPlan) -> int:
        """At most the bytes the file grows by when the cubes of ``plan`` are written (`scan_disk_space.growth_bound_bytes`). Call after
        :meth:`prepare`, never while a writer has the file open."""
        with scan_file_access(self.path):
            return growth_bound_bytes(self.path, [self._cube_row[int(c)] for c in plan.cube_indices])

    # -- writing ---------------------------------------------------------------------------------------------------------------

    def restamp(self, plan: ScanPlan, cells: np.ndarray, hashes: np.ndarray) -> int:
        """Give the cells flagged in ``cells`` (``bool [cube of plan, roi]``) the hashes ``hashes`` (``uint64``, the same shape), leaving their numbers
        alone: for cells whose inputs are known to be unchanged but whose stamp was made with an earlier hash formula
        (`scan_fingerprint.stamped_by_previous_formula`). Only the hash dataset is written. A torn write could at worst leave a wrong hash, which reads as
        "out of date" and is scanned again: never a wrong number shown as current. Returns the number of cells."""
        positions = [int(p) for p in np.flatnonzero(cells.any(axis=1))]
        if not positions:
            return 0
        entries = sorted((self._cube_row[int(plan.cube_indices[p])], p) for p in positions)
        with _open(self.path, "r+") as f:
            dataset = f["state/cell_hash"]
            start = 0
            while start < len(entries):
                stop = start + 1
                while stop < len(entries) and entries[stop][0] == entries[stop - 1][0] + 1:
                    stop += 1
                lo, hi = entries[start][0], entries[stop - 1][0] + 1
                slab = dataset[lo:hi]
                for row, p in entries[start:stop]:
                    slab[row - lo, cells[p]] = hashes[p][cells[p]]
                dataset[lo:hi] = slab
                start = stop
            f.flush()
        return int(cells.sum())

    def write_cube(self, plan: ScanPlan, numbers: CubeNumbers, cell_hash_row: np.ndarray) -> None:
        """Write one finished cube (``numbers.cube_pos`` in ``plan``) in the crash-safe order of the module docstring."""
        self.write_batch(plan, [(numbers, None, cell_hash_row)])

    def write_cells(self, plan: ScanPlan, numbers: CubeNumbers, roi_rows, cell_hash_row: np.ndarray) -> None:
        """Write only the ROI rows ``roi_rows`` (positions on the ROI axis) of one finished cube, in the crash-safe order of the module docstring.
        ``numbers`` holds those rows (``scan_arrays.cube_numbers``); ``cell_hash_row`` is the whole row of hashes of the cube,
        of which only ``roi_rows`` are written. Every other ROI row of the cube stays exactly as it is in the file."""
        self.write_batch(plan, [(numbers, roi_rows, cell_hash_row)])

    def write_batch(self, plan: ScanPlan, items) -> None:
        """Write several finished cubes with one opening of the file. ``items``: ``(numbers, roi_rows, cell_hash_row)`` per cube (``numbers`` a
        :class:`~.scan_arrays.CubeNumbers`), ``roi_rows`` None for a whole cube (see :meth:`write_cube`) or the ROI rows to refresh (see :meth:`write_cells`). The crash-safe order holds for
        the whole batch: first the hashes of everything about to be replaced are set to 0 for **all** its cubes, then the values of all of
        them are written, then the real hashes; a crash leaves every cube of the batch complete or marked "never computed" (a cube is never
        half of each). Opening the file is 45 % of the cost of writing one cube (7.8 of 17 ms measured), so batches are cheaper."""
        batch = []
        numbers_of: dict[int, CubeNumbers] = {}  # cube position -> its numbers
        for numbers, roi_rows, cell_hash_row in items:
            cube_pos = int(numbers.cube_pos)
            idx = None if roi_rows is None else np.asarray(tuple(roi_rows), dtype=np.intp)
            batch.append((cube_pos, self._cube_row[int(plan.cube_indices[cube_pos])], idx, np.asarray(cell_hash_row, dtype=np.uint64)))
            numbers_of[cube_pos] = numbers
        if not batch:
            return
        if len({row for _, row, _, _ in batch}) != len(batch):
            raise ValueError("a cube appears twice in one batch")

        # One read-patch-write per dataset and per run of neighbouring cubes (the results of a task are four neighbours), not twenty small h5py calls per
        # cube (4.5 s of writer time for 314 cubes in the app). Only rows that are in the batch are ever rewritten, never the gaps between
        # runs: those cubes are current and a torn write must not be able to reach them.
        batch.sort(key=lambda item: item[1])
        runs: list[tuple[int, int]] = []  # [first, stop) positions in ``batch`` whose file rows are consecutive
        first = 0
        for k in range(1, len(batch) + 1):
            if k == len(batch) or batch[k][1] != batch[k - 1][1] + 1:
                runs.append((first, k))
                first = k

        def patch(dataset: h5py.Dataset, fresh_of) -> None:
            """Replace the batch's rows in ``dataset``: the whole cube, or only the ROI rows of ``idx`` (``fresh_of(cube_pos)`` gives the new numbers)."""
            for a, b in runs:
                lo, hi = batch[a][1], batch[b - 1][1] + 1
                slab = dataset[lo:hi]  # a copy
                for cube_pos, row, idx, _ in batch[a:b]:
                    fresh = fresh_of(cube_pos)
                    if idx is None:
                        slab[row - lo] = fresh
                    else:
                        slab[row - lo, idx] = fresh[idx]
                dataset[lo:hi] = slab

        with _open(self.path, "r+") as f:
            state, scan = f["state"], f["processed/scan"]
            hashes = {}  # row -> the hashes of the cube as they stand while its values are being written
            for a, b in runs:
                lo, hi = batch[a][1], batch[b - 1][1] + 1
                block = state["cell_hash"][lo:hi]  # h5py hands over a copy
                for _, row, idx, _ in batch[a:b]:
                    if idx is None:
                        block[row - lo] = 0
                    else:
                        block[row - lo, idx] = 0
                    hashes[row] = block[row - lo].copy()
                state["cell_hash"][lo:hi] = block  # first: the old hash must not sit on values that are being replaced
            f.flush()
            for method in plan.settings.methods:
                patch(scan["value"][method], lambda cube_pos, method=method: numbers_of[cube_pos].values[method])
            patch(scan["std"], lambda cube_pos: numbers_of[cube_pos].std)
            patch(scan["n_valid"], lambda cube_pos: numbers_of[cube_pos].n_valid)
            patch(scan["n_nominal"], lambda cube_pos: numbers_of[cube_pos].n_nominal)
            patch(scan["n_masked"], lambda cube_pos: numbers_of[cube_pos].n_masked)
            if plan.acquired_at_unix_ms is not None:
                for a, b in runs:
                    lo, hi = batch[a][1], batch[b - 1][1] + 1
                    f["axes/acquired_at_unix_ms"][lo:hi] = np.stack([plan.acquired_at_unix_ms[cube_pos] for cube_pos, _, _, _ in batch[a:b]])
            f.flush()
            for a, b in runs:
                lo, hi = batch[a][1], batch[b - 1][1] + 1
                recipe = state["recipe_id"][lo:hi]
                final = np.stack([hashes[row] for _, row, _, _ in batch[a:b]])
                for k, (_cube_pos, _row, idx, new_hashes) in enumerate(batch[a:b]):
                    if idx is None:
                        recipe[k] = self._recipe_id
                        final[k] = new_hashes
                    else:
                        recipe[k, idx] = self._recipe_id
                        final[k, idx] = new_hashes[idx]
                state["recipe_id"][lo:hi] = recipe
                state["layout_id"][lo:hi] = [self._layout_ids[plan.jobs[cube_pos].rois.key] for cube_pos, _, _, _ in batch[a:b]]
                state["cell_hash"][lo:hi] = final  # last: from here these cells count as computed
            f.flush()


class ScanWriter:
    """Writes finished cubes to the scan file on a thread of its own.

    Why: the thread that collects results from the worker processes used to write each cube itself, and ``scan_cubes`` hands the pool new work
    only when its consumer comes back, so every write (17 ms idle, ~50 ms with the workers busy) left the workers waiting; in the 63-cube
    one-ROI refresh of the test export the writes were 3.2 s of 12.5 s. Now the collector only ``submit``s (a queue put) and carries on; the
    writer takes whatever is waiting, up to ``MAX_BATCH`` cubes, and writes it with one opening of the file (:meth:`ScanStore.write_batch`).

    **Memory.** Each cube comes with its own numbers (:class:`~.scan_arrays.CubeNumbers`), which the writer drops once they are on disk, so a
    run holds only the cubes on their way to the file, not the whole run. At most ``MAX_QUEUED`` cubes wait: when the disk falls that far behind,
    ``submit`` waits for room, so the memory stays bounded whatever the number of cubes and ROIs (one cube of 3,754 ROIs x 26 wavelengths is
    ~5.5 MB, so ~180 MB at most).

    Rules: the numbers handed to ``submit`` must be complete and are not touched again; ``finish`` waits until
    everything submitted is on disk, also after a Cancel (finished cubes stay saved); an error of the writer (a disk that is full) is raised by
    the next ``submit`` or by ``finish``, in the collector's thread, and stops the writer. One writer per file at a time.
    """

    MAX_BATCH = 16
    MAX_QUEUED = 32
    """Cubes that may wait for the writer. A memory bound only: the writer keeps up in normal runs (~0.1 s per cube against ~0.5 s per cube
    arriving), so the collector waits here only when the disk stalls."""

    def __init__(self, store: ScanStore, plan: ScanPlan) -> None:
        self._store, self._plan = store, plan
        self._queue: queue.Queue = queue.Queue(maxsize=self.MAX_QUEUED)
        self._error: BaseException | None = None
        self.busy_seconds = 0.0  # time spent inside the file, summed over the batches
        self.batches = 0
        self.cubes = 0
        self._thread = threading.Thread(target=self._run, name="analysis-scan-writer", daemon=True)
        self._thread.start()

    @property
    def error(self) -> BaseException | None:
        return self._error

    def submit(self, numbers: CubeNumbers, roi_rows, cell_hash_row: np.ndarray) -> None:
        """Queue a finished cube (``roi_rows`` None = the whole cube). Returns at once unless ``MAX_QUEUED`` cubes are already waiting, then
        when there is room; raises the writer's error if it has failed."""
        self._put((numbers, None if roi_rows is None else tuple(roi_rows), cell_hash_row))

    def finish(self) -> None:
        """Wait until everything submitted is written and the thread has ended; raise the writer's error, if it had one."""
        try:
            self._put(None)
        finally:
            self._thread.join()
        if self._error is not None:
            raise self._error

    def _put(self, item) -> None:
        """Put ``item`` in the queue, waiting for room; a writer that failed takes nothing more, so its error is raised instead of waiting forever."""
        while True:
            if self._error is not None:
                raise self._error
            try:
                self._queue.put(item, timeout=0.2)
                return
            except queue.Full:
                continue

    def _run(self) -> None:
        stop = False
        while not stop:
            item = self._queue.get()
            if item is None:
                return
            batch = [item]
            while len(batch) < self.MAX_BATCH:
                try:
                    more = self._queue.get_nowait()
                except queue.Empty:
                    break
                if more is None:  # write this batch, then stop
                    stop = True
                    break
                batch.append(more)
            started = time.perf_counter()
            try:
                self._store.write_batch(self._plan, batch)
            except BaseException as exc:  # noqa: BLE001 - handed to the collector's thread, which decides what to do
                self._error = exc
                return
            self.busy_seconds += time.perf_counter() - started
            self.batches += 1
            self.cubes += len(batch)
