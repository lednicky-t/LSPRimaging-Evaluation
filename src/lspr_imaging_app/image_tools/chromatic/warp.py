"""Apply a chromatic affine transform to pixel arrays (images/masks), as
opposed to `affine.py`'s point-based math. Depends only on `affine.py`'s
`invert_affine_matrix` and `scipy.ndimage` - no landmark detection, no Qt.

Split out of the former single `fitting.py` - see the rewrite
build log for the file-split reasoning.
"""

from __future__ import annotations

import cv2
import numpy as np
from scipy import ndimage

from .affine import invert_affine_matrix


def warp_image_affine(
    image: np.ndarray,
    affine_matrix: np.ndarray,
    *,
    output_shape: tuple[int, int] | None = None,
    order: int = 1,
    cval: float = 0.0,
    extend_edges: bool = False,
) -> np.ndarray:
    """``extend_edges``: an output pixel whose source lies outside ``image`` takes the value of the nearest edge pixel
    (OpenCV ``BORDER_REPLICATE`` = scipy ``mode="nearest"``) instead of ``cval``."""
    if output_shape is None:
        output_shape = image.shape[:2]
    inverse_xy = invert_affine_matrix(affine_matrix)
    if order == 0 and image.ndim == 2 and image.dtype in (np.float32, np.float64, np.uint8):
        # OpenCV: `inverse_xy` is already the output->input map in
        # (x, y) order that WARP_INVERSE_MAP wants. Same pixel-centre convention
        # as scipy. Nearest-neighbour only: bilinear differs from scipy at the image
        # edge (measured), and nothing in the rewrite warps a grey-level image this way.
        out_h, out_w = int(output_shape[0]), int(output_shape[1])
        return cv2.warpAffine(
            np.ascontiguousarray(image),
            np.ascontiguousarray(inverse_xy[:2, :3], dtype=np.float64),
            (out_w, out_h),
            flags=(cv2.INTER_NEAREST if order == 0 else cv2.INTER_LINEAR) | cv2.WARP_INVERSE_MAP,
            borderMode=cv2.BORDER_REPLICATE if extend_edges else cv2.BORDER_CONSTANT,
            borderValue=float(cval),
        )
    ixx, ixy = float(inverse_xy[0, 0]), float(inverse_xy[0, 1])
    iyx, iyy = float(inverse_xy[1, 0]), float(inverse_xy[1, 1])
    off_x, off_y = float(inverse_xy[0, 2]), float(inverse_xy[1, 2])
    matrix_rc = np.array([[iyy, iyx], [ixy, ixx]], dtype=np.float64)
    offset_rc = np.array([off_y, off_x], dtype=np.float64)
    return ndimage.affine_transform(
        image,
        matrix=matrix_rc,
        offset=offset_rc,
        output_shape=output_shape,
        order=order,
        mode="nearest" if extend_edges else "constant",
        cval=cval,
        prefilter=order > 1,
    )


def warp_boolean_mask_affine(
    mask: np.ndarray,
    affine_matrix: np.ndarray,
    *,
    output_shape: tuple[int, int] | None = None,
    extend_edges: bool = False,
) -> np.ndarray:
    """Warp a boolean mask through a chromatic affine (nearest-neighbor, so the
    result stays a clean boolean array) -- lets a full-image mask (e.g. the
    ignore-mask) follow a specific wavelength's per-wavelength-corrected
    geometry, the same way roi.rasterize's transformed_disk_mask/
    transformed_annulus_mask already do for circle/annulus ROIs.

    ``extend_edges=True`` is for the **ignore mask**: the strip the warp
    uncovers at the image border (the field of view seen at this frame but not
    at the frame the mask was drawn in) copies the nearest edge pixel of the
    mask, so a mask that touches the edge still reaches it after the warp, and
    a mask that does not touch the edge leaves the strip unmasked. ``False``
    (outside = not set) is for the tools that warp a selection backwards.
    """
    if mask.dtype == np.bool_:
        # As uint8 (0 / 1): nearest-neighbour sampling copies a value, so the result is the same 0 / 1 picture as
        # with float32, from a quarter of the memory (3.8 -> 2.2 ms on 1.2 MP; identical on every affine tried,
        # `tests/unit/test_lspri_rewrite_mask_resolve_cache.py`). Other dtypes keep the original float32 route
        # (a value like 0.7 must still count as set: `>= 0.5`).
        warped = warp_image_affine(
            mask.astype(np.uint8), affine_matrix, output_shape=output_shape, order=0, cval=0.0, extend_edges=extend_edges
        )
        return warped >= 1
    warped = warp_image_affine(
        mask.astype(np.float32, copy=False),
        affine_matrix,
        output_shape=output_shape,
        order=0,
        cval=0.0,
        extend_edges=extend_edges,
    )
    return warped >= 0.5


def apply_mask_wavelength_diff(mask: np.ndarray, diff: dict[tuple[int, int], bool] | None) -> np.ndarray:
    """Apply a sparse per-wavelength ignore-mask diff - `{(row, col): value}`,
    already in `mask`'s own pixel space - on top of `mask`. Non-mutating; a
    no-op when `diff` is empty/None, which is the common case (most
    wavelengths have no manual edits - see MaskController.apply_wavelength_diff,
    the mask analogue of AreaRoi.per_wavelength for ROI positions). Entries
    outside `mask`'s bounds are ignored rather than raising, since a diff can
    outlive a preprocessing change that shrinks the image (e.g. a new crop).
    """
    if not diff:
        return mask
    result = mask.copy()
    height, width = result.shape[:2]
    for (row, col), value in diff.items():
        if 0 <= row < height and 0 <= col < width:
            result[row, col] = bool(value)
    return result
