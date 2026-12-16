"""Pure raster mask-editing math: threshold/contrast candidate generation,
morphology, candidate merging, and the mask blob a displayed blob stands for.

2026-12-16 (`docs/mask_tab_audit_2026-12-16.md`): the brush stamp (`brush_stamp_bounds`, `apply_brush_stamp`), the old value-range
`create_histogram_mask` and `morphology_changed_pixels` were removed; nothing called them since the selection tools took over painting,
Select by value and Modify selection (the brush paints a selection, `panels/image/selection_modify.py`).

**Renamed from `creation.py` (2026-09-21)**, per a design conversation with
the maintainer: this isn't just "how MaskModule builds its own candidate
masks" - every function here is a plain array-in-array-out operation with
no dependency on `MaskModule`, `MaskSettings`, or anything Mask-specific
(the contrast functions below take scalar parameters directly,
not a `MaskSettings` object, specifically so a caller with no `MaskSettings`
instance - e.g. a future ROI mask-drawing command - can use them too). The
maintainer's own framing: these are "raster tools/editor" functions in the
sense Photoshop/Gwyddion use the term (threshold, morphology, freehand
paint), not owned by any one consumer.

**The intended shared consumers**: `MaskModule`'s whole-image raw-pixel-
space ignore mask, and (not built yet) `RoiToolbox`'s per-ROI arbitrary
mask geometry (`MaskShape.mask` of `AreaRoi.shape`, a `RoiMask` -
`domain/roi_model.py`). Both are "a raster canvas authored once, edited with these
same tools" - they differ only in size (full image vs. a small cropped
bounding box) and in what happens *after* an edit (both are meant to be forward-warped through
`CorrectionsModule.warp_mask()` per frame at use time - already built
for the ignore mask, flagged as a real, scoped future task for `RoiMask` in
`roi/rasterize.py`'s own docstring).

No Qt import allowed in this file (CLAUDE.md testing rule).
"""

from __future__ import annotations

import numpy as np
from scipy import ndimage


def _normalized_gaussian(image: np.ndarray, valid: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian smoothing over valid pixels only (normalized convolution), so
    a NaN pixel neither spreads nor pulls on its neighbours. Pixels with no
    valid neighbourhood come out NaN. (Kept local: Mask and Chromatic are
    independent modules, see CLAUDE.md.)"""
    values = np.where(valid, image, 0.0).astype(np.float32, copy=False)
    numerator = ndimage.gaussian_filter(values, sigma=sigma, mode="nearest")
    denominator = ndimage.gaussian_filter(valid.astype(np.float32), sigma=sigma, mode="nearest")
    out = np.full(image.shape, np.nan, dtype=np.float32)
    np.divide(numerator, denominator, out=out, where=denominator > 1e-3)
    return out


# Which side of the local background `create_relative_contrast_mask` selects (2026-11-16, maintainer: the toolbar's Threshold has two modes,
# brighter and darker, switched by the wheel over its icon; "both" is what the tool did before and what the Mask tab's callers still get).
SIDE_BOTH = "both"
SIDE_BRIGHTER = "brighter"
SIDE_DARKER = "darker"
SIDES = (SIDE_BOTH, SIDE_BRIGHTER, SIDE_DARKER)


def relative_deviation(image: np.ndarray, *, sigma_px: float) -> np.ndarray:
    """How far each pixel is from its own local (Gaussian-blurred) background, as a share of that background: ``(pixel - background) /
    background``, float32; positive = brighter than the background, negative = darker, NaN where the pixel has no value.

    **The slow half** of `create_relative_contrast_mask` (the blur: 0.2 to 4 s on a 1.2 MP plane, depending on sigma); it depends on the
    image and the sigma only, not on the threshold, so the toolbar's live preview keeps it (`image_tools/mask_candidates.py` `PlaneCache`) and
    only repeats `relative_deviation_mask` (milliseconds) while the threshold is dragged."""
    sigma = max(float(sigma_px), 1.0)
    image_f32 = image.astype(np.float32, copy=False)
    valid = np.isfinite(image_f32)
    profile = _normalized_gaussian(image_f32, valid, sigma)
    safe_profile = np.maximum(profile, 1e-6)
    return (image_f32 - safe_profile) / safe_profile


def relative_deviation_mask(deviation: np.ndarray, *, threshold_fraction: float, side: str = SIDE_BOTH) -> np.ndarray:
    """The pixels of a `relative_deviation` plane that pass `threshold_fraction` (0.18 = 18 % of the background): ``brighter`` = more than that
    above the background, ``darker`` = more than that below it, ``both`` = either. A pixel without a value (NaN) is never selected."""
    if side not in SIDES:
        raise ValueError(f"unknown side {side!r}: expected one of {SIDES}")
    fraction = max(float(threshold_fraction), 0.0)
    # NaN compares False, so pixels without a value are never marked.
    with np.errstate(invalid="ignore"):
        if side == SIDE_BRIGHTER:
            return deviation >= fraction
        if side == SIDE_DARKER:
            return deviation <= -fraction
        return np.abs(deviation) >= fraction


def create_relative_contrast_mask(
    image: np.ndarray,
    *,
    sigma_px: float,
    threshold_fraction: float,
    side: str = SIDE_BOTH,
) -> np.ndarray:
    """Mask pixels whose intensity deviates from their own local
    (Gaussian-blurred) background by more than `threshold_fraction` of that
    background's value - catches bright/dark features regardless of the
    image's overall intensity level, unlike a fixed absolute threshold.
    `side` says which way: ``"both"`` (the default, as before), ``"brighter"``
    or ``"darker"`` than the background. The two halves are
    `relative_deviation` (blur) and `relative_deviation_mask` (compare)."""
    deviation = relative_deviation(image, sigma_px=sigma_px)
    return relative_deviation_mask(deviation, threshold_fraction=threshold_fraction, side=side)


def create_local_contrast_mask(
    image: np.ndarray,
    *,
    sigma_px: float,
    z_threshold: float,
) -> np.ndarray:
    """Mask pixels whose intensity is more than `z_threshold` local standard
    deviations away from their own local (Gaussian-blurred) mean - a local
    z-score threshold, more sensitive to sharp features in a noisy/textured
    background than `create_relative_contrast_mask`'s plain ratio."""
    sigma = max(float(sigma_px), 1.0)
    image_f32 = image.astype(np.float32, copy=False)
    valid = np.isfinite(image_f32)
    local_mean = _normalized_gaussian(image_f32, valid, sigma)
    local_sq_mean = _normalized_gaussian(image_f32 * image_f32, valid, sigma)
    local_var = np.maximum(local_sq_mean - local_mean * local_mean, 0.0)
    local_std = np.sqrt(local_var)
    threshold = max(float(z_threshold), 0.1)
    with np.errstate(invalid="ignore"):
        z_score = np.abs(image_f32 - local_mean) / np.maximum(local_std, 1e-6)
        return z_score >= threshold


def apply_morphology_to_mask(mask: np.ndarray, operation: str, radius_px: int) -> np.ndarray:
    """Apply a morphological operation (`"erode"`/`"dilate"`/`"open"`/
    `"close"`) to `mask`. Unknown `operation` returns `mask` unchanged."""
    radius = max(int(radius_px), 1)
    struct_elem = ndimage.generate_binary_structure(2, 1)
    if operation == "erode":
        return ndimage.binary_erosion(mask, structure=struct_elem, iterations=radius)
    elif operation == "dilate":
        return ndimage.binary_dilation(mask, structure=struct_elem, iterations=radius)
    elif operation == "open":
        return ndimage.binary_opening(mask, structure=struct_elem, iterations=radius)
    elif operation == "close":
        return ndimage.binary_closing(mask, structure=struct_elem, iterations=radius)
    else:
        return mask


def connected_grain(mask: np.ndarray, row: int, col: int, *, diagonal: bool = True) -> np.ndarray | None:
    """The "grain" of `mask` that contains pixel (`row`, `col`): all the masked pixels connected to it through masked neighbours
    (2026-10-29, for the Mask tab's Eraser, retired 2026-11-16: nothing calls it now; kept, with its tests, as the base of a possible
    "mask grain" wand method). ``diagonal=True`` (the default) counts the four diagonal neighbours too (8-connected),
    so two squares touching only at a corner are one grain; ``False`` needs a shared edge (4-connected). ``None`` when the pixel is
    not masked or lies outside the array. The result is a new boolean array of the same shape; `mask` is not changed."""
    mask = np.asarray(mask, dtype=bool)
    if not (0 <= row < mask.shape[0] and 0 <= col < mask.shape[1]) or not mask[row, col]:
        return None
    labels, _count = ndimage.label(mask, structure=np.ones((3, 3), dtype=bool) if diagonal else ndimage.generate_binary_structure(2, 1))
    return labels == labels[row, col]


def merge_mask_candidate(current: np.ndarray, candidate: np.ndarray, *, subtract: bool) -> np.ndarray:
    """Combine a freshly-computed candidate mask into an existing one -
    `subtract=False` ORs it in (add to the mask), `subtract=True` ANDs out
    the candidate's pixels (erase from the mask). Non-mutating."""
    if subtract:
        return np.logical_and(current, ~candidate)
    return np.logical_or(current, candidate)


def fill_mask_holes(mask: np.ndarray) -> np.ndarray:
    """`mask` with every hole filled: the background pixels that cannot reach the border of the array through background pixels
    (4-connected) become part of the mask (a ring becomes a disk). Non-mutating. 2026-11-15: for the selection's Fill holes."""
    return ndimage.binary_fill_holes(np.asarray(mask, dtype=bool))


def blob_in_mask(mask: np.ndarray, footprint: np.ndarray) -> np.ndarray:
    """The pixels of `mask` that make up the blob whose raw footprint is `footprint`: the footprint grown by one pixel (8 neighbours),
    kept only where `mask` is set. For the image's "Remove blob" (2026-12-16, `docs/mask_tab_audit_2026-12-16.md`): the blob is found on
    the displayed picture and mapped back to raw pixels (`preprocess.area_selection_to_raw`). Under a rotation some raw mask pixels at
    its edge are drawn by no displayed pixel, so the mapped footprint misses them and they stayed behind as specks nobody can see. The
    one-pixel growth takes them: probe over ~290 blobs per angle, none left and at most one pixel of another blob taken up to 5 degrees.

    Only the footprint's bounding box (plus a pixel) is computed. Returns a new full-size boolean array; neither input is changed."""
    mask = np.asarray(mask, dtype=bool)
    footprint = np.asarray(footprint, dtype=bool)
    out = np.zeros(mask.shape, dtype=bool)
    rows = np.flatnonzero(footprint.any(axis=1))
    if rows.size == 0:
        return out
    cols = np.flatnonzero(footprint.any(axis=0))
    y0, y1 = max(int(rows[0]) - 1, 0), min(int(rows[-1]) + 2, mask.shape[0])
    x0, x1 = max(int(cols[0]) - 1, 0), min(int(cols[-1]) + 2, mask.shape[1])
    grown = ndimage.binary_dilation(footprint[y0:y1, x0:x1], structure=np.ones((3, 3), dtype=bool))
    out[y0:y1, x0:x1] = grown & mask[y0:y1, x0:x1]
    return out
