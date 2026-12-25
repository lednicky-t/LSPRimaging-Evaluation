"""Pure background-model estimation (touches real pixels; the "estimate" half
of the estimate/apply split discussed in sketch §7 "Background") - ports the
background functions out of ``processing/preprocess.py`` (sketch §10's
``preprocess.py`` note) verbatim.

**Estimate/apply split**: ``flatten_background`` below now
computes the background estimate (and, on the binned+region path, the
scalar baseline) itself, then hands both to ``apply.apply_background()`` for
the actual subtract-recenter-clip - it no longer inlines that arithmetic.
Behavior is unchanged (verified byte-for-byte identical against the
pre-split inline version); this only moves the "cheap formula" half into its
own reusable function, per ``apply.py``'s docstring for why it isn't a
cached "model" object.

The ``mask_settings`` parameter below (``AreaRoiDetectionSettings``) is **no longer read** (Background tab audit B1):
the ignore mask used to reach the estimate only when its ``ignore_marked_pixels`` field was on, a field nothing in the app sets, so
the Background tab's "Exclude mask" did nothing. Now ``external_mask`` is excluded whenever it is given; the callers give it only with
"Exclude mask" on (`preprocess.py`). The parameter is kept so the many callers need no change.

**What is excluded (audit B2 and S1).** Only *sample* ROIs: a reference ROI is clean substrate, and cutting it out made
the estimate under it a guess from far away (synthetic, 150 px reference: ratio 0.776 instead of 0.797, truth 0.800). The exclusion
dilatation grows the excluded zone by a true disk (every pixel whose centre is within N px of an excluded pixel's centre), measured by
an exact distance transform; before, `binary_dilation` grew a diamond (20 px along the axes, 14 px along the diagonals) and was redone
for the whole mask on every frame. Both changed stored numbers: `analysis/scan_fingerprint.BACKGROUND_METHOD_VERSION`.

No Qt import allowed in this file (CLAUDE.md testing rule).
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from dataclasses import dataclass

import cv2
import numpy as np

from ...domain.roi_links import is_reference
from ...domain.roi_model import AreaRoi, AreaRoiDetectionSettings
from ...domain.roi_shapes import Circle, MaskShape, Rectangle, axis_extent, rectangle_signed_distance
from .apply import apply_background, apply_background_values


def flatten_background(
    image: np.ndarray,
    *,
    sigma_px: float,
    binning: int = 1,
    rois: list[AreaRoi] | None = None,
    mask_settings: AreaRoiDetectionSettings | None = None,
    external_mask: np.ndarray | None = None,
    region: tuple[int, int, int, int] | None = None,
    exclusion_dilation_px: int = 0,
    roi_exclusion: "RoiExclusion | np.ndarray | None" = None,
    weights_cache: "BackgroundWeightsCache | None" = None,
    outside_field: np.ndarray | None = None,
) -> np.ndarray:
    """Background-flatten `image` (divide by the background estimate, see
    `apply.apply_background`).

    `roi_exclusion`, if given, is the ROI part of the exclusion mask worked out beforehand: a `RoiExclusion` from
    `grown_roi_exclusion` (already grown by the dilatation, checked), or a plain array from `roi_exclusion_mask` (grown here,
    every call). It replaces `rois`. Passing it gives the same result as passing the ROIs, without rebuilding the mask (and
    its dilatation) for every frame. `weights_cache` (a `BackgroundWeightsCache`) reuses the part of the estimate
    that depends only on which pixels are valid; same result with or without it.

    The background estimate is always computed from the *whole* image (same
    cost/accuracy for TIFF and zarr - nothing about the estimate itself is
    scoped). When `region` (x0, y0, x1, y1) is given, only that region of the
    flattened result is returned.

    `exclusion_dilation_px` grows the combined ROI/mask exclusion zone by that
    many pixels (a disk: see the module docstring) before it's used to
    weight the background estimate. Exists because a mask or ROI boundary
    doesn't always land exactly on the true edge of the region it's meant to
    exclude (e.g. a hand-painted mask or a rotation-fill edge can have a
    stray transition pixel or two just outside it) - dilating gives a margin
    against that without requiring pixel-perfect masks. Purely a background
    estimation concern: it never touches the returned image's pixel values or
    any other computation.

    `outside_field` (bool, the image's shape): the pixels outside the frame's working field
    (`corrections/field_of_view.WorkingField.outside`), also left out of the estimate, **not** grown by the dilatation: it is an exact
    border, with its own margin.
    """
    image_f32 = image.astype(np.float32, copy=False)
    valid_mask = ~_combined_exclusion_mask(
        image, rois=rois, mask_settings=mask_settings, external_mask=external_mask,
        dilation_px=max(int(exclusion_dilation_px), 0), roi_exclusion=roi_exclusion, outside_field=outside_field,
    )
    background, baseline = _background_and_baseline(image_f32, valid_mask, sigma_px, binning, weights_cache=weights_cache)
    if region is not None:
        x0, y0, x1, y1 = region
        return apply_background(image_f32[y0:y1, x0:x1], background[y0:y1, x0:x1], baseline)
    return apply_background(image_f32, background, baseline)


def flatten_background_at(
    image: np.ndarray,
    flat_index: np.ndarray,
    *,
    sigma_px: float,
    binning: int = 1,
    rois: list[AreaRoi] | None = None,
    mask_settings: AreaRoiDetectionSettings | None = None,
    external_mask: np.ndarray | None = None,
    exclusion_dilation_px: int = 0,
    roi_exclusion: "RoiExclusion | np.ndarray | None" = None,
    weights_cache: "BackgroundWeightsCache | None" = None,
    outside_field: np.ndarray | None = None,
) -> np.ndarray:
    """`flatten_background(...)` at the pixels ``flat_index`` only (row-major indices): the estimate is still made from
    the whole frame (it needs it), only the final divide is skipped elsewhere. Bit-identical to
    ``flatten_background(...).reshape(-1)[flat_index]`` (pinned by a test).

    This runs once per frame of an analysis scan, so it saves passes over the whole frame: when the image is not float32
    (a camera frame), its float32 copy belongs to this call alone, so the pixels at ``flat_index`` are picked out of it
    first and then the excluded pixels are set to 0 in that same copy, which is then the estimate's masked image (instead
    of a second whole-frame copy). A float32 image is the caller's array and is never written to."""
    owned = image.dtype != np.float32  # then astype makes a new array that only this call holds
    image_f32 = image.astype(np.float32, order="C") if owned else image
    exclusion = _combined_exclusion_mask(
        image, rois=rois, mask_settings=mask_settings, external_mask=external_mask,
        dilation_px=max(int(exclusion_dilation_px), 0), roi_exclusion=roi_exclusion, outside_field=outside_field,
    )
    valid_mask = ~exclusion
    image_at = image_f32.reshape(-1)[flat_index]
    masked = None
    # With no valid pixel at all the estimate falls back to the median of the image's own values (`_fallback_level`),
    # so the image must then stay unzeroed: the ordinary masked copy is made instead.
    if owned and valid_mask.any():
        np.copyto(image_f32, np.float32(0.0), where=exclusion)
        masked = image_f32
    background, baseline = _background_and_baseline(image_f32, valid_mask, sigma_px, binning, weights_cache=weights_cache, masked=masked)
    return apply_background_values(image_at, background.reshape(-1)[flat_index], baseline)


def estimate_background_profile(
    image: np.ndarray,
    *,
    sigma_px: float,
    binning: int = 1,
    rois: list[AreaRoi] | None = None,
    mask_settings: AreaRoiDetectionSettings | None = None,
    external_mask: np.ndarray | None = None,
    region: tuple[int, int, int, int] | None = None,
    exclusion_dilation_px: int = 0,
    outside_field: np.ndarray | None = None,
) -> np.ndarray:
    """Estimate the smooth spatial background of `image`: at every pixel, the
    average of the nearby *valid* pixels (a Gaussian-weighted mean that skips
    the excluded ones), i.e. "what the surrounding substrate reads here" in
    the image's own intensity units. When `region` is given, only that
    (x0, y0, x1, y1) region is returned.
    """
    image_f32 = image.astype(np.float32, copy=False)
    valid_mask = ~_combined_exclusion_mask(
        image, rois=rois, mask_settings=mask_settings, external_mask=external_mask,
        dilation_px=max(int(exclusion_dilation_px), 0), outside_field=outside_field,
    )
    background = _profile_from_mask(image_f32, valid_mask, sigma_px, binning)
    if region is not None:
        x0, y0, x1, y1 = region
        return background[y0:y1, x0:x1]
    return background


def _profile_from_mask(image_f32: np.ndarray, valid_mask: np.ndarray, sigma_px: float, binning: int) -> np.ndarray:
    return _background_and_baseline(image_f32, valid_mask, sigma_px, binning, want_baseline=False)[0]


@dataclass(frozen=True)
class _WeightsPart:
    """The part of the estimate that depends only on the valid mask (and the shape, sigma, binning), not on the pixels."""

    denominator: np.ndarray  # blurred (binned) validity weights
    has_support: np.ndarray
    all_support: bool
    baseline_select: object  # what the baseline median is taken over (bool array, or slice(None))


def _weights_part(valid_mask: np.ndarray, shape: tuple[int, int], sigma: float, factor: int) -> _WeightsPart:
    weights = valid_mask.astype(np.float32, copy=False)
    if factor > 1:
        height, width = shape
        small_shape = (-(-width // factor), -(-height // factor))
        binned_weights = cv2.resize(weights, small_shape, interpolation=cv2.INTER_AREA)
        denominator = cv2.GaussianBlur(binned_weights, (0, 0), max(sigma / float(factor), 1.0), borderType=cv2.BORDER_REPLICATE)
        binned_valid = binned_weights > 0.5
        select: object = binned_valid if np.any(binned_valid) else slice(None)
    else:
        denominator = cv2.GaussianBlur(weights, (0, 0), sigma, borderType=cv2.BORDER_REPLICATE)
        select = valid_mask if np.any(valid_mask) else slice(None)
    has_support = denominator > 1e-6
    return _WeightsPart(denominator, has_support, bool(has_support.all()), select)


class BackgroundWeightsCache:
    """Reuses `_WeightsPart` between frames whose valid mask is the same: in an analysis run, every frame without an
    ignore mask has the same one (the ROI exclusion and the rotation's NaN corners do not change between frames). Keyed by
    the mask's *content* (a digest, then confirmed by comparing the masks), never by a label, so a wrong label cannot give
    a wrong result. Saves the weights' downsample and blur (~3 ms per 1 MP frame). Thread-safe; small LRU."""

    def __init__(self, max_entries: int = 8) -> None:
        self._max = max(int(max_entries), 1)
        self._items: OrderedDict = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def part(self, valid_mask: np.ndarray, sigma: float, factor: int) -> _WeightsPart:
        digest = hashlib.blake2b(np.packbits(valid_mask, axis=None).tobytes(), digest_size=16).digest()
        key = (digest, valid_mask.shape, float(sigma), int(factor))
        with self._lock:
            entry = self._items.get(key)
            if entry is not None and np.array_equal(entry[0], valid_mask):
                self._items.move_to_end(key)
                self.hits += 1
                return entry[1]
            self.misses += 1
        part = _weights_part(valid_mask, valid_mask.shape[:2], sigma, factor)
        with self._lock:
            self._items[key] = (valid_mask.copy(), part)
            while len(self._items) > self._max:
                self._items.popitem(last=False)
        return part


def _background_and_baseline(
    image_f32: np.ndarray,
    valid_mask: np.ndarray,
    sigma_px: float,
    binning: int,
    want_baseline: bool = True,
    weights_cache: BackgroundWeightsCache | None = None,
    masked: np.ndarray | None = None,
) -> tuple[np.ndarray, float]:
    """The full-resolution background estimate and the scalar baseline (the
    median background level over the valid pixels - the "typical white" that
    `apply_background` re-centres on).

    **cv2 fast path for `binning > 1`** - the same maths as the
    unbinned path below (cv2 full-resolution blur too), done on a reduced grid: area-average the
    image and the validity weights by `binning`, blur both with a Gaussian
    of `sigma / binning`, divide (weighted mean), upsample linearly. Measured
    on real 1269x742 frames at ~10x the speed of the previous scipy
    bin/blur/`ndimage.zoom` version with no loss on any quality metric (see
    `docs/background_method_study_2026-10-06.md`). The only differences are
    sub-pixel: cv2's grid is centre-aligned (the old `zoom` aligned corner
    pixels, shifting the estimate by up to half a bin) and cv2's kernel is
    truncated at ~3 sigma, not 4.

    The baseline comes from the already-computed small grid (the estimate has
    no structure finer than one bin, so this equals the full-resolution
    median to within noise) - no full-resolution median needed.

    The weights half (`_weights_part`) depends only on the valid mask and may come from `weights_cache`;
    the operations are the same either way, so the result is identical.

    `masked`, if given, is the float32 image with every pixel outside `valid_mask` already 0 (what this function would make
    with ``np.where``); `image_f32` must then still hold the original values at the valid pixels (the median fallback reads them).
    """
    sigma = max(float(sigma_px), 1.0)
    factor = max(int(binning), 1)
    height, width = image_f32.shape[:2]
    part = weights_cache.part(valid_mask, sigma, factor) if weights_cache is not None else _weights_part(valid_mask, (height, width), sigma, factor)
    if masked is None:
        masked = np.where(valid_mask, image_f32, 0.0).astype(np.float32, copy=False)
    if factor > 1:
        small_shape = (-(-width // factor), -(-height // factor))  # cv2 wants (w, h); ceil division
        binned_weighted = cv2.resize(masked, small_shape, interpolation=cv2.INTER_AREA)
        numerator = cv2.GaussianBlur(binned_weighted, (0, 0), max(sigma / float(factor), 1.0), borderType=cv2.BORDER_REPLICATE)
    else:
        numerator = cv2.GaussianBlur(masked, (0, 0), sigma, borderType=cv2.BORDER_REPLICATE)
    estimate = np.empty_like(numerator)
    np.divide(numerator, part.denominator, out=estimate, where=part.has_support)
    if not part.all_support:  # rare: only then is the (8 ms) median fallback needed
        estimate[~part.has_support] = _fallback_level(image_f32, valid_mask)
    background = cv2.resize(estimate, (width, height), interpolation=cv2.INTER_LINEAR) if factor > 1 else estimate
    if not want_baseline:
        return background, float("nan")
    baseline = float(np.median(estimate[part.baseline_select]))
    return background, baseline


def _fallback_level(image_f32: np.ndarray, valid_mask: np.ndarray) -> float:
    """Scalar stand-in used where a pixel's neighbourhood has no usable
    weight: the median of the valid pixels, else of any finite pixel, else NaN
    (nothing measured at all - the result is then NaN everywhere, never 0)."""
    if np.any(valid_mask):
        return float(np.median(image_f32[valid_mask]))
    finite = image_f32[np.isfinite(image_f32)]
    return float(np.median(finite)) if finite.size else float("nan")


EXCLUSION_MARGIN_FRACTION = 0.35
EXCLUSION_MARGIN_MIN_PX = 2.0


def exclusion_margin_px(half_thickness_px: float) -> float:
    """How far beyond a sample ROI's edge the estimate stays away: 35 % of the ROI's half-thickness (a circle's radius, half a rectangle's
    shorter side, a mask's deepest pixel from its edge), at least 2 px. For a circle this is the rule it always had: radius
    ``max(1.35 r, r + 2)``."""
    return max(EXCLUSION_MARGIN_FRACTION * float(half_thickness_px), EXCLUSION_MARGIN_MIN_PX)


def roi_exclusion_mask(
    image_shape: tuple[int, int],
    rois: list[AreaRoi] | None = None,
) -> np.ndarray:
    """Pixels near any **sample** ROI's aperture that the background estimate must not use (not grown by the dilatation).
    Reference ROIs are left in: they are clean substrate, exactly what the estimate should read (audit B2).
    Depends only on the ROI geometry and roles and the image shape (not on the pixel values or on the wavelength), so a run
    that analyses many frames can compute it once: see `grown_roi_exclusion`.

    Each sample ROI's **own shape** is excluded, grown by `exclusion_margin_px` (every pixel whose centre is within the margin of it):
    a circle as before (a larger circle), a rectangle its rectangle with rounded outer corners, a mask its pixels grown by a disk.
    A rectangle or mask used to exclude the circle of 1.35 x its reach (half diagonal) instead: around a long, narrow
    rectangle that took away the substrate on both sides of it, references included."""
    exclusion_mask = np.zeros(image_shape, dtype=bool)
    if not rois:
        return exclusion_mask
    height, width = image_shape[:2]
    for roi in rois:
        if is_reference(roi):
            continue
        shape = roi.shape
        cx, cy = float(roi.center_x), float(roi.center_y)
        if isinstance(shape, Circle):
            sample_radius = float(shape.diameter_px) / 2.0
            exclusion_radius = max(sample_radius * 1.35, sample_radius + 2.0)  # = r + exclusion_margin_px(r), written as it always was (bit-identical)
            radius_ceil = int(np.ceil(exclusion_radius))
            x0 = max(int(np.floor(cx)) - radius_ceil, 0)
            x1 = min(int(np.floor(cx)) + radius_ceil + 1, width)
            y0 = max(int(np.floor(cy)) - radius_ceil, 0)
            y1 = min(int(np.floor(cy)) + radius_ceil + 1, height)
            if x0 >= x1 or y0 >= y1:
                continue
            yy, xx = np.ogrid[y0:y1, x0:x1]
            distance_sq = (xx - cx) ** 2 + (yy - cy) ** 2
            exclusion_mask[y0:y1, x0:x1] |= distance_sq <= exclusion_radius**2
        elif isinstance(shape, Rectangle):
            margin = exclusion_margin_px(min(float(shape.width_px), float(shape.height_px)) / 2.0)
            reach_x = axis_extent(shape, along_x=True) / 2.0 + margin
            reach_y = axis_extent(shape, along_x=False) / 2.0 + margin
            x0, x1 = max(int(np.floor(cx - reach_x)), 0), min(int(np.ceil(cx + reach_x)) + 1, width)
            y0, y1 = max(int(np.floor(cy - reach_y)), 0), min(int(np.ceil(cy + reach_y)) + 1, height)
            if x0 >= x1 or y0 >= y1:
                continue
            yy, xx = np.mgrid[y0:y1, x0:x1]
            exclusion_mask[y0:y1, x0:x1] |= rectangle_signed_distance(xx.astype(np.float64), yy.astype(np.float64), cx, cy, shape) <= margin
        else:
            _exclude_mask_shape(exclusion_mask, shape)
    return exclusion_mask


def _exclude_mask_shape(exclusion_mask: np.ndarray, shape: MaskShape) -> None:
    """A mask ROI's pixels grown by `exclusion_margin_px` of its half-thickness (the largest distance of a mask pixel's centre from the
    nearest pixel outside, minus the half pixel to the edge), into ``exclusion_mask`` (in place)."""
    pixels = np.asarray(shape.mask.mask, dtype=bool)
    if not pixels.any():
        return
    inside = cv2.distanceTransform(np.pad(pixels, 1).astype(np.uint8), cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    margin = exclusion_margin_px(max(float(inside.max()) - 0.5, 0.5))
    pad = int(np.ceil(margin)) + 1
    padded = np.pad(pixels, pad)
    outside = cv2.distanceTransform((~padded).astype(np.uint8), cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    grown = outside <= margin  # (mask pixels are at distance 0)
    top, left = int(shape.mask.y0) - pad, int(shape.mask.x0) - pad
    height, width = exclusion_mask.shape[:2]
    y0, x0 = max(top, 0), max(left, 0)
    y1, x1 = min(top + grown.shape[0], height), min(left + grown.shape[1], width)
    if y0 >= y1 or x0 >= x1:
        return
    exclusion_mask[y0:y1, x0:x1] |= grown[y0 - top:y1 - top, x0 - left:x1 - left]


_roi_exclusion_mask = roi_exclusion_mask  # the old private name, still used in docs and tools


def grow_exclusion(mask: np.ndarray, dilation_px: int) -> np.ndarray:
    """`mask` grown by a disk of `dilation_px`: every pixel whose centre is within `dilation_px` of a True pixel's centre. An exact
    Euclidean distance transform (OpenCV's precise mask; equal to scipy's `distance_transform_edt`, pinned by a test), ~5 ms per
    1 MP frame whatever the size. Growing a union equals the union of the grown parts, which is what lets the ROI part be grown once
    per run (`grown_roi_exclusion`). Returns `mask` itself when there is nothing to grow."""
    dilation = max(int(dilation_px), 0)
    if dilation == 0 or not mask.any():
        return mask
    distance = cv2.distanceTransform((~mask).astype(np.uint8), cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    return distance <= float(dilation)


@dataclass(frozen=True)
class RoiExclusion:
    """The ROI part of the exclusion mask, already grown by `dilation_px`, for a run that analyses many frames (made by
    `grown_roi_exclusion`). Carries its dilatation so that a mask grown for other settings is refused, not silently used."""

    mask: np.ndarray
    dilation_px: int


def grown_roi_exclusion(image_shape: tuple[int, int], rois: list[AreaRoi] | None, dilation_px: int) -> RoiExclusion:
    """`roi_exclusion_mask` grown by the dilatation, once; pass it to `flatten_background` / `apply_preprocessing` as ``roi_exclusion``."""
    dilation = max(int(dilation_px), 0)
    mask = grow_exclusion(roi_exclusion_mask(image_shape, rois), dilation)
    mask.setflags(write=False)  # shared between frames (and threads); the flatten never writes into it
    return RoiExclusion(mask, dilation)


def _combined_exclusion_mask(
    image: np.ndarray,
    *,
    rois: list[AreaRoi] | None = None,
    mask_settings: AreaRoiDetectionSettings | None = None,
    external_mask: np.ndarray | None = None,
    dilation_px: int = 0,
    roi_exclusion: RoiExclusion | np.ndarray | None = None,
    outside_field: np.ndarray | None = None,
) -> np.ndarray:
    """Every pixel the estimate must not use, grown by `dilation_px`: the sample ROIs, the ignore mask (`external_mask`, whenever given;
    `mask_settings` is not read, see the module docstring) and the pixels with no value; then, not grown, the pixels outside the working
    field (`outside_field`, whenever given and of the image's shape: see `flatten_background`). The ROI part and the per-frame part are grown
    separately (same result: growing distributes over a union), so the ROI part can come grown from the caller.

    An integer image has no NaN, so its "no value" check is skipped. With nothing per frame to add, the ROI part itself is
    returned, which may be the caller's shared (read-only) array: callers only read the result, never write into it."""
    dilation = max(int(dilation_px), 0)
    shape = image.shape[:2]
    if isinstance(roi_exclusion, RoiExclusion):
        # Worked out by the caller with `grown_roi_exclusion`; `rois` is then not looked at. A mask of another size or grown for another
        # dilatation must fail loudly: using it would exclude the wrong pixels.
        if roi_exclusion.mask.shape != shape:
            raise ValueError(f"roi_exclusion has shape {roi_exclusion.mask.shape}, the image {shape}")
        if roi_exclusion.dilation_px != dilation:
            raise ValueError(f"roi_exclusion was grown by {roi_exclusion.dilation_px} px, the settings say {dilation} px")
        roi_part = roi_exclusion.mask
    elif roi_exclusion is not None:
        if roi_exclusion.shape != shape:
            raise ValueError(f"roi_exclusion has shape {roi_exclusion.shape}, the image {shape}")
        roi_part = grow_exclusion(np.asarray(roi_exclusion, dtype=bool), dilation)
    else:
        roi_part = grow_exclusion(roi_exclusion_mask(shape, rois), dilation)
    # Pixels with no measurement (NaN - e.g. created by rotation) are always
    # excluded, independent of the toggles: they carry no value, so they can
    # neither pull on the local average nor be averaged into it.
    frame_part = None if np.issubdtype(image.dtype, np.integer) else ~np.isfinite(image)
    if external_mask is not None:
        candidate = np.asarray(external_mask, dtype=bool)
        if candidate.shape == shape:  # a mask of another size is no mask of this frame
            frame_part = candidate if frame_part is None else frame_part | candidate
    combined = roi_part if frame_part is None else roi_part | grow_exclusion(frame_part, dilation)
    if outside_field is not None:
        outside = np.asarray(outside_field, dtype=bool)
        if outside.shape != shape:
            raise ValueError(f"outside_field has shape {outside.shape}, the image {shape}")
        combined = combined | outside
    return combined
