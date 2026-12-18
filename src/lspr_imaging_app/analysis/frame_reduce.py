"""Analysis step 1 for one frame: processed pixels -> reduced numbers for every ROI at once.

Design record: ``docs/analysis_redesign_plan_2026-10-19.md`` (sections 10 and 11). No Qt import allowed in this file.

What it does. For one processed frame (after rotate / flip / crop and background flattening) and all ROIs, it returns for
the sample aperture and the reference ring of every ROI: the reduced **value** (per reduction method), the **standard
deviation** of the pixels, the number of **valid** pixels and the number of **nominal** pixels. Everything after this
(formula, spectra, fits, metrics) works on these stored numbers and never reads an image again.

How it differs from ``tasks.compute_cell`` (which stays the reference): the pixels of all ROIs are found in one
vectorised pass instead of one mask per ROI. The pixel sets, counts and the values of ``median``, ``trimmed_mean`` and
``plane_fit`` are the ones ``compute_cell`` produces (each ROI's pixels go to the unchanged ``reduce_*`` functions).
**The ``mean`` is the one deliberate numeric difference** (maintainer, 2026-10-19): it is accumulated in float64, where
``compute_cell`` takes ``np.mean`` of float32 pixels, which accumulates in float32. The float64 value is the more
accurate one; the two differ by about 1e-7 relative (measured: plan doc, section 12). The standard deviation is float64
too (it has no older counterpart).

Rules it follows, taken from ``compute_cell`` and the invariants in ``apps/LSPRi/eva/CLAUDE.md``:

* A ROI's pixels are never pooled with another ROI's before reducing: every ROI is reduced on its own.
* A pixel belongs to a ROI if, after mapping its (integer) coordinates back through the frame's inverse chromatic affine,
  its squared distance from the ROI centre is within the squared radii (inclusive at both ends): the same test as
  ``roi.rasterize``. Coordinates are in **processed image space**; ``affine`` is the frame's 2x3 chromatic matrix
  (identity when there is none).
* ``exclude_all_sample_rois`` (default): a reference ring never counts a pixel inside **any** ROI's sample aperture,
  built from every ROI passed in, never a selected subset. ``none``: rings overlap sample apertures freely.
* A **reference ROI** (``AreaRoi.role == "reference"``, plan ``docs/roi_shapes_and_linking_plan_2026-11-18.md``) is one region: its pixels are
  stored in the ``SAMPLE`` column, its ``REFERENCE`` column is empty (NaN / 0 pixels), it has no ring, and its region loses the pixels of every
  *sample* ROI's aperture, as a ring does. Its apertures take nothing from anyone. Which reference numbers belong to which sample is **not**
  decided here: that pairing is applied afterwards to the stored numbers (``reference_pairing.py``), so linking never needs a rescan. A set
  with no reference ROI gives the pixels, numbers and hashes it always gave.
* The ignore mask (processed space) removes pixels from both apertures. It does not change the image.
* A pixel without a value (NaN, e.g. created by rotation) is never reduced. ``n_nominal`` counts the aperture after
  exclusions and the ignore mask but before this test; ``n_valid`` counts after it. ``n_masked`` is the part of the aperture the
  ignore mask removed (what the Sensorgram marks), so a mask and a ROI are linked per cell at no extra cost. Keeping both lets a minimum valid
  fraction be applied later, on the stored numbers, without rereading any image.
* A ROI whose sample or reference has no valid pixel gets NaN for both values (``compute_cell``'s "insufficient" cell with
  all thresholds at 0). Standard deviations are NaN for fewer than 2 pixels.

Units: value and standard deviation are in the image's own intensity units; counts are pixels.

Not here: reading images, the recipe, the store file, running many frames (``scan``), minimum-valid-fraction thresholds.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field

import numpy as np

from ..image_tools.chromatic.affine import apply_affine_to_points, invert_affine_matrix
from ..roi import rasterize as rz
from ..roi.mask_regions import blob_count
from ..domain.roi_links import is_reference
from ..domain.roi_model import AreaRoi
from ..domain.roi_shapes import (
    Border,
    Circle,
    MaskShape,
    Rectangle,
    border_reach_radius,
    effective_border,
    reach_radius,
    ring_radii,
    shape_kind,
)
from .provenance import DEFAULT_REFERENCE_EXCLUSION_MODE, REFERENCE_EXCLUSION_MODES
from .reduction import (
    DEFAULT_TRIMMED_MEAN_FRACTION,
    REDUCTION_METHODS,
    reduce_mean,
    reduce_median,
    reduce_sample_and_reference,
    reduce_trimmed_mean,
)

EXCLUDE_ALL_SAMPLE_ROIS = "exclude_all_sample_rois"

DEFAULT_BLOCK_ROIS = 16
"""ROIs per block of the vectorised distance arithmetic. Measured 2026-10-19 on a laptop: 2 -> 18.9 ms per frame of 160 ROIs,
16 -> 14.7, 160 -> 28.8 (the block's arrays should stay in cache). A speed knob only; it never changes a result."""

SAMPLE, REFERENCE = 0, 1
"""Column order of every (n_rois, 2) result array."""


@dataclass(frozen=True)
class RoiSet:
    """The geometry of an ordered list of ROIs as plain arrays, in the radii ``roi.rasterize`` uses.

    ``vectorised[i]`` is True for a circular ROI, whose pixels are found for all circles at once in one block pass; a rectangle or a mask is
    found ROI by ROI inside its own box (``roi.rasterize.sample_flat_indices`` / ``reference_flat_indices``: the pixels of the reference
    rasterizer, without a full plane per ROI). Row ``i`` of every result array belongs to ``rois[i]``.

    **Radii.** For a circle, ``sample_r`` is its radius and ``ring_in_r`` / ``ring_out_r`` its ring, and they are what finds its pixels. For a
    rectangle or a mask they are only a *reach*: ``sample_r`` and ``ring_out_r`` are the radii of a disc about the centre (in the ROI's own
    source space) that holds the shape and its border (``roi_shapes.reach_radius`` / ``border_reach_radius``), ``ring_in_r`` is 0, and
    ``sample_on`` / ``ring_on`` say whether the region can have pixels at all. That is all the neighbour test (`ring_reach_matrix`) and the
    window boxes (`roi_window_boxes`) need; the pixels come from the shape itself."""

    rois: tuple[AreaRoi, ...]
    cx: np.ndarray
    cy: np.ndarray
    sample_r: np.ndarray  # outer radius of the sample disk (a circle) or of the disc that holds the shape (any other), px
    ring_in_r: np.ndarray  # circles only
    ring_out_r: np.ndarray  # outer radius of the ring (a circle) or of the disc that holds the border (any other), px
    sample_on: np.ndarray  # False: empty sample aperture (radius 0)
    ring_on: np.ndarray  # False: no reference ring ("none", or outer diameter 0)
    vectorised: np.ndarray
    default_border: Border  # the border used by a ROI without its own (``AreaRoi.border is None``)
    key: str = field(default="", compare=False)
    """A digest of everything above that decides which pixels a ROI covers (also free-form masks). Two RoiSets with the
    same key cover the same pixels; used only to find a cached `PixelLayout`, never stored."""
    is_ref: np.ndarray | None = field(default=None, compare=False, repr=False)
    """True for a *reference* ROI (`AreaRoi.role`, plan 2026-11-18): it reads only its own region (stored in the ``SAMPLE`` column), minus every
    sample ROI's pixels, and has no ring (``ring_on`` is False). ``None`` at construction means "no reference ROI"; always an array afterwards."""

    def __post_init__(self) -> None:
        if self.is_ref is None:
            object.__setattr__(self, "is_ref", np.zeros(len(self.rois), dtype=bool))

    @property
    def n(self) -> int:
        return len(self.rois)

    def subset(self, indices) -> RoiSet:
        """The ROIs at ``indices`` (positions in this set, in the order given) as a RoiSet of their own: row ``k`` of every result for
        it belongs to ``rois[indices[k]]``. Its ``key`` is made from this set's key and the indices, so it never equals another set's."""
        idx = np.asarray(tuple(indices), dtype=np.intp)
        key = hashlib.sha256(self.key.encode("ascii") + b"|subset|" + idx.astype(np.int64).tobytes()).hexdigest()
        return RoiSet(
            tuple(self.rois[i] for i in idx), self.cx[idx], self.cy[idx], self.sample_r[idx], self.ring_in_r[idx], self.ring_out_r[idx],
            self.sample_on[idx], self.ring_on[idx], self.vectorised[idx], self.default_border, key, self.is_ref[idx],
        )


NEIGHBOUR_REACH_MARGIN_PX = 2.0
"""Safety margin when asking whether one ROI's sample disk can touch another ROI's reference ring (`local_roi_keys`). The geometric test is exact
(two discs that do not overlap share no pixel), so this only covers floating-point edge cases; a larger margin costs a few needless re-reads,
never a wrong number."""

def roi_row_digests(rs: RoiSet) -> list[bytes]:
    """One digest per ROI of everything that decides which pixels that ROI covers: the per-ROI part of ``RoiSet.key`` (centre, radii, which
    parts exist, and for a rectangle or a free-form ROI its shape, its resolved border and its mask). A circle's border is in its radii, so
    the shared default border is not in any digest: changing it changes the radii of exactly the ROIs that follow it."""
    rows: list[bytes] = []
    for i in range(rs.n):
        digest = hashlib.blake2b(digest_size=16)
        digest.update(np.array([rs.cx[i], rs.cy[i], rs.sample_r[i], rs.ring_in_r[i], rs.ring_out_r[i]], dtype=np.float64).tobytes())
        digest.update(bytes((int(rs.ring_on[i]), int(rs.vectorised[i]))))
        if rs.is_ref[i]:  # only a reference ROI adds a byte, so the digest (and the stored cell hash) of an all-sample ROI set is unchanged
            digest.update(b"|reference")
        if not rs.vectorised[i]:
            _update_with_free_shape(digest, rs.rois[i], rs.default_border)
        rows.append(digest.digest())
    return rows


def _update_with_free_shape(digest, roi: AreaRoi, default_border: Border) -> None:
    """Add what decides the pixels of a ROI that is not a circle: its shape (kind, sizes, a mask's pixels) and its *resolved* border."""
    shape = roi.shape
    border = effective_border(roi.border, default_border)
    digest.update(repr((shape_kind(shape), border.gap_px, border.thickness_px, border.enabled)).encode())
    if isinstance(shape, Rectangle):
        digest.update(repr((shape.width_px, shape.height_px, shape.angle_deg)).encode())
    elif isinstance(shape, MaskShape):
        mask = shape.mask
        digest.update(repr((mask.x0, mask.y0, mask.mask.shape)).encode())
        digest.update(np.ascontiguousarray(mask.mask, dtype=bool).tobytes())
        if border.enabled and blob_count(mask.mask) > 1:  # each blob has a rim of its own since 2026-11-19 (`rasterize._mask_band`): a many-blob map's rim covers other pixels than
            digest.update(b"|blob-rims")  # it did, so only such a ROI's hash changes (the `|reference` pattern); a one-blob map and every other ROI keep theirs


def ring_reaches(rs: RoiSet) -> tuple[np.ndarray, np.ndarray]:
    """Per ROI: how far from its centre its ring reads (a reference ROI: its own region), and whether it has such a region at all."""
    return np.where(rs.is_ref, rs.sample_r, rs.ring_out_r), np.where(rs.is_ref, rs.sample_on, rs.ring_on)


def ring_reach_matrix(rs: RoiSet, rows, margin_px: float = NEIGHBOUR_REACH_MARGIN_PX) -> np.ndarray:
    """``near[a, k]``: True when the sample disc of ROI ``k`` can touch the reference ring of ROI ``rows[a]`` (``exclude_all_sample_rois`` leaves
    those pixels out of that ring). The test is on the distance of the centres, in the ROIs' own (source) space where the discs are defined,
    so it holds whatever the chromatic affine of the frame is (it maps both discs alike): a pixel in both ring j and disc k needs
    ``distance <= ring_out_j + sample_r_k``. For a rectangle or a mask those two radii are the *reach* of its border and of its shape (the disc
    about the centre that holds it, `RoiSet`), so they take part like any other ROI: since 2026-11-18 (phase 2.2) a rectangle or a mask no longer
    counts as reaching everything, and moving one makes stale only the ROIs it can touch. A ROI without a ring is reached by nobody; a ROI
    without a sample aperture reaches nobody. The diagonal (a ROI against itself) is not cleared here.

    Shared by `local_roi_keys` (which cells a moved ROI makes stale) and `build_subset_layout` (which other ROIs a subset's rings need), so
    the two can never disagree about who is a neighbour.

    A **reference** ROI (``rs.is_ref``) is read like a ring that is its own disc: its region loses the pixels of every sample disc, so the
    region's reach is the disc radius and it counts as a "ring" here; and its disc removes nothing from anyone, so it never counts as a
    sample disc that reaches. With no reference ROI every line below is the same as before."""
    idx = np.asarray(rows, dtype=np.intp)
    ring_reach, has_ring = (a[idx] for a in ring_reaches(rs))
    has_sample = rs.sample_on & ~rs.is_ref
    distance = np.hypot(rs.cx[idx][:, None] - rs.cx[None, :], rs.cy[idx][:, None] - rs.cy[None, :])
    return (distance <= ring_reach[:, None] + rs.sample_r[None, :] + float(margin_px)) & has_ring[:, None] & has_sample[None, :]


def local_roi_keys(rs: RoiSet, exclusion_mode: str = DEFAULT_REFERENCE_EXCLUSION_MODE, margin_px: float = NEIGHBOUR_REACH_MARGIN_PX) -> list[bytes]:
    """One key per ROI that changes exactly when the *pixels that ROI reads* can change: its own geometry, and the geometry of the other ROIs
    whose sample disk can touch its reference ring (``exclude_all_sample_rois`` leaves those pixels out of the ring). Moving a ROI far from
    every ring changes only its own key; moving it into reach of a neighbour's ring changes the neighbour's key too.

    The test is made in the ROIs' own (source) space, where the discs are defined: a pixel is in both ring j and disc k only if its source
    position is within ``ring_out_j`` of ROI j's centre and within ``sample_r_k`` of ROI k's, so ``distance <= ring_out_j + sample_r_k`` is
    necessary, whatever the chromatic affine of the frame (it maps both discs alike). A rectangle or a mask takes part with the reach of its
    shape and border (`ring_reach_matrix`); a ROI without a border (``NO_BORDER``) is affected by no neighbour; ``exclusion_mode == "none"``
    has no neighbours at all.

    Pure; O(n squared) arithmetic for n ROIs (160 ROIs: a few milliseconds)."""
    rows = roi_row_digests(rs)
    if exclusion_mode != EXCLUDE_ALL_SAMPLE_ROIS or rs.n < 2:
        return rows
    near = ring_reach_matrix(rs, np.arange(rs.n), margin_px)
    np.fill_diagonal(near, False)
    keys: list[bytes] = []
    for j in range(rs.n):
        digest = hashlib.blake2b(digest_size=16)
        digest.update(rows[j])
        for k in np.flatnonzero(near[j]):  # in ROI order, so the key does not depend on anything but the geometry
            digest.update(rows[int(k)])
        keys.append(digest.digest())
    return keys


def build_roi_set(rois, default_border: Border) -> RoiSet:
    rois = tuple(rois)
    n = len(rois)
    cx = np.array([float(r.center_x) for r in rois], dtype=np.float64)
    cy = np.array([float(r.center_y) for r in rois], dtype=np.float64)
    sample_r = np.zeros(n)
    ring_in = np.zeros(n)
    ring_out = np.zeros(n)
    ring_on = np.zeros(n, dtype=bool)
    vectorised = np.ones(n, dtype=bool)
    is_ref = np.array([is_reference(r) for r in rois], dtype=bool)
    sample_on = np.zeros(n, dtype=bool)
    for i, roi in enumerate(rois):
        border = effective_border(roi.border, default_border)
        if not isinstance(roi.shape, Circle):
            # A rectangle or a mask: found ROI by ROI inside its own box (see `locate_pixels`). Only its reach goes into the radius arrays:
            # the neighbour test and the window boxes need "how far from the centre can this ROI's pixels be", nothing more. An empty
            # mask has no pixels; a rectangle always may (even a zero-sized one can sit exactly on a pixel).
            vectorised[i] = False
            sample_r[i] = reach_radius(roi.shape, cx[i], cy[i])
            sample_on[i] = bool(roi.shape.mask.mask.any()) if isinstance(roi.shape, MaskShape) else True
            if border.enabled and not is_ref[i]:
                ring_out[i] = border_reach_radius(roi.shape, cx[i], cy[i], border)
                ring_on[i] = True
            continue
        sample_r[i] = max(float(roi.shape.diameter_px) / 2.0, 0.0)
        sample_on[i] = sample_r[i] > 0.0
        if border.enabled and not is_ref[i]:  # a reference ROI is one region: no ring of its own
            inner_r, outer_r = ring_radii(roi.shape, border)
            if outer_r > 0.0:
                ring_in[i] = inner_r
                ring_out[i] = outer_r
                ring_on[i] = True
    digest = hashlib.sha256()
    for array in (cx, cy, sample_r, ring_in, ring_out, ring_on, vectorised):
        digest.update(np.ascontiguousarray(array).tobytes())
    if is_ref.any():  # only then, so the key of an all-sample set is what it was
        digest.update(b"|reference|" + np.ascontiguousarray(is_ref).tobytes())
    for i in np.flatnonzero(~vectorised):  # a rectangle or a mask ROI: its shape and resolved border decide its pixels
        digest.update(repr((i, rois[i].center_x, rois[i].center_y)).encode())
        _update_with_free_shape(digest, rois[i], default_border)
    return RoiSet(rois, cx, cy, sample_r, ring_in, ring_out, sample_on, ring_on, vectorised, default_border, digest.hexdigest(), is_ref)


def locate_pixels(
    rs: RoiSet, affine: np.ndarray, shape: tuple[int, int], block: int = DEFAULT_BLOCK_ROIS
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Flat pixel indices (row-major into an ``shape`` image) of every ROI's sample disk and reference ring:
    ``(sample_roi, sample_flat, ring_roi, ring_flat)``, each pair sorted by ROI and, within a ROI, by pixel (so the order
    of a ROI's pixels is the order ``image[mask]`` gives). Not yet reduced by any exclusion.

    One window of the same size around every ROI, so the arithmetic is a few passes over (block, side, side) arrays
    rather than a Python call per ROI. The window only has to contain the ROI's region, which lies within
    (largest stretch of the affine) x (outer radius) of the transformed centre; a larger window never adds a member."""
    height, width = shape
    n = rs.n
    parts: dict[str, list[np.ndarray]] = {"s_roi": [], "s_flat": [], "r_roi": [], "r_flat": []}
    index = np.flatnonzero(rs.vectorised)
    if index.size:
        every = index.size == n
        cx, cy = (rs.cx, rs.cy) if every else (rs.cx[index], rs.cy[index])
        sample_r, ring_in_r, ring_out_r = (
            (rs.sample_r, rs.ring_in_r, rs.ring_out_r) if every else (rs.sample_r[index], rs.ring_in_r[index], rs.ring_out_r[index])
        )
        sample_on, ring_on = (rs.sample_on, rs.ring_on) if every else (rs.sample_on[index], rs.ring_on[index])
        inv = invert_affine_matrix(affine)
        linear = np.asarray(affine[:, :2], dtype=np.float64)
        max_scale = max(float(np.max(np.linalg.svd(linear, compute_uv=False))), 1e-6)
        centres = apply_affine_to_points(np.column_stack((cx, cy)), affine)
        reach = float(max(sample_r.max(), ring_out_r.max())) * max_scale + 1.0
        x0 = np.floor(centres[:, 0] - reach).astype(np.int64)
        y0 = np.floor(centres[:, 1] - reach).astype(np.int64)
        side = int(np.ceil(2.0 * reach)) + 2
        step = np.arange(side, dtype=np.float64)
        a, b, c = (float(v) for v in inv[0])
        d, e, f = (float(v) for v in inv[1])
        cells = side * side
        s_rad2 = np.where(sample_on, sample_r * sample_r, -1.0)  # -1: no pixel can match (a squared distance is >= 0)
        r_out2 = np.where(ring_on, ring_out_r * ring_out_r, -1.0)
        r_in2 = ring_in_r * ring_in_r
        for start in range(0, index.size, block):
            sl = slice(start, min(start + block, index.size))
            xf = x0[sl].astype(np.float64)[:, None, None] + step[None, None, :]  # (m, 1, side): pixel x
            yf = y0[sl].astype(np.float64)[:, None, None] + step[None, :, None]  # (m, side, 1): pixel y
            sx = xf * a + yf * b
            sx += c
            sy = xf * d + yf * e
            sy += f
            sx -= cx[sl][:, None, None]
            sy -= cy[sl][:, None, None]
            sx *= sx
            sy *= sy
            sx += sy  # squared distance from the ROI centre, in the ROI's own (source) space
            in_s = sx <= s_rad2[sl][:, None, None]
            in_r = (sx <= r_out2[sl][:, None, None]) & (sx >= r_in2[sl][:, None, None])
            if x0[sl].min() < 0 or y0[sl].min() < 0 or x0[sl].max() + side > width or y0[sl].max() + side > height:
                inside = ((xf >= 0) & (xf < width)) & ((yf >= 0) & (yf < height))  # only a window leaving the image needs this
                in_s &= inside
                in_r &= inside
            for hits, roi_key, flat_key in ((np.flatnonzero(in_s), "s_roi", "s_flat"), (np.flatnonzero(in_r), "r_roi", "r_flat")):
                local = hits // cells
                rem = hits - local * cells
                row = rem // side
                col = rem - row * side
                local += start
                parts[roi_key].append(local if every else index[local])
                parts[flat_key].append((y0[local] + row) * width + (x0[local] + col))
    for i in np.flatnonzero(~rs.vectorised):  # a rectangle or a mask: found inside its own box, the pixels of the reference rasterizer
        roi = rs.rois[i]
        flats = (
            rz.sample_flat_indices(roi, shape, affine),
            np.zeros(0, dtype=np.int64) if rs.is_ref[i] else rz.reference_flat_indices(  # a reference ROI has no ring
                roi, shape, affine, default_border=rs.default_border
            ),
        )
        for flat, roi_key, flat_key in zip(flats, ("s_roi", "r_roi"), ("s_flat", "r_flat")):
            parts[roi_key].append(np.full(flat.size, i, dtype=np.int64))
            parts[flat_key].append(flat)
    out = {key: (np.concatenate(arrays) if arrays else np.zeros(0, dtype=np.int64)) for key, arrays in parts.items()}
    if not rs.vectorised.all():
        for roi_key, flat_key in (("s_roi", "s_flat"), ("r_roi", "r_flat")):
            order = np.argsort(out[roi_key], kind="stable")  # restore ROI order; the order within a ROI is already by pixel
            out[roi_key], out[flat_key] = out[roi_key][order], out[flat_key][order]
    return out["s_roi"], out["s_flat"], out["r_roi"], out["r_flat"]


WINDOW_MARGIN_PX = 2.0
"""Extra pixels around the region a ROI can read in :func:`roi_window_boxes` (a safety margin on top of the geometric bound; a larger one only
costs a few needless re-reads when a mask changes there, never a wrong number)."""


def roi_window_boxes(rs: RoiSet, affine: np.ndarray, shape: tuple[int, int], margin_px: float = WINDOW_MARGIN_PX) -> tuple[np.ndarray, ...]:
    """For every ROI of ``rs``, the pixel box ``(y0, y1, x0, x1)`` (half-open, clipped to the ``shape`` image) that holds **every pixel the ROI can
    read** in a frame with chromatic ``affine`` - its sample disc and its reference ring - plus ``margin_px``. Four int64 arrays, one entry per ROI,
    and a bool array ``bounded``: True for every ROI since 2026-11-18 (phase 2.2: a rectangle or a mask has a reach too, `RoiSet`), kept so the
    result keeps its shape; a ROI that were not bounded would get the whole image as its box.

    Why the box is big enough: a pixel ``p`` belongs to a ROI if its source position ``q = affine^-1 p`` lies within the outer radius ``r`` of the
    ROI's centre ``c``; then ``p - affine(c) = A (q - c)`` with ``A`` the linear part of the affine, so ``|p - affine(c)| <= sigma_max(A) * r`` (the
    same bound `locate_pixels` uses for its windows). What the ROI reads is a subset of this (the ring loses the pixels of the sample discs), never
    more. Used by `scan_fingerprint` to hash only the part of an ignore mask a ROI can see, so the box must never be too small: pinned by a test."""
    height, width = int(shape[0]), int(shape[1])
    n = rs.n
    if n == 0:
        empty = np.zeros(0, dtype=np.int64)
        return empty, empty.copy(), empty.copy(), empty.copy(), np.zeros(0, dtype=bool)
    linear = np.asarray(affine[:, :2], dtype=np.float64)
    max_scale = max(float(np.max(np.linalg.svd(linear, compute_uv=False))), 1e-6)
    centres = apply_affine_to_points(np.column_stack((rs.cx, rs.cy)), affine)
    extent = np.maximum(np.where(rs.sample_on, rs.sample_r, 0.0), np.where(rs.ring_on, rs.ring_out_r, 0.0))
    reach = extent * max_scale + 1.0 + float(margin_px)
    x0 = np.clip(np.floor(centres[:, 0] - reach), 0, width).astype(np.int64)
    x1 = np.clip(np.ceil(centres[:, 0] + reach) + 1, 0, width).astype(np.int64)
    y0 = np.clip(np.floor(centres[:, 1] - reach), 0, height).astype(np.int64)
    y1 = np.clip(np.ceil(centres[:, 1] + reach) + 1, 0, height).astype(np.int64)
    return y0, y1, x0, x1, np.ones(n, dtype=bool)


def _stored_means(n_valid: np.ndarray, s_mean: np.ndarray, r_mean: np.ndarray) -> np.ndarray:
    """The ``[n, 2]`` (SAMPLE, REFERENCE) means that are stored for the ``mean`` method, one rule for both reduce paths.

    A ROI's own value is stored whenever it has valid pixels: a reference ROI is one region, and **a sample with no ring** (a rim-less sample whose
    reference is a linked ROI, `reference_pairing.py`, or a sample with no reference at all) is still the mean of its own region. Until 2026-12-18
    such a sample's value was dropped together with its empty ring, so every rim-less sample had no spectrum (`SCAN_ALGORITHM_VERSION` 2). The
    REFERENCE column holds the ring's mean and stays NaN without valid ring pixels (or without valid sample pixels, as always)."""
    out = np.full((len(s_mean), 2), np.nan)
    has_sample = n_valid[:, SAMPLE] > 0
    out[has_sample, SAMPLE] = s_mean[has_sample]
    with_ring = has_sample & (n_valid[:, REFERENCE] > 0)
    out[with_ring, REFERENCE] = r_mean[with_ring]
    return out


def group_mean_std(values: np.ndarray, roi: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    """Mean and sample standard deviation (ddof=1) of the values of each ROI (``roi[k]`` is the ROI of ``values[k]``), for
    ``n`` ROIs at once, **accumulated in float64** (the pixels are float32). Mean is NaN for a ROI without values, standard
    deviation for fewer than 2. Two-pass (the mean first), so there is no cancellation.

    The float64 sum of up to ~1000 float32 intensities is exact (it needs ~36 of float64's 53 bits), so the mean is the
    correctly rounded mean whatever the order of summation: this ``bincount`` version and an ``add.reduceat`` version
    give the same mean bit for bit (2026-10-19). ``bincount`` is used because it is one fast pass per sum."""
    counts = np.bincount(roi, minlength=n)
    mean = np.full(n, np.nan)
    std = np.full(n, np.nan)
    has_any = counts > 0
    if not has_any.any():
        return mean, std
    v = values.astype(np.float64)
    sums = np.bincount(roi, weights=v, minlength=n)
    mean[has_any] = sums[has_any] / counts[has_any]
    has_two = counts > 1
    if has_two.any():
        dev = v - mean[roi]
        ss = np.bincount(roi, weights=dev * dev, minlength=n)
        std[has_two] = np.sqrt(ss[has_two] / (counts[has_two] - 1))
    return mean, std


_scratch = threading.local()
"""Per-thread work arrays of the mean-only fast path (``_reduce_mean_from_layout``), kept between frames. A fresh 3-5 MB array per frame
costs page faults (measured 2026-11-28: ``dev * dev`` into a new array 1.14 ms, into an existing one 0.27 ms, per 600 k pixels), and with
four worker processes the memory system is what limits the scan, so the cost grows. Each thread has its own, so threads never share one."""

_SCRATCH_MIN_SPLIT_PIXELS = 256
"""The mean is taken off each ROI's pixels block by block when ROIs average at least this many pixels (a Python call per ROI), else with one
gather through the ROI index (a call per pixel, in C). Same numbers either way; only speed differs."""


def release_scratch() -> None:
    """Drop this thread's work arrays (an idle warm worker holds the imports only; the next frame makes them again)."""
    _scratch.__dict__.pop("buffers", None)


def _scratch_array(name: str, size: int, dtype) -> np.ndarray:
    """A work array of ``size`` items of ``dtype`` that is this thread's own and stays allocated; its contents are whatever the last use left."""
    buffers = _scratch.__dict__.setdefault("buffers", {})
    key = (name, np.dtype(dtype).str)
    buf = buffers.get(key)
    if buf is None or buf.size < size:
        buf = buffers[key] = np.empty(max(int(size), 1), dtype=dtype)
    return buf[:size]


def _mean_std_in_blocks(
    values: np.ndarray, roi: np.ndarray, block_counts: np.ndarray, counts: np.ndarray, n: int, dev: np.ndarray, dropped: np.ndarray | None,
    whole_counts: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """:func:`group_mean_std` for float64 ``values`` that are already in a work array, with the same arithmetic in the same order, so **bit for
    bit the same result** (pinned by tests/unit/test_lspri_frame_reduce_mean_fast_path.py), without its copies: no ``astype``, no second
    count, the squared deviations built in ``dev`` (same length as ``values``) in place.

    ``roi`` is sorted (each ROI's pixels are one block of ``block_counts``), which is what lets the mean come off block by block. ``counts`` are
    the pixels that count; ``dropped`` the positions in ``values`` of the ones that do not (ignored or without a value), ``None`` when there are
    none. A dropped pixel is not taken out of the arrays but made 0.0 (its value, then its squared deviation): adding +0.0 to a float64 sum
    changes nothing, so every bin sum is the one the filtered arrays give, in the same order, and no array is copied to filter it."""
    mean = np.full(n, np.nan)
    std = np.full(n, np.nan)
    has_any = counts > 0
    if not has_any.any():
        return mean, std
    if whole_counts:
        # Each ROI's block summed by one reduceat (2026-12-01; ~9x faster than bincount's pixel-by-pixel adds). Bit for bit the same: the values
        # are whole numbers of at most 16 bits (see `reduce_frame`), so every partial sum is a whole number far below 2**53, exact in float64 in
        # any order of adding. Only the non-empty blocks are given: reduceat of an empty block would return its first value, not 0.
        sums = np.zeros(n)
        starts = np.flatnonzero(block_counts > 0)
        if starts.size:
            sums[starts] = np.add.reduceat(values, np.concatenate(([0], np.cumsum(block_counts)))[starts])
    else:
        sums = np.bincount(roi, weights=values, minlength=n)
    mean[has_any] = sums[has_any] / counts[has_any]
    has_two = counts > 1
    if has_two.any():
        if values.size >= _SCRATCH_MIN_SPLIT_PIXELS * n:
            offsets = np.concatenate(([0], np.cumsum(block_counts)))
            # A ROI with one pixel gets deviation 0, as in group_mean_std; one with none counted has a NaN mean, and all its pixels are in
            # ``dropped`` and zeroed below, so no stale value reaches the sums.
            for i in np.flatnonzero(block_counts > 0):
                np.subtract(values[offsets[i]:offsets[i + 1]], mean[i], out=dev[offsets[i]:offsets[i + 1]])
        else:
            np.take(mean, roi, out=dev, mode="clip")
            np.subtract(values, dev, out=dev)
        if dropped is not None:
            dev[dropped] = 0.0
        np.multiply(dev, dev, out=dev)
        ss = np.bincount(roi, weights=dev, minlength=n)
        std[has_two] = np.sqrt(ss[has_two] / (counts[has_two] - 1))
    return mean, std


@dataclass(frozen=True)
class IgnoreLookup:
    """What an ignore mask does to one :class:`PixelLayout`, worked out once so that frames sharing the mask and the layout reuse it.

    A persistent mask is the same processed-space mask for every cube at one wavelength, and the layout is the same for every cube at one
    wavelength too, so the scan worker keeps one of these per (layout, ``ignore_key``) instead of asking the mask again for each of the
    ~69,000 frames (~3 ms of ~17 ms per frame, docs/scan_speed_2026-12-01.md). It depends only on the mask and the layout, never on the
    pixel values, so a reused lookup gives the same bytes as a fresh one (pinned by tests/unit/test_lspri_scan_ignore_lookup.py).

    ``ignored``: bool per pixel of ``layout.needed_flat``, True = the mask removes it; ``None`` when the mask removes no pixel any ROI reads
    (or does not fit the layout's shape, which :func:`reduce_frame` treats as no mask). ``masked``: ``(n_rois, 2)`` int, aperture pixels the mask
    removes per ROI ([sample, reference]); all zero when ``ignored`` is None."""

    ignored: np.ndarray | None
    masked: np.ndarray


def ignore_lookup(layout: PixelLayout, ignore: np.ndarray | None) -> IgnoreLookup:
    """The :class:`IgnoreLookup` of ``ignore`` on ``layout`` (the exact steps :func:`reduce_frame` takes for the mask when it is given none)."""
    n = layout.n_rois
    if ignore is not None and ignore.shape == layout.shape:
        ignored = ignore.reshape(-1)[layout.needed_flat]
        if ignored.any():
            s_hit, r_hit = np.flatnonzero(ignored[layout.sample_pos]), np.flatnonzero(ignored[layout.ring_pos])  # a few pixels: cheap counting
            masked = np.stack((np.bincount(layout.sample_roi[s_hit], minlength=n), np.bincount(layout.ring_roi[r_hit], minlength=n)), axis=1)
            ignored.flags.writeable = False  # shared by every frame that reuses the lookup
            masked.flags.writeable = False
            return IgnoreLookup(ignored, masked)
    # else: the mask touches no pixel of any ROI, which leaves every count as the layout has it
    masked = np.zeros((n, 2), dtype=np.intp)
    masked.flags.writeable = False
    return IgnoreLookup(None, masked)


def _reduce_mean_from_layout(
    rs: RoiSet, layout: PixelLayout, layout_values: np.ndarray, ignore: np.ndarray | None, timers: dict[str, float] | None,
    whole_counts: bool = False, lookup: IgnoreLookup | None = None,
) -> FrameReduction:
    """:func:`reduce_frame` for the scan's case (``methods == ("mean",)``, a layout and the values at ``layout.needed_flat``), the **same numbers
    bit for bit** as the general path with less memory traffic (measured 2026-11-28: 29.7 -> 16.2 ms per frame of 160 ROIs and 600 k pixels with
    four processes running, docs/scan_speed_2026-11-28.md). What differs from the general path is only how it gets there:

    * which pixels are not ignored or not finite is looked up once over the pixels any ROI reads (``needed_flat``), not once per aperture pixel;
      when none is dropped (the common case) the counts are the layout's own and nothing is filtered or counted again;
    * the work arrays are this thread's, reused from frame to frame (:func:`_scratch_array`), and the float32 -> float64 conversion goes into one;
    * the deviations are built in place and, for ROIs of a few hundred pixels or more, taken off block by block."""
    clock = time.perf_counter
    t0 = clock()
    n = rs.n
    s_pos, r_pos = layout.sample_pos, layout.ring_pos
    s_roi, r_roi = layout.sample_roi, layout.ring_roi
    n_pixels = np.stack((layout.sample_count, layout.ring_count), axis=1)
    n_nominal, n_valid = n_pixels, n_pixels  # until something is dropped; never written to
    s_drop = r_drop = None  # positions (in the sample / ring pixel lists) of the pixels that are ignored or have no value
    unusable = ~np.isfinite(layout_values)  # per pixel any ROI reads
    if lookup is None:
        lookup = ignore_lookup(layout, ignore)  # (the scan worker passes one it keeps per layout and mask)
    if lookup.ignored is not None:
        n_nominal = n_pixels - lookup.masked
        unusable |= lookup.ignored
    if unusable.any():
        s_drop, r_drop = np.flatnonzero(unusable[s_pos]), np.flatnonzero(unusable[r_pos])
        n_valid = n_pixels - np.stack((np.bincount(s_roi[s_drop], minlength=n), np.bincount(r_roi[r_drop], minlength=n)), axis=1)
    n_masked = n_pixels - n_nominal

    s_val = np.take(layout_values, s_pos, out=_scratch_array("gather_sample", s_pos.size, layout_values.dtype), mode="clip")
    r_val = np.take(layout_values, r_pos, out=_scratch_array("gather_ring", r_pos.size, layout_values.dtype), mode="clip")
    s64, r64 = _scratch_array("sample64", s_pos.size, np.float64), _scratch_array("ring64", r_pos.size, np.float64)
    np.copyto(s64, s_val)  # float32 -> float64 is exact, as the astype of group_mean_std
    np.copyto(r64, r_val)
    if s_drop is not None:  # made 0.0, which no sum notices (and which also removes NaN); see _mean_std_in_blocks
        s64[s_drop] = 0.0
        r64[r_drop] = 0.0
    t2 = clock()

    dev = _scratch_array("deviation", max(s64.size, r64.size), np.float64)
    s_mean, s_std = _mean_std_in_blocks(s64, s_roi, layout.sample_count, n_valid[:, SAMPLE], n, dev[:s64.size], s_drop, whole_counts)
    r_mean, r_std = _mean_std_in_blocks(r64, r_roi, layout.ring_count, n_valid[:, REFERENCE], n, dev[:r64.size], r_drop, whole_counts)
    std = np.stack((s_std, r_std), axis=1)
    t3 = clock()
    out = _stored_means(n_valid, s_mean, r_mean)
    t4 = clock()
    if timers is not None:
        for key, seconds in (
            ("find pixels (or cached layout)", 0.0), ("exclude + gather + validity", t2 - t0), ("mean + std", t3 - t2), ("reduce mean", t4 - t3),
        ):
            timers[key] = timers.get(key, 0.0) + seconds
    return FrameReduction(
        ("mean",), {"mean": out}, std, n_valid.astype(np.int32), n_nominal.astype(np.int32), n_masked.astype(np.int32)
    )


def segment_mean_std(values: np.ndarray, offsets: np.ndarray, counts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """:func:`group_mean_std` for values stored as contiguous blocks (block ``i`` is ``values[offsets[i]:offsets[i + 1]]``)."""
    del offsets  # the blocks are contiguous and in ROI order, so the counts alone give each value's ROI
    return group_mean_std(values, np.repeat(np.arange(counts.size), counts), int(counts.size))


def segment_std(values: np.ndarray, offsets: np.ndarray, counts: np.ndarray) -> np.ndarray:
    """The standard-deviation half of :func:`segment_mean_std`."""
    return segment_mean_std(values, offsets, counts)[1]


@dataclass(frozen=True)
class PixelLayout:
    """Where every ROI's pixels are, for one (ROI geometry, chromatic affine, image shape, exclusion mode): the output of
    :func:`locate_pixels` with the sample-aperture exclusion already applied. It depends on nothing else (not on pixel
    values, not on the ignore mask), so a run builds it once per distinct affine (in a real run one per wavelength, the
    same for every cube: 26 layouts for 8,164 frames) and reuses it. Reusing it never changes a result."""

    shape: tuple[int, int]
    n_rois: int
    exclusion_mode: str
    sample_roi: np.ndarray  # intp, sorted by ROI then pixel
    sample_flat: np.ndarray
    ring_roi: np.ndarray
    ring_flat: np.ndarray
    sample_count: np.ndarray  # pixels per ROI before the ignore mask and the validity test
    ring_count: np.ndarray
    needed_flat: np.ndarray  # every pixel any ROI reads, sorted, unique: what `apply_preprocessing_at` must compute
    sample_pos: np.ndarray  # position of each sample pixel in `needed_flat`
    ring_pos: np.ndarray

    @property
    def nbytes(self) -> int:
        return sum(a.nbytes for a in (self.sample_roi, self.sample_flat, self.ring_roi, self.ring_flat, self.needed_flat, self.sample_pos, self.ring_pos))

    def restrict(self, indices) -> PixelLayout:
        """The layout of only the ROIs at ``indices`` (row ``k`` of the result is ROI ``indices[k]``), cut out of this one, so the pixels each of
        them reads, and in the same order, are exactly the ones this layout holds: the reference-ring exclusion was already applied with every
        ROI's sample disk, so a restricted layout still leaves out the neighbours' pixels. ``needed_flat`` shrinks to what these ROIs read."""
        idx = np.asarray(tuple(indices), dtype=np.intp)
        if idx.size != np.unique(idx).size or (idx.size and (idx.min() < 0 or idx.max() >= self.n_rois)):
            raise ValueError(f"indices must be distinct ROI positions in 0..{self.n_rois - 1}")
        s_flat, s_count = _blocks(self.sample_flat, self.sample_count, idx)
        r_flat, r_count = _blocks(self.ring_flat, self.ring_count, idx)
        positions = np.arange(idx.size, dtype=np.intp)
        return _assemble_layout(
            self.shape, int(idx.size), self.exclusion_mode, np.repeat(positions, s_count), s_flat, np.repeat(positions, r_count), r_flat
        )


def _blocks(flat: np.ndarray, counts: np.ndarray, indices: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The pixels of the ROIs at ``indices`` from arrays that hold each ROI's pixels as one block, ROI after ROI, ``counts[i]`` long."""
    offsets = np.concatenate(([0], np.cumsum(counts)))
    parts = [flat[offsets[i]:offsets[i + 1]] for i in indices]
    return (np.concatenate(parts) if parts else np.zeros(0, dtype=flat.dtype)), counts[indices]


def _assemble_layout(
    shape: tuple[int, int], n_rois: int, exclusion_mode: str, s_roi: np.ndarray, s_flat: np.ndarray, r_roi: np.ndarray, r_flat: np.ndarray
) -> PixelLayout:
    """A :class:`PixelLayout` from the final pixel lists (exclusion already applied): the pixels any ROI reads and where each sits in them."""
    # A marker array over the image is linear time; np.unique + searchsorted (sorting ~570 k indices) made a build 137 ms instead of ~15
    # (2026-10-19).
    mark = np.zeros(shape[0] * shape[1], dtype=bool)
    mark[s_flat] = True
    mark[r_flat] = True
    needed = np.flatnonzero(mark)
    where = np.empty(mark.size, dtype=np.intp)
    where[needed] = np.arange(needed.size, dtype=np.intp)
    # Native index type throughout: int32 halved the memory but numpy converts it back on every gather and bincount,
    # +4 ms per frame of 160 ROIs (measured 2026-10-19).
    return PixelLayout(
        shape, n_rois, exclusion_mode, s_roi, s_flat, r_roi, r_flat,
        np.bincount(s_roi, minlength=n_rois), np.bincount(r_roi, minlength=n_rois),
        needed, where[s_flat], where[r_flat],
    )


def _exclude_sample_discs(
    rs: RoiSet, shape: tuple[int, int], s_roi: np.ndarray, s_flat: np.ndarray, r_roi: np.ndarray, r_flat: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """``exclude_all_sample_rois``: no reference ring and no reference ROI counts a pixel inside **a sample ROI's** aperture (before the ignore
    mask, as ``tasks._sample_exclusion_union``). The union is made of the sample ROIs' apertures only: a reference ROI's region is not an
    aperture that takes pixels from anyone (plan 2026-11-18). Returns the four pixel lists with those pixels removed; a sample ROI's own
    aperture is never cut. With no reference ROI this is exactly the earlier exclusion of the rings."""
    union = np.zeros(shape[0] * shape[1], dtype=bool)
    if rs.is_ref.any():
        of_reference = rs.is_ref[s_roi]
        union[s_flat[~of_reference]] = True
        keep_region = ~(of_reference & union[s_flat])  # a sample ROI's pixels are never cut
        s_roi, s_flat = s_roi[keep_region], s_flat[keep_region]
    else:
        union[s_flat] = True
    keep = ~union[r_flat]
    return s_roi, s_flat, r_roi[keep], r_flat[keep]


def build_layout(
    rs: RoiSet, affine: np.ndarray, shape: tuple[int, int],
    exclusion_mode: str = DEFAULT_REFERENCE_EXCLUSION_MODE, block: int = DEFAULT_BLOCK_ROIS,
) -> PixelLayout:
    if exclusion_mode not in REFERENCE_EXCLUSION_MODES:
        raise ValueError(f"unknown reference exclusion mode {exclusion_mode!r}; known: {REFERENCE_EXCLUSION_MODES}")
    shape = (int(shape[0]), int(shape[1]))
    s_roi, s_flat, r_roi, r_flat = locate_pixels(rs, affine, shape, block)
    if exclusion_mode == EXCLUDE_ALL_SAMPLE_ROIS:
        s_roi, s_flat, r_roi, r_flat = _exclude_sample_discs(rs, shape, s_roi, s_flat, r_roi, r_flat)
    return _assemble_layout(shape, rs.n, exclusion_mode, s_roi, s_flat, r_roi, r_flat)


def build_subset_layout(
    rs: RoiSet, affine: np.ndarray, shape: tuple[int, int], exclusion_mode: str = DEFAULT_REFERENCE_EXCLUSION_MODE,
    subset=(), block: int = DEFAULT_BLOCK_ROIS,
) -> PixelLayout:
    """The layout of only the ROIs at ``subset`` (row ``k`` of the result is ROI ``subset[k]``), **identical, array for array,** to
    ``build_layout(rs, ...).restrict(subset)`` but without locating the pixels of the ROIs that are not needed (2026-10-28).

    Why it is allowed to leave ROIs out: a subset ROI's pixels are its own sample disc and its own ring, and the only thing another ROI does to
    them is that a ring never counts a pixel inside *any* sample disc (``exclude_all_sample_rois``). A disc that cannot touch the ring removes
    nothing from it, so only the ROIs :func:`ring_reach_matrix` calls neighbours of a subset ROI are located together with the subset, and
    the union of sample discs is made from those. Same pixel arithmetic as the full build (the window of a ROI only has to contain its region;
    a larger one never adds a member), so the pixels, their order and their counts are the same. For one ROI of 160 this is 24x faster
    (1.6 instead of 39 ms per layout, measured), and a worker that scans a subset no longer holds a full layout per wavelength."""
    if exclusion_mode not in REFERENCE_EXCLUSION_MODES:
        raise ValueError(f"unknown reference exclusion mode {exclusion_mode!r}; known: {REFERENCE_EXCLUSION_MODES}")
    shape = (int(shape[0]), int(shape[1]))
    idx = np.asarray(tuple(subset), dtype=np.intp)
    if idx.size != np.unique(idx).size or (idx.size and (idx.min() < 0 or idx.max() >= rs.n)):
        raise ValueError(f"subset must be distinct ROI positions in 0..{rs.n - 1}")
    members = np.sort(idx)  # ascending, so the located rows come out in ROI order
    if exclusion_mode == EXCLUDE_ALL_SAMPLE_ROIS and idx.size and rs.n > 1:
        members = np.union1d(members, np.flatnonzero(ring_reach_matrix(rs, idx).any(axis=0)))
    located = rs.subset(members)
    s_roi, s_flat, r_roi, r_flat = locate_pixels(located, affine, shape, block)
    if exclusion_mode == EXCLUDE_ALL_SAMPLE_ROIS:  # the sample apertures of the subset and of its neighbours, before the ignore mask (as `build_layout`)
        s_roi, s_flat, r_roi, r_flat = _exclude_sample_discs(located, shape, s_roi, s_flat, r_roi, r_flat)
    where = np.searchsorted(members, idx)  # the row of each wanted ROI among the located ones
    s_flat, s_count = _blocks(s_flat, np.bincount(s_roi, minlength=members.size), where)
    r_flat, r_count = _blocks(r_flat, np.bincount(r_roi, minlength=members.size), where)
    positions = np.arange(idx.size, dtype=np.intp)
    return _assemble_layout(shape, int(idx.size), exclusion_mode, np.repeat(positions, s_count), s_flat, np.repeat(positions, r_count), r_flat)


class LayoutCache:
    """Recently used :class:`PixelLayout` objects, keyed by (ROI geometry key, affine, shape, exclusion mode). Safe to share
    between threads. ``max_entries`` bounds the memory: one layout of 160 ROIs is ~9 MB, and a run needs one per
    wavelength per ROI layout in use (26 here), so the default holds one ROI layout's set with room to spare."""

    def __init__(self, max_entries: int = 40, max_subset_entries: int = 64) -> None:
        self._max = max(int(max_entries), 1)
        self._max_subsets = max(int(max_subset_entries), 1)
        self._items: OrderedDict = OrderedDict()
        self._subsets: OrderedDict = OrderedDict()  # restricted layouts, kept apart so they never push the full ones out
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, rs: RoiSet, affine: np.ndarray, shape: tuple[int, int],
            exclusion_mode: str = DEFAULT_REFERENCE_EXCLUSION_MODE, block: int = DEFAULT_BLOCK_ROIS,
            subset: tuple[int, ...] | None = None) -> PixelLayout:
        """The layout of ``rs`` for this affine and shape. With ``subset`` (positions in ``rs``): the layout of just those ROIs, built directly
        (:func:`build_subset_layout`, identical to cutting them out of the full layout with :meth:`PixelLayout.restrict` but far cheaper), cached
        per subset; the full layout is not built for it."""
        if subset is not None:
            affine_bytes = np.ascontiguousarray(affine, dtype=np.float64).tobytes()
            sub_key = (rs.key, affine_bytes, (int(shape[0]), int(shape[1])), exclusion_mode, tuple(int(i) for i in subset))
            with self._lock:
                cached = self._subsets.get(sub_key)
                if cached is not None:
                    self._subsets.move_to_end(sub_key)
                    return cached
            restricted = build_subset_layout(rs, affine, shape, exclusion_mode, subset, block)  # outside the lock, like the full build
            with self._lock:
                self._subsets[sub_key] = restricted
                while len(self._subsets) > self._max_subsets:
                    self._subsets.popitem(last=False)
            return restricted
        key = (rs.key, np.ascontiguousarray(affine, dtype=np.float64).tobytes(), (int(shape[0]), int(shape[1])), exclusion_mode)
        with self._lock:
            layout = self._items.get(key)
            if layout is not None:
                self._items.move_to_end(key)
                self.hits += 1
                return layout
            self.misses += 1
        layout = build_layout(rs, affine, shape, exclusion_mode, block)  # outside the lock; a rare duplicate build is harmless
        with self._lock:
            self._items[key] = layout
            while len(self._items) > self._max:
                self._items.popitem(last=False)
        return layout


@dataclass(frozen=True)
class FrameReduction:
    """Result of :func:`reduce_frame`. Arrays are ``(n_rois, 2)``; column ``SAMPLE`` (0) / ``REFERENCE`` (1)."""

    methods: tuple[str, ...]
    values: dict[str, np.ndarray]  # method -> float64
    std: np.ndarray  # float64, standard deviation of the valid pixels, ddof=1
    n_valid: np.ndarray  # int32
    n_nominal: np.ndarray  # int32
    n_masked: np.ndarray  # int32, aperture pixels the ignore mask removed (pixels before the mask minus n_nominal); 0 without a mask


def reduce_frame(
    rs: RoiSet,
    processed: np.ndarray | None,
    ignore: np.ndarray | None,
    affine: np.ndarray,
    methods: tuple[str, ...] = ("mean",),
    *,
    trimmed_fraction: float = DEFAULT_TRIMMED_MEAN_FRACTION,
    exclusion_mode: str = DEFAULT_REFERENCE_EXCLUSION_MODE,
    block: int = DEFAULT_BLOCK_ROIS,
    timers: dict[str, float] | None = None,
    layout: PixelLayout | None = None,
    layout_values: np.ndarray | None = None,
    whole_counts: bool = False,
    mask_lookup: IgnoreLookup | None = None,
) -> FrameReduction:
    """Step 1 for one frame and all ROIs; see the module docstring for the rules.

    ``processed``: the frame after ``apply_preprocessing`` (2-D float, NaN where there is no measurement).
    ``ignore``: bool image of the same shape, True = leave out; ignored when ``None`` or of another shape (as in
    ``compute_cell``). ``timers``, if given, accumulates seconds per stage (diagnostics only). ``layout``: a
    :class:`PixelLayout` for this ROI set, affine, shape and mode (from a :class:`LayoutCache`), so the pixels are not
    located again; the result is the same with or without it. ``layout_values`` (with ``processed=None`` and a
    ``layout``): the processed values at ``layout.needed_flat`` only, as `apply_preprocessing_at` returns them, instead
    of a whole processed frame; same result.

    ``whole_counts`` (only with ``layout_values`` and ``methods == ("mean",)``; ignored otherwise): the caller vouches that every value is NaN
    or a whole number of at most 16 bits (the raw counts of an integer export read unchanged, as the scan's chunk reads are). The mean's sums
    are then taken with a faster call; the result is the same bytes (exact sums, see `_mean_std_in_blocks`). Never pass it for values that
    were divided, scaled or resampled.

    ``mask_lookup`` (only with ``layout_values`` and ``methods == ("mean",)``; ignored otherwise): ``ignore_lookup(layout, ignore)`` made
    earlier for this same layout and mask, so the mask is not asked again; same result. The caller vouches that it belongs to this ``ignore``.

    ``mean`` is float64 (the one numeric difference from ``compute_cell``, see the module docstring); every other method
    gives the values ``compute_cell`` gives."""
    unknown = [m for m in methods if m not in REDUCTION_METHODS]
    if unknown:
        raise ValueError(f"unknown reduction method(s) {unknown}; known: {REDUCTION_METHODS}")
    if exclusion_mode not in REFERENCE_EXCLUSION_MODES:
        raise ValueError(f"unknown reference exclusion mode {exclusion_mode!r}; known: {REFERENCE_EXCLUSION_MODES}")
    clock = time.perf_counter
    t0 = clock()
    if processed is None:
        if layout is None or layout_values is None:
            raise ValueError("without a processed frame, a layout and its layout_values are needed")
        if layout_values.shape != layout.needed_flat.shape:
            raise ValueError("layout_values must hold one value per pixel of layout.needed_flat")
        shape = layout.shape
    else:
        shape = processed.shape[:2]
    n = rs.n
    if n == 0:
        empty = np.zeros((0, 2))
        return FrameReduction(tuple(methods), {m: empty.copy() for m in methods}, empty.copy(),
                              np.zeros((0, 2), dtype=np.int32), np.zeros((0, 2), dtype=np.int32), np.zeros((0, 2), dtype=np.int32))
    if layout is None:
        layout = build_layout(rs, affine, shape, exclusion_mode, block)
    elif layout.shape != (int(shape[0]), int(shape[1])) or layout.n_rois != n or layout.exclusion_mode != exclusion_mode:
        raise ValueError("the pixel layout was built for another image shape, ROI count or exclusion mode")
    if processed is None and tuple(methods) == ("mean",):  # the scan's case: same numbers, less memory traffic (see the function)
        return _reduce_mean_from_layout(rs, layout, layout_values, ignore, timers, whole_counts, mask_lookup)
    s_roi, s_flat, r_roi, r_flat = layout.sample_roi, layout.sample_flat, layout.ring_roi, layout.ring_flat
    t1 = clock()
    if processed is None:
        s_val = layout_values[layout.sample_pos]
        r_val = layout_values[layout.ring_pos]
    else:
        flat_image = processed.reshape(-1)
        s_val = flat_image[s_flat]
        r_val = flat_image[r_flat]
    s_ok = np.isfinite(s_val)
    r_ok = np.isfinite(r_val)
    if ignore is not None and ignore.shape == shape:
        flat_ignore = ignore.reshape(-1)
        s_in = ~flat_ignore[s_flat]
        r_in = ~flat_ignore[r_flat]
        n_nominal = np.stack((np.bincount(s_roi[s_in], minlength=n), np.bincount(r_roi[r_in], minlength=n)), axis=1)
        s_ok &= s_in
        r_ok &= r_in
    else:
        n_nominal = np.stack((layout.sample_count, layout.ring_count), axis=1)
    n_masked = np.stack((layout.sample_count, layout.ring_count), axis=1) - n_nominal  # the link between a mask and a ROI, kept per cell
    if not s_ok.all():  # skip the copies in the common case where every pixel counts
        s_roi, s_val = s_roi[s_ok], s_val[s_ok]
    if not r_ok.all():
        r_roi, r_val, r_flat = r_roi[r_ok], r_val[r_ok], r_flat[r_ok]
    n_valid = np.stack((np.bincount(s_roi, minlength=n), np.bincount(r_roi, minlength=n)), axis=1)
    s_off = np.concatenate(([0], np.cumsum(n_valid[:, SAMPLE])))
    r_off = np.concatenate(([0], np.cumsum(n_valid[:, REFERENCE])))
    r_xx = r_yy = None
    if "plane_fit" in methods:
        r_xx = (r_flat % shape[1]).astype(np.float64)
        r_yy = (r_flat // shape[1]).astype(np.float64)
    t2 = clock()

    s_mean, s_std = group_mean_std(s_val, s_roi, n)
    r_mean, r_std = group_mean_std(r_val, r_roi, n)
    std = np.stack((s_std, r_std), axis=1)
    t3 = clock()
    values = {m: np.full((n, 2), np.nan) for m in methods}
    for method in methods:
        out = values[method]
        if method == "mean":  # float64, all ROIs at once (see the module docstring); no per-ROI loop
            out[:] = _stored_means(n_valid, s_mean, r_mean)
            continue
        for i in range(n):
            if n_valid[i, SAMPLE] == 0:
                continue
            a0, a1, b0, b1 = s_off[i], s_off[i + 1], r_off[i], r_off[i + 1]
            if rs.is_ref[i] or n_valid[i, REFERENCE] == 0:  # the region alone (a reference ROI, or a sample with no ring pixels: its reference comes from a link, or it has none), reduced as the sample side of that method is (plane_fit's sample side is a plain mean)
                region = s_val[a0:a1]
                out[i, SAMPLE] = (
                    reduce_median(region) if method == "median" else reduce_trimmed_mean(region, trimmed_fraction) if method == "trimmed_mean"
                    else reduce_mean(region)
                )
                continue
            sample_value, reference_value = reduce_sample_and_reference(
                s_val[a0:a1], r_val[b0:b1], method, trimmed_mean_fraction=trimmed_fraction,
                reference_xx=None if r_xx is None else r_xx[b0:b1], reference_yy=None if r_yy is None else r_yy[b0:b1],
                sample_x=float(rs.cx[i]), sample_y=float(rs.cy[i]),
            )
            if np.isfinite(sample_value) and np.isfinite(reference_value):  # e.g. a plane fit with too few ring pixels
                out[i, SAMPLE], out[i, REFERENCE] = sample_value, reference_value
    t4 = clock()
    if timers is not None:
        for key, seconds in (
            ("find pixels (or cached layout)", t1 - t0), ("exclude + gather + validity", t2 - t1), ("mean + std", t3 - t2),
            (f"reduce {'+'.join(methods)}", t4 - t3),
        ):
            timers[key] = timers.get(key, 0.0) + seconds
    return FrameReduction(tuple(methods), values, std, n_valid.astype(np.int32), n_nominal.astype(np.int32), n_masked.astype(np.int32))
