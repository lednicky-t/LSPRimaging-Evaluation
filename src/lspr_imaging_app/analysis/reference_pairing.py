"""Which reference numbers go with which sample (phase 1.2b of ``docs/roi_shapes_and_linking_plan_2026-11-18.md``). Pure, no Qt.

The scan stores, per ROI row, two columns: ``SAMPLE`` = the ROI's own region and ``REFERENCE`` = its built-in reference (the ring; empty for a
reference ROI, which is one region). Which reference a *sample* is measured against is decided **here, afterwards, on the stored numbers**
(``domain/roi_links.py`` has the rules), so linking and unlinking never need a rescan:

1. the sample's **linked** reference ROIs, when it has any: one linked reference is its stored region as it is; several are **pooled by pixel**,
   the mean, standard deviation and pixel count you would get if their pixels were one region, computed from each region's stored mean,
   standard deviation and count (no image is read);
2. else its **built-in** reference, the stored ring column, untouched;
3. else **no reference**: its stored reference column is empty already (no ring), so every reader leaves the cell out and nothing is filled in.

:func:`pair_scan` returns the scan as the display should see it: the same :class:`~.scan_store.StoredScan` shape (``[cube, roi, wavelength, side]``),
**one row per sample ROI**, with the ``REFERENCE`` column replaced by the sample's effective reference. A reference ROI is not an analysis
unit, so it has no row. Every reader that takes ``mean[..., SAMPLE]`` over ``mean[..., REFERENCE]`` then needs no change. A session with no
reference ROI and no link is handed back **as the same object**, with nothing copied.

Only the ``mean`` of several pooled references is exact from stored numbers, and ``mean`` is the only reduction the app scans; any other stored
method has its reference side left empty for a sample with two or more linked references (a median cannot be pooled from medians).

The raw scan file is never changed. Everything here reads the arrays and returns new ones.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import numpy as np

from ..domain.roi_links import SOURCE_LINKED, SOURCE_NONE, is_reference, reference_source
from ..domain.roi_model import AreaRoi

if TYPE_CHECKING:  # a type only: importing it would load h5py where this pure module is used
    from .scan_store import StoredScan

SAMPLE, REFERENCE = 0, 1
POOLED_METHOD = "mean"  # the one reduction whose pooled value follows from stored mean / SD / count


@dataclass(frozen=True)
class PairedScan:
    """The display's view of a scan: ``stored`` (one row per sample ROI, reference side = the effective reference) plus, per sample ROI id, where
    its reference came from (``domain.roi_links`` ``SOURCE_*``) and, for a sample whose reference is missing, why (a line for the status bar)."""

    stored: StoredScan
    sources: dict[int, str]
    problems: dict[int, str] = field(default_factory=dict)


def _reference_note(source: str) -> str:
    return "No reference: the ROI has no ring and no linked reference ROI." if source == SOURCE_NONE else ""


RENUMBERED_NOTE = (
    "This ROI's number changed since the scan (ROIs were deleted or renumbered): the numbers stored under that number belong to another ROI. "
    "Press Update (Analysis tab) to carry the right ones over."
)
RENUMBERED_REFERENCE_NOTE = (
    "A linked reference ROI changed its number since the scan (ROIs were deleted or renumbered), so the stored reference is another ROI's. "
    "Press Update (Analysis tab)."
)


def pair_scan(stored: StoredScan, rois: Sequence[AreaRoi], changed_identity: Collection[int] = ()) -> PairedScan:
    """The scan with each sample's reference side replaced by its effective reference (see the module docstring). ``rois`` are the session's
    ROIs as they are now (roles and links); a ROI that is not in the file (added after the scan) is left out and a sample linked to one has no
    reference until the scan is run again. Never changes ``stored``.

    ``changed_identity`` (``scan_identity.ids_with_changed_identity``): the ROI numbers whose stored row belongs to another ROI since ROIs
    were deleted or renumbered. Such a ROI, and a sample linked to one, is **left out like one added after the scan**, with a note that says why: its
    numbers would be another ROI's until the next Update carries the right ones over (the display never shows a wrong ROI's numbers).

    The same as ``apply_pairing(stored, plan_pairing(stored.roi_ids, rois, changed_identity))``: a caller that pairs many blocks of one file
    (`display_scan`) makes the plan once."""
    return apply_pairing(stored, plan_pairing(stored.roi_ids, rois, changed_identity))


@dataclass(frozen=True, eq=False)
class PairingPlan:
    """What :func:`pair_scan` works out from the ROIs and the file's rows alone, before it touches a number (`plan_pairing`): the same for every
    block of cubes of one file, so a reader of many blocks makes it once (per block it was ~30 ms of Python over 3,754 ROIs, holding the lock
    that threads share). Arrays are read-only."""

    roi_ids: tuple[int, ...]  # the file's rows this plan is for
    unchanged: bool  # nothing to pair: the stored scan is the display's view as it is
    sources: dict[int, str]  # per sample ROI in the view: where its reference comes from
    problems: dict[int, str]  # per sample ROI: why it has no reference, or why it is left out
    samples: tuple[int, ...] = ()  # the sample ROIs in the view, in the file's row order
    keep: np.ndarray | None = None  # their file rows
    missing_at: np.ndarray | None = None  # positions (in the view) of samples linked to a reference that is not in the file
    single_at: np.ndarray | None = None  # positions of samples with exactly one linked reference ...
    single_row: np.ndarray | None = None  # ... and that reference's file row
    pooled: _PoolPlan | None = None  # samples with two or more


@dataclass(frozen=True, eq=False)
class _PoolPlan:
    """The samples whose linked references are pooled (`_pool_into`): their positions, the file rows of every reference used, and the sparse
    [sample, reference ROI] matrix that adds up each sample's references."""

    at: np.ndarray
    used: np.ndarray
    pool: object  # scipy.sparse.csr_matrix (not imported at the top: only a session with pooled references needs scipy)


def plan_pairing(roi_ids: Sequence[int], rois: Sequence[AreaRoi], changed_identity: Collection[int] = ()) -> PairingPlan:
    """The pairing of a file whose rows are ``roi_ids`` for ``rois`` (:func:`pair_scan`), without the numbers."""
    rois = list(rois)
    roi_ids = tuple(int(i) for i in roi_ids)
    moved = {int(i) for i in changed_identity}
    sources = {int(r.area_roi_id): reference_source(r) for r in rois if not is_reference(r)}
    problems = {i: _reference_note(s) for i, s in sources.items() if s == SOURCE_NONE}
    if not moved and not any(is_reference(r) or r.reference_roi_ids for r in rois):
        return PairingPlan(roi_ids, True, sources, problems)  # nothing to pair: the stored scan is already what the display needs

    file_row: dict[int, int] = {}
    for row, roi_id in enumerate(roi_ids):
        file_row.setdefault(roi_id, row)
    withheld: dict[int, str] = {}  # sample ROIs left out because their numbers (or their references') are another ROI's: id -> why
    for roi in rois:
        if is_reference(roi) or int(roi.area_roi_id) not in file_row:
            continue
        if int(roi.area_roi_id) in moved:
            withheld[int(roi.area_roi_id)] = RENUMBERED_NOTE
        elif any(int(i) in moved for i in roi.reference_roi_ids):
            withheld[int(roi.area_roi_id)] = RENUMBERED_REFERENCE_NOTE
    samples = [r for r in rois if not is_reference(r) and int(r.area_roi_id) in file_row and int(r.area_roi_id) not in withheld]
    samples.sort(key=lambda r: file_row[int(r.area_roi_id)])  # the file's row order, as the display always saw it

    missing_at: list[int] = []
    single_at: list[int] = []
    single_row: list[int] = []
    pooled: list[tuple[int, list[int]]] = []
    for position, roi in enumerate(samples):
        roi_id = int(roi.area_roi_id)
        if sources[roi_id] != SOURCE_LINKED:
            continue
        missing = [int(i) for i in roi.reference_roi_ids if int(i) not in file_row]
        if missing:  # the reference was added after the scan: nothing to measure against until the next scan
            missing_at.append(position)
            problems[roi_id] = f"Linked reference ROI {', '.join(map(str, missing))} is not in the scan file: press Update (Analysis tab)."
            continue
        rows = [file_row[int(i)] for i in roi.reference_roi_ids]
        if len(rows) == 1:
            single_at.append(position)
            single_row.append(rows[0])
        else:
            pooled.append((position, rows))

    kept = tuple(int(r.area_roi_id) for r in samples)
    sources = {i: sources[i] for i in kept}
    return PairingPlan(
        roi_ids, False, sources, {**{i: p for i, p in problems.items() if i in sources}, **withheld}, kept,
        _read_only(np.array([file_row[i] for i in kept], dtype=np.intp)), _read_only(np.array(missing_at, dtype=np.intp)),
        _read_only(np.array(single_at, dtype=np.intp)), _read_only(np.array(single_row, dtype=np.intp)), _pool_plan(pooled) if pooled else None,
    )


def _read_only(a: np.ndarray) -> np.ndarray:
    a.flags.writeable = False  # a plan is shared by the threads that pair the blocks
    return a


def _pool_plan(pooled: list[tuple[int, list[int]]]) -> _PoolPlan:
    from scipy import sparse  # here, not at the top: only a session with pooled references needs it

    at = np.array([position for position, _rows in pooled], dtype=np.intp)
    used, columns = np.unique(np.concatenate([np.asarray(rows, dtype=np.intp) for _position, rows in pooled]), return_inverse=True)
    lengths = [len(rows) for _position, rows in pooled]
    # [sample, reference ROI]: 1 where the sample pools that ROI (a ROI linked twice counts twice, as its pixels would)
    pool = sparse.csr_matrix(
        (np.ones(len(columns)), (np.repeat(np.arange(len(pooled)), lengths), columns)), shape=(len(pooled), len(used)),
    )
    return _PoolPlan(_read_only(at), _read_only(used), pool)


def apply_pairing(stored: StoredScan, plan: PairingPlan) -> PairedScan:
    """:func:`pair_scan` of ``stored`` with a plan made for its rows (`plan_pairing`). Never changes ``stored`` or ``plan``; safe to call from
    several threads at once with one plan."""
    if tuple(int(i) for i in stored.roi_ids) != plan.roi_ids:
        raise ValueError("the pairing plan was made for other rows than the scan's")
    if plan.unchanged:
        return PairedScan(stored, dict(plan.sources), dict(plan.problems))
    keep = plan.keep

    def cut(a: np.ndarray | None) -> np.ndarray | None:  # the sample rows of an array whose second axis is the ROI (a new array: indexing by a list copies)
        return None if a is None else a[:, keep]

    values = {m: cut(v) for m, v in stored.values.items()}
    std, n_valid, n_nominal, n_masked = (cut(a) for a in (stored.std, stored.n_valid, stored.n_nominal, stored.n_masked))
    cell_hash = cut(stored.cell_hash)

    for position in plan.missing_at:
        _empty_reference(values, std, n_valid, n_nominal, n_masked, cell_hash, int(position))
    if plan.single_at.size:  # one linked reference: its stored region as it is (every method, every number: no arithmetic, so exact)
        at, src = plan.single_at, plan.single_row
        for m, v in values.items():
            v[:, at, :, REFERENCE] = stored.values[m][:, src, :, SAMPLE]
        for out, source in ((std, stored.std), (n_valid, stored.n_valid), (n_nominal, stored.n_nominal), (n_masked, stored.n_masked)):
            if out is not None:
                out[:, at, :, REFERENCE] = source[:, src, :, SAMPLE]
        ok = stored.cell_hash[:, src] != 0
        cell_hash[:, at] = np.where(ok, cell_hash[:, at], cell_hash.dtype.type(0))
    if plan.pooled is not None:
        _pool_into(stored, values, std, n_valid, n_nominal, n_masked, cell_hash, plan.pooled)

    recipe_id = cut(stored.recipe_id) if stored.recipe_id.ndim == 2 else stored.recipe_id
    layout_id = cut(stored.layout_id) if stored.layout_id.ndim == 2 else stored.layout_id
    paired = replace(
        stored, roi_ids=plan.samples, values=values, std=std, n_valid=n_valid, n_nominal=n_nominal,
        n_masked=n_masked, cell_hash=cell_hash, recipe_id=recipe_id, layout_id=layout_id,
    )
    return PairedScan(paired, dict(plan.sources), dict(plan.problems))


def _empty_reference(values, std, n_valid, n_nominal, n_masked, cell_hash, position: int) -> None:
    for v in values.values():
        v[:, position, :, REFERENCE] = np.nan
    if std is not None:
        std[:, position, :, REFERENCE] = np.nan
    for counts in (n_valid, n_nominal, n_masked):
        if counts is not None:
            counts[:, position, :, REFERENCE] = 0
    cell_hash[:, position] = 0  # not complete until the scan includes the reference


# Cells of one gathered [cube, reference ROI, wavelength] array per block of cubes in `_pool_into` (~32 MB as float64): bounds the memory.
_POOL_BLOCK_CELLS = 4_000_000


def _pool_into(stored, values, std, n_valid, n_nominal, n_masked, cell_hash, plan: _PoolPlan) -> None:
    """The reference side of each pooled sample (``plan``: its position, and the reference ROIs it pools) as the pixels of those reference
    ROIs pooled into one region.

    With region ``i`` of ``n_i`` pixels, mean ``m_i`` and standard deviation ``s_i`` (ddof = 1), the sums of the pooled pixels are
    ``N = sum n_i``, ``sum x = sum n_i m_i`` and ``sum x^2 = sum ((n_i - 1) s_i^2 + n_i m_i^2)``; then ``M = sum x / N`` and
    ``(N - 1) S^2 = sum x^2 - N M^2``: the mean and standard deviation of all the pixels together. A region with no valid pixel adds nothing;
    one with a single pixel adds no spread of its own. Per (cube, wavelength) cell, in float64.

    The three sums are made once per reference ROI and added up for every sample in one sparse matrix product (samples x reference ROIs),
    a block of cubes at a time. Pooling sample by sample took 140-530 s on 1,996 samples with 4-16 references each over 1,973 cubes
    (2026-12-24); this form is ~5x faster. It is the same quantity: on that session the means were bit for bit equal and the standard
    deviations within 4e-12 (relative) of the sample-by-sample form (the sum of squares minus ``N M^2`` rounds differently), with the same
    empty cells and counts (`docs/reference_pairing_speed_2026-12-24.md`)."""
    at, used, pool = plan.at, plan.used, plan.pool
    n_samples = len(at)

    def add_up(x: np.ndarray, matrix=pool) -> np.ndarray:  # [cube, reference ROI, wavelength] -> [cube, sample, wavelength], summed over each sample's ROIs
        cubes, rois, wavelengths = x.shape
        summed = matrix @ x.transpose(1, 0, 2).reshape(rois, cubes * wavelengths)
        return np.asarray(summed).reshape(n_samples, cubes, wavelengths).transpose(1, 0, 2)

    def add_up_counts(x: np.ndarray, dtype) -> np.ndarray:
        """`add_up` of whole-number counts (exact in float64), over only the reference ROIs with a count above 0 in the block: the masked-pixel
        counts are 0 for most ROIs on most cubes, and a column of zeros adds nothing (pooling them all was ~40 ms per block on the LbL session)."""
        nonzero = np.flatnonzero(x.any(axis=(0, 2)))
        if not nonzero.size:
            return np.zeros((x.shape[0], n_samples, x.shape[2]), dtype=dtype)
        if nonzero.size == x.shape[1]:
            return add_up(x.astype(np.float64)).astype(dtype)
        return add_up(x[:, nonzero].astype(np.float64), pool[:, nonzero]).astype(dtype)

    total_cubes, wavelengths = stored.cell_hash.shape[0], stored.n_valid.shape[2]
    block = max(1, _POOL_BLOCK_CELLS // max(1, len(used) * wavelengths))
    for start in range(0, total_cubes, block):
        c = slice(start, min(start + block, total_cubes))
        # basic indexing first, then the rows: `a[c, used, :, SAMPLE]` would put the ROI axis first
        n = stored.n_valid[c, :, :, SAMPLE][:, used].astype(np.float64)
        mean = stored.values[POOLED_METHOD][c, :, :, SAMPLE][:, used]
        has = (n > 0) & np.isfinite(mean)
        weight = np.where(has, n, 0.0)
        m = np.where(has, mean, 0.0)
        total, sum_x = add_up(weight), add_up(weight * m)
        with np.errstate(invalid="ignore", divide="ignore"):
            pooled_mean = np.where(total > 0, sum_x / total, np.nan)
        for method, v in values.items():
            v[c, :, :, REFERENCE][:, at] = pooled_mean if method == POOLED_METHOD else np.nan
        if std is not None:  # (not read for the display view: `display_scan` reads the spread of one cube when it is shown)
            s = stored.std[c, :, :, SAMPLE][:, used]
            squares = np.where(has & (n > 1) & np.isfinite(s), (n - 1.0) * s * s, 0.0) + weight * m * m
            sum_x2 = add_up(squares)
            with np.errstate(invalid="ignore", divide="ignore"):
                spread = np.maximum(sum_x2 - total * np.where(total > 0, pooled_mean, 0.0) ** 2, 0.0)  # never below 0 by rounding
                std[c, :, :, REFERENCE][:, at] = np.where(total > 1, np.sqrt(spread / (total - 1.0)), np.nan)
        n_valid[c, :, :, REFERENCE][:, at] = total.astype(n_valid.dtype)
        for out, source in ((n_nominal, stored.n_nominal), (n_masked, stored.n_masked)):
            if out is not None:
                out[c, :, :, REFERENCE][:, at] = add_up_counts(source[c, :, :, SAMPLE][:, used], out.dtype)  # whole numbers: exact
        never_scanned = (stored.cell_hash[c][:, used] == 0).astype(np.float64)  # [cube, reference ROI]
        complete = (pool @ never_scanned.T).T == 0  # [cube, sample]: every reference scanned on that cube
        cell_hash[c, at] = np.where(complete, cell_hash[c, at], cell_hash.dtype.type(0))  # a cube where a reference was never scanned is not complete
