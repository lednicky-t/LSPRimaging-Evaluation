"""Pure function composing Geometry + Mask + Background into one processed
image (sketch §10: "ports processing/preprocess.py mostly as-is") - ports
``apply_preprocessing`` out of ``processing/preprocess.py`` verbatim, apart
from splitting its single ``settings: PreprocessingSettings`` parameter into
``geometry_settings``/``background_settings`` (see ``geometry/model.py``'s
docstring for why that split exists). Chromatic correction is not threaded
through here: the ported function never read any ``chromatic_*`` field, so
there was nothing to split out for it - chromatic warping happens elsewhere
(``ChromaticModule.affine_for``/``warp_mask``), not inside this pipeline.

**Real placeholder mismatch caught during the port**: the
scaffold's guessed function here was ``preprocess_image(raw_image, *,
geometry_settings, mask, chromatic_affine, background_model)`` - a name and
shape nothing in the app actually calls. The real, widely-used function is
``apply_preprocessing`` with the signature below (see e.g.
``gui/analysis_tasks.py``, ``gui/main_window.py`` on ``develop``/``main``).

No Qt import allowed in this file (CLAUDE.md testing rule).
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections import OrderedDict

import cv2
import numpy as np

from ..domain.roi_model import AreaRoi, AreaRoiDetectionSettings
from .background.estimate import (
    BackgroundWeightsCache,
    RoiExclusion,
    estimate_background_profile,
    flatten_background,
    flatten_background_at,
)
from .background.model import BackgroundSettings
from .chromatic.warp import warp_boolean_mask_affine
from .corrections.field_of_view import WorkingField, data_box_of
from .geometry.model import GeometrySettings
from .geometry.transform import (
    apply_spatial_mask,
    apply_spatial_preprocessing,
    geometry_cache_key,
    raw_pixels_drawn,
    raw_to_processed_affine_xy,
    spatial_output_shape,
)

_LOGGER = logging.getLogger(__name__)

# Resolved ignore masks, newest last. One frame render resolves the same mask
# for the mask tint (GUI thread), the renderer (worker thread) and the
# Histogram (GUI thread); the key is the mask's *content*, so the repeats cost a
# hash (~1 ms) instead of a rotation. Few entries: a mask is one full plane.
_RESOLVED_MASK_CACHE_SIZE = 6
_resolved_mask_cache: OrderedDict[tuple, np.ndarray | None] = OrderedDict()
_resolved_mask_lock = threading.Lock()

# The rotated / flipped / cropped mask *before* the chromatic warp (testing8). The warp differs for
# every wavelength, so while the slideshow plays each frame is a miss of the cache above; the spatial part of that
# miss (~2.6 ms of ~7.5) is the same for all of them and is kept here. Two entries: the current geometry, and the
# crop-less one a preview tool asks for.
_SPATIAL_MASK_CACHE_SIZE = 2
_spatial_mask_cache: OrderedDict[tuple, np.ndarray] = OrderedDict()


def resolve_external_mask(
    authored_mask: np.ndarray | None,
    geometry_settings: GeometrySettings,
    warp_affine: np.ndarray | None = None,
    *,
    content_key: bytes | None = None,
) -> np.ndarray | None:
    """Turn an ignore mask **as authored** (raw image space, per
    `MaskModule.resolve_mask_source`) into the processed-space mask that
    `apply_preprocessing` should be handed as its `external_mask`.

    Two steps, and the order is the whole point (see the 2026-09-23 build
    log entry): crop/rotate/flip the mask exactly as the image itself will
    be transformed, *then* apply the chromatic warp - because the chromatic
    affine is expressed in **processed** image space, so warping a
    raw-space mask with it lands the mask somewhere meaningless whenever a
    crop or rotation is active.

    `warp_affine` is `ChromaticModule.affine_between(authored_frame, frame)`
    and is only needed when the mask was authored at a different frame than
    the one being rendered; `None` means no re-registration, which is the
    common case. Taken as a plain matrix rather than this module reaching
    into `ChromaticModule`, the same one-directional convention
    `roi/rasterize.py` follows.

    Lives here, rather than privately inside `analysis/tasks.py` where it
    started, so the Image panel renders against exactly the mask analysis
    computes against - the two agreeing by construction rather than by two
    call sites happening to stay in step.

    **Cached by content** and returned read-only: the same mask
    is resolved up to three times per displayed frame, twice on the GUI thread
    (~120 ms each with a rotation before the OpenCV rotation, ~7 ms after).
    Copy before writing to the result.

    ``content_key``: a digest of exactly these pixels that the caller already has (the scan plan has one for each of its few hundred
    masks), used as the cache key instead of hashing the plane again (~0.25 ms per 1 MP mask). Only a key that identifies the pixels may be passed;
    it names the entry in the same cache, so a caller that passes one and a caller that does not never find each other's entries (a repeat is
    only a miss, never a wrong mask)."""
    if authored_mask is None:
        return None
    authored = np.ascontiguousarray(authored_mask, dtype=bool)
    spatial_key = (
        authored.shape,
        content_key if content_key is not None else hashlib.blake2b(np.packbits(authored), digest_size=16).digest(),  # 8x fewer bytes to hash
        geometry_cache_key(geometry_settings),
    )
    key = (*spatial_key, None if warp_affine is None else np.asarray(warp_affine, dtype=np.float64).tobytes())
    with _resolved_mask_lock:
        if key in _resolved_mask_cache:
            _resolved_mask_cache.move_to_end(key)
            return _resolved_mask_cache[key]
        spatial = _spatial_mask_cache.get(spatial_key)
        if spatial is not None:
            _spatial_mask_cache.move_to_end(spatial_key)
    if spatial is None:
        spatial = apply_spatial_mask(authored, geometry_settings)
        spatial.setflags(write=False)  # shared between callers and threads: read-only
        with _resolved_mask_lock:
            _spatial_mask_cache[spatial_key] = spatial
            while len(_spatial_mask_cache) > _SPATIAL_MASK_CACHE_SIZE:
                _spatial_mask_cache.popitem(last=False)
    mask = spatial if warp_affine is None else warp_boolean_mask_affine(spatial, warp_affine, extend_edges=True)
    mask.setflags(write=False)
    with _resolved_mask_lock:
        _resolved_mask_cache[key] = mask
        while len(_resolved_mask_cache) > _RESOLVED_MASK_CACHE_SIZE:
            _resolved_mask_cache.popitem(last=False)
    return mask


def histogram_highlight_region(
    processed_image: np.ndarray, min_value: float | None, max_value: float | None
) -> np.ndarray:
    """The finite pixels of the displayed image whose value lies in ``[min_value, max_value]`` (the Histogram panel's highlight
    range), in **displayed** space: what the toolbar's "Select by value" turns into a selection. Either bound may be ``None``
    (open on that side); both ``None`` selects nothing."""
    if min_value is None and max_value is None:
        return np.zeros(processed_image.shape, dtype=bool)
    selection = np.isfinite(processed_image)
    if min_value is not None:
        selection &= processed_image >= float(min_value)
    if max_value is not None:
        selection &= processed_image <= float(max_value)
    return selection


def area_selection_to_raw(
    region: np.ndarray,
    raw_shape: tuple[int, int],
    geometry_settings: GeometrySettings,
) -> np.ndarray:
    """A displayed-space boolean *region* (``True`` = editable, e.g.
    ``AreaSelectionModule.mask``) mapped into a **raw-space** mask, the space
    mask edits are authored in. Returns an all-False raw mask when `region`
    is not the shape of the displayed image (the geometry changed between the
    last render and this call).

    **The selection is copied as it is, with no morphology** (maintainer):
    without a rotation the result is exactly the region, pixel
    for pixel (flip and crop included), including the outermost row and
    columns. Closing a mask is something the user does with the Close tool.

    **No holes under a rotation (`docs/mask_tab_audit_2026-12-16.md`
    B2, maintainer: "fix all").** Until then each *displayed* pixel was pushed
    onto its nearest raw pixel, and the raw pixels that no displayed pixel
    shows were never hit: 1-pixel holes, bunched on seams where the canvas
    grows by a pixel (0.045 deg, 900 x 1300: 165 holes over the image, 22 in
    one 12 px particle), i.e. unmasked pixels inside a masked particle. Now:

    - a raw pixel the display draws (`transform.raw_pixels_drawn`, the
      display's own rounding) is selected when a displayed pixel drawn from
      it is: what you see is what is stored, and "Selection from mask" then
      Replace gives the same mask back;
    - a raw pixel no displayed pixel draws takes the value of the displayed
      pixel it lands on (pulled, `raw_to_processed_affine_xy`): no holes.

    A selection over the empty corners a rotation adds no longer marks raw
    *edge* pixels (the old push clamped those onto the edge). Raw pixels the
    displayed image does not show (cropped away) are never editable.

    Only the raw pixels under the region's bounding box are computed (plus a
    pixel): a 60 px selection on a rotated 2048 x 2048 frame cost 72 ms
    through the full-image coordinate maps, under 1 ms now; a near-full one
    ~140 -> ~1 ms (audit P1)."""
    region = np.asarray(region, dtype=bool)
    raw_h, raw_w = int(raw_shape[0]), int(raw_shape[1])
    raw_mask = np.zeros((raw_h, raw_w), dtype=bool)
    if region.ndim != 2 or region.shape != spatial_output_shape((raw_h, raw_w), geometry_settings):
        return raw_mask
    rows = np.flatnonzero(region.any(axis=1))
    if rows.size == 0:
        return raw_mask
    cols = np.flatnonzero(region.any(axis=0))
    forward = np.vstack([np.asarray(raw_to_processed_affine_xy((raw_h, raw_w), geometry_settings), dtype=np.float64), [0.0, 0.0, 1.0]])
    backward = np.linalg.inv(forward)
    # The raw box that can land on the region: its displayed box (half a pixel out, for the rounding) carried back to raw.
    x_lo, x_hi, y_lo, y_hi = cols[0] - 1.0, cols[-1] + 1.0, rows[0] - 1.0, rows[-1] + 1.0
    corners = backward[:2] @ np.array([[x_lo, x_hi, x_lo, x_hi], [y_lo, y_lo, y_hi, y_hi], [1.0, 1.0, 1.0, 1.0]])
    x0, x1 = max(int(np.floor(corners[0].min())), 0), min(int(np.ceil(corners[0].max())), raw_w - 1)
    y0, y1 = max(int(np.floor(corners[1].min())), 0), min(int(np.ceil(corners[1].max())), raw_h - 1)
    if x0 > x1 or y0 > y1:
        return raw_mask
    # OpenCV's inverse warp is the pull itself: each output (raw) pixel takes the region's pixel nearest to where it lands (the same
    # nearest-pixel rule `apply_spatial_mask` draws the mask with). The matrix is shifted so the output starts at the box's corner;
    # outside the displayed image is 0. ~1 ms for a near-full 2048 x 2048 selection (numpy fancy indexing: ~100 ms); exact for flips
    # and crops (whole-pixel coordinates).
    box_matrix = forward[:2].copy()
    box_matrix[:, 2] += box_matrix[:, :2] @ np.array([float(x0), float(y0)])
    pulled = cv2.warpAffine(
        np.ascontiguousarray(region).view(np.uint8), box_matrix, (x1 - x0 + 1, y1 - y0 + 1),
        flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_CONSTANT, borderValue=0,
    )
    drawn_map = raw_pixels_drawn((raw_h, raw_w), geometry_settings)
    if drawn_map is None:  # no rotation: the pull is exact, every kept raw pixel is shown by one displayed pixel
        raw_mask[y0 : y1 + 1, x0 : x1 + 1] = pulled.view(bool)
        return raw_mask
    # Under a rotation: a raw pixel the display draws takes what the user sees there (every displayed pixel drawn from it, the display's
    # own rounding), so "Selection from mask" then Replace gives the mask back; only the raw pixels no displayed pixel draws take the
    # pulled value, which fills what were holes.
    drawn_from, drawn = drawn_map
    window = (slice(int(rows[0]), int(rows[-1]) + 1), slice(int(cols[0]), int(cols[-1]) + 1))
    shown = drawn_from[window][region[window]]
    raw_mask.reshape(-1)[shown[shown >= 0]] = True
    unseen = ~drawn[y0 : y1 + 1, x0 : x1 + 1]
    raw_mask[y0 : y1 + 1, x0 : x1 + 1] |= pulled.view(bool) & unseen
    return raw_mask


def estimate_background_image(
    image: np.ndarray,
    geometry_settings: GeometrySettings,
    background_settings: BackgroundSettings,
    rois: list[AreaRoi] | None = None,
    mask_settings: AreaRoiDetectionSettings | None = None,
    external_mask: np.ndarray | None = None,
    fast_rotation: bool = False,
    working_field: WorkingField | None = None,
) -> np.ndarray:
    """The smooth background estimate itself (what `apply_preprocessing`
    subtracts), for display: same rotate/flip/crop, same exclusion gating,
    same `estimate_background_profile` call as the flatten path - so the
    picture shows exactly the surface that would be removed. Works whether or
    not flattening is switched on (the sigma/bin/exclusion settings are all
    that matter), matching the stable app's "Profile" view. `fast_rotation`, `working_field`: as in `apply_preprocessing`.
    A pixel without a value in the frame (NaN: an export's no-data border, rotation corners) is NaN in the estimate too: the estimate is
    defined there, but showing it would draw a picture larger than the measured frame."""
    processed = apply_spatial_preprocessing(image, geometry_settings, fast=fast_rotation)
    processed_exclusion_mask = None
    if external_mask is not None:
        candidate = np.asarray(external_mask, dtype=bool)
        if candidate.shape == processed.shape[:2]:
            processed_exclusion_mask = candidate
    estimate = estimate_background_profile(
        processed,
        sigma_px=float(background_settings.flatten_background_sigma_px),
        binning=max(int(background_settings.flatten_background_binning), 1),
        rois=rois if background_settings.flatten_background_exclude_area_rois else None,
        mask_settings=mask_settings if background_settings.flatten_background_exclude_mask else None,
        external_mask=processed_exclusion_mask if background_settings.flatten_background_exclude_mask else None,
        exclusion_dilation_px=int(background_settings.flatten_background_exclusion_dilation_px),
        outside_field=_outside_field(working_field, background_settings, processed),
    )
    if processed.dtype.kind == "f":
        estimate = np.where(np.isfinite(processed), estimate, np.float32(np.nan)).astype(estimate.dtype, copy=False)
    return estimate


def apply_preprocessing(
    image: np.ndarray,
    geometry_settings: GeometrySettings,
    background_settings: BackgroundSettings,
    rois: list[AreaRoi] | None = None,
    mask_settings: AreaRoiDetectionSettings | None = None,
    external_mask: np.ndarray | None = None,
    region: tuple[int, int, int, int] | None = None,
    skip_crop: bool = False,
    log_stage_timing: bool = False,
    roi_exclusion: RoiExclusion | np.ndarray | None = None,
    weights_cache: BackgroundWeightsCache | None = None,
    fast_rotation: bool = False,
    working_field: WorkingField | None = None,
) -> np.ndarray:
    """Rotate/flip/crop, then optionally flatten the background.

    `fast_rotation` (display while the slideshow plays, nothing else): bilinear rotation
    instead of Lanczos4 (`geometry/transform.py` `apply_spatial_preprocessing`).

    `roi_exclusion` (analysis runs, the display): the ROI part of the background exclusion mask, built and grown by the
    dilatation once with `background.estimate.grown_roi_exclusion(processed_shape, rois, dilation_px)` instead of once per
    frame. It stands in for `rois` (same result) and is used under the same condition as `rois`: only when
    `flatten_background_exclude_area_rois` is on. Its shape must be the processed (rotated, flipped, cropped) image's, and its
    dilatation the settings' (both checked).
    `weights_cache` (analysis runs): reuses the valid-mask part of the background estimate between frames; same result.
    `working_field` (`corrections/field_of_view.py`): the frame's working field under the chromatic correction; the pixels outside it are
    left out of the background estimate too, under the same condition as the ignore mask (only with "Exclude mask" on: without it the
    border's features are in the estimate at every wavelength anyway). Not with `skip_crop` (its matrices are in the cropped image's space).

    **Never writes a number into a pixel it did not measure.** Pixels the
    rotation creates are NaN (see `geometry/transform.py`) and stay NaN
    through this whole function. The ignore mask (`external_mask`, already
    in processed space - see `resolve_external_mask`) does **not** alter the
    image at all: it is a selection that each consumer applies for itself
    (here: it only keeps those pixels out of the background estimate, and
    only when `mask_settings`/the exclude-mask toggle say so).

    `region` (x0, y0, x1, y1), if given, only affects what's *returned* -
    the rotate/flip/crop step always runs on the whole image (spatial
    alignment and, when background flattening is on, the background
    estimate itself both need full-image context regardless of region). When
    background flattening is on, `region` is passed through to
    flatten_background to skip materializing/upsampling values nobody reads;
    otherwise the full processed image is just sliced before returning.

    `skip_crop`, if set, applies rotation/flip as usual but skips the final
    crop slice - used for the live display while the crop/rotate tool is
    open, so the crop rectangle is always drawn over the same rotated/flipped
    canvas its coordinates are defined against (see the CLAUDE.md pitfall on
    `image_tools_enabled`: getting this canvas wrong is what causes crop
    settings to compound into an over-cropped image on session restore).

    `log_stage_timing`, if set, emits one DEBUG log line breaking the call
    down into spatial-transform/flatten-background time (stays invisible
    in the console unless Debug mode is on - see
    workflow_log_controller.append_workflow_log_entry - but always reaches
    the session log file, matching every other DEBUG line). Opt-in and
    defaults off: this function also runs inside tight per-frame loops (batch
    sensorgram/absorbance calculations, patch-based ROI reads), where a log
    line per call would flood the log for no benefit - only the single-image
    display refresh path (_process_image_task) passes True.
    """
    stage_started_at = time.perf_counter() if log_stage_timing else 0.0

    processed = apply_spatial_preprocessing(image, geometry_settings, skip_crop=skip_crop, fast=fast_rotation)

    processed_exclusion_mask = None
    if external_mask is not None:
        candidate = np.asarray(external_mask, dtype=bool)
        if candidate.shape == processed.shape[:2]:
            processed_exclusion_mask = candidate

    if log_stage_timing:
        spatial_elapsed = time.perf_counter() - stage_started_at

    if background_settings.flatten_background_enabled:
        if log_stage_timing:
            stage_started_at = time.perf_counter()
        processed = flatten_background(
            processed,
            sigma_px=float(background_settings.flatten_background_sigma_px),
            binning=max(int(getattr(background_settings, "flatten_background_binning", 2)), 1),
            rois=rois if background_settings.flatten_background_exclude_area_rois else None,
            mask_settings=mask_settings if background_settings.flatten_background_exclude_mask else None,
            external_mask=processed_exclusion_mask if background_settings.flatten_background_exclude_mask else None,
            region=region,
            exclusion_dilation_px=int(getattr(background_settings, "flatten_background_exclusion_dilation_px", 0)),
            roi_exclusion=roi_exclusion if background_settings.flatten_background_exclude_area_rois else None,
            weights_cache=weights_cache,
            outside_field=None if skip_crop else _outside_field(working_field, background_settings, processed),
        )
        if log_stage_timing:
            flatten_elapsed = time.perf_counter() - stage_started_at
            _LOGGER.debug(
                "Image process stages | spatial=%.0fms flatten=%.0fms total=%.0fms | rois=%d",
                spatial_elapsed * 1000.0, flatten_elapsed * 1000.0,
                (spatial_elapsed + flatten_elapsed) * 1000.0,
                len(rois) if rois else 0,
            )
        return processed

    if log_stage_timing:
        _LOGGER.debug("Image process stages | spatial=%.0fms flatten=off", spatial_elapsed * 1000.0)

    if region is not None:
        x0, y0, x1, y1 = region
        return processed[y0:y1, x0:x1]
    return processed


def apply_preprocessing_at(
    image: np.ndarray,
    flat_index: np.ndarray,
    geometry_settings: GeometrySettings,
    background_settings: BackgroundSettings,
    rois: list[AreaRoi] | None = None,
    mask_settings: AreaRoiDetectionSettings | None = None,
    external_mask: np.ndarray | None = None,
    roi_exclusion: RoiExclusion | np.ndarray | None = None,
    weights_cache: BackgroundWeightsCache | None = None,
    working_field: WorkingField | None = None,
) -> np.ndarray:
    """`apply_preprocessing(...)` at the processed-image pixels ``flat_index`` only (row-major indices into the processed
    image): bit-identical to ``apply_preprocessing(...).reshape(-1)[flat_index]`` (pinned by a test). Rotation and the
    background estimate still use the whole frame; only the final divide is limited to the pixels asked for. For
    analysis runs, which read ~30 % of a frame."""
    processed = apply_spatial_preprocessing(image, geometry_settings)
    if not background_settings.flatten_background_enabled:
        return processed.reshape(-1)[flat_index]
    processed_exclusion_mask = None
    if external_mask is not None:
        candidate = np.asarray(external_mask, dtype=bool)
        if candidate.shape == processed.shape[:2]:
            processed_exclusion_mask = candidate
    return flatten_background_at(
        processed,
        flat_index,
        sigma_px=float(background_settings.flatten_background_sigma_px),
        binning=max(int(getattr(background_settings, "flatten_background_binning", 2)), 1),
        rois=rois if background_settings.flatten_background_exclude_area_rois else None,
        mask_settings=mask_settings if background_settings.flatten_background_exclude_mask else None,
        external_mask=processed_exclusion_mask if background_settings.flatten_background_exclude_mask else None,
        exclusion_dilation_px=int(getattr(background_settings, "flatten_background_exclusion_dilation_px", 0)),
        roi_exclusion=roi_exclusion if background_settings.flatten_background_exclude_area_rois else None,
        weights_cache=weights_cache,
        outside_field=_outside_field(working_field, background_settings, processed),
    )


def _outside_field(working_field: WorkingField | None, background_settings: BackgroundSettings, processed: np.ndarray) -> np.ndarray | None:
    """What the background estimate leaves out for the working field: only with "Exclude mask" on (`apply_preprocessing`). The frame's edges are
    those of its measured pixels (`field_of_view.data_box_of`: an export padded to the ROI grid has a no-data border; ~1 ms per frame)."""
    if working_field is None or not background_settings.flatten_background_exclude_mask:
        return None
    return working_field.outside(processed.shape[:2], data_box_of(processed))
