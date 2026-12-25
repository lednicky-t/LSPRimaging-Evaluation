"""The working field of a frame: the part of its image that every spectral frame of its cube sees.

**Why.** The LCTF frames of one cube do not see the same area of the sample: a shorter wavelength images a slightly smaller field (the chromatic
correction scales and shifts each wavelength onto the reference wavelength). A frame at a long wavelength therefore holds a frame-like border, on
all four sides, that the short-wavelength frames never saw. When the background estimate leaves the ignore mask out ("Exclude mask" on), features
in that border are not covered by the mask (it is drawn where they are not visible) and pull the estimate at some wavelengths only. The background
estimate therefore leaves the pixels outside the working field out as well (`preprocess.py`, only with "Exclude mask" on); the ROIs' own pixels,
the image and the ignore mask are untouched. Nothing is saved: the working field follows from the corrections. With chromatic correction off every
frame has the same transform and there is no border.

**Coordinates.** Processed image space (after rotate / flip / crop), pixel-index convention: pixel ``(x, y)`` is centred at the integer point, the
image covers ``[-0.5, width - 0.5] x [-0.5, height - 0.5]``. Each frame's matrix ``M`` (``CorrectionsModule.affine_for``, 2x3) maps a
reference-frame point to the frame's point. A pixel ``p`` of frame ``f`` is the point ``M_g M_f^-1 p`` of frame ``g``; it is seen by ``g`` when
that point lies inside ``g``'s image, ``margin_px`` away from its edge. The test is exact per pixel centre (no resampling): each condition is a
half-plane in ``f``'s pixels, solved row by row for the range of columns inside it.

**Margin.** ``margin_px`` (fixed, 2 px) keeps the pixels within that distance of another frame's edge out as well: the chromatic fit is good to
~1 px (landmark noise), and a feature cut by the edge is only partly in view. It is kept only from an edge of another frame that **cuts into**
``f``'s image (that excludes at least one of ``f``'s pixel centres without the margin): an edge that lies on or beyond ``f``'s own edge excludes
nothing, margin or not. ``f``'s own edge cuts a feature at every wavelength alike, and the frames next to the reference wavelength, whose fields
nearly coincide with it, would otherwise all lose a border of ``margin_px``. A frame whose matrix equals ``f``'s (the reference wavelength against
itself, or no correction at all) puts no condition on ``f``.

**Data region.** A frame's edges are those of its measured pixels, not of its array: an OME-Zarr export aligned to the ROIs pads the left / top
with pixels that have no source (NaN after loading), and a crop can do the same. ``data_box`` is the bounding box of the measured pixels, the same
in every frame of the cube (the padding and the geometry are the same for all); None = the whole array.
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from collections.abc import Iterable

import numpy as np

from ..chromatic.affine import compose_affine_matrices, invert_affine_matrix

FIELD_OF_VIEW_VERSION = 1
"""Bump when :func:`outside_common_view` can give other pixels for the same inputs: it is in the background recipe
(`analysis/scan_fingerprint.background_recipe`) and in :func:`common_view_key`, so cells computed with it go stale."""
DEFAULT_MARGIN_PX = 2.0
OUTSIDE_CACHE_ENTRIES = 32
"""How many working fields :meth:`WorkingField.outside` keeps (one bool image each, ~1 MB for 1 MP): one per wavelength of a cube, with room."""
_SAME_MATRIX_TOL = 1e-9


def _as_matrix(matrix: np.ndarray) -> np.ndarray:
    m = np.asarray(matrix, dtype=np.float64)
    if m.shape != (2, 3):
        raise ValueError(f"expected a 2x3 affine matrix, got shape {m.shape}")
    return m


def _relative_matrices(frame_matrix: np.ndarray, cube_matrices: Iterable[np.ndarray]) -> list[np.ndarray]:
    """``M_g M_f^-1`` for every frame ``g`` whose matrix differs from ``f``'s: frame-``f`` pixel -> frame-``g`` point."""
    f = _as_matrix(frame_matrix)
    f_inverse = invert_affine_matrix(f)
    out = []
    for g in cube_matrices:
        g = _as_matrix(g)
        if np.allclose(g, f, rtol=0.0, atol=_SAME_MATRIX_TOL):
            continue
        out.append(compose_affine_matrices(g, f_inverse))
    return out


DataBox = tuple[int, int, int, int]
"""``(x0, y0, x1, y1)``: the first and last column and row (inclusive) holding measured pixels."""


def data_box_of(image: np.ndarray) -> DataBox | None:
    """The bounding box of ``image``'s finite pixels; None when every pixel is finite (or the image is integer: no NaN), or none is."""
    if image.dtype.kind != "f":
        return None
    finite = np.isfinite(image)
    rows = np.flatnonzero(finite.any(axis=1))
    if rows.size == 0:
        return None
    columns = np.flatnonzero(finite[rows[0] : rows[-1] + 1].any(axis=0))
    box = (int(columns[0]), int(rows[0]), int(columns[-1]), int(rows[-1]))
    return None if box == (0, 0, image.shape[1] - 1, image.shape[0] - 1) else box


def outside_common_view(
    shape: tuple[int, int],
    frame_matrix: np.ndarray,
    cube_matrices: Iterable[np.ndarray],
    margin_px: float = DEFAULT_MARGIN_PX,
    data_box: DataBox | None = None,
) -> np.ndarray:
    """bool ``[height, width]`` of frame ``f`` (matrix ``frame_matrix``): True where the pixel is **not** seen by every frame of
    ``cube_matrices`` (the matrices of all spectral frames of the cube, ``f``'s own included or not), with ``margin_px`` (module docstring).
    All frames have the processed shape ``shape`` and the data region ``data_box`` (module docstring). All False when every matrix equals ``f``'s."""
    height, width = int(shape[0]), int(shape[1])
    margin = float(margin_px)
    if margin < 0 or not np.isfinite(margin):
        raise ValueError(f"margin_px must be >= 0, got {margin_px!r}")
    inside = np.ones((height, width), dtype=bool)
    relative = _relative_matrices(frame_matrix, cube_matrices)
    if not relative or height == 0 or width == 0:
        return ~inside
    x0, y0, x1, y1 = (0, 0, width - 1, height - 1) if data_box is None else (int(v) for v in data_box)
    ys = np.arange(height, dtype=np.float64)
    corners = np.array([[x0, y0], [x1, y0], [x0, y1], [x1, y1]], dtype=np.float64)  # f's measured pixels lie within these
    lo = np.full(height, -np.inf)  # per row: the columns inside every condition are lo <= x <= hi
    hi = np.full(height, np.inf)
    rows_ok = np.ones(height, dtype=bool)
    for m in relative:
        for axis, low, high in ((0, x0, x1), (1, y0, y1)):  # the target point's x must lie in g's data columns, its y in its data rows
            a, b, t = m[axis]
            at_corners = corners @ np.array([a, b]) + t  # a linear function is extreme at the corners of f's pixel grid
            rest = b * ys + t  # the condition is on a * x + rest
            for sign, edge in ((1.0, low - 0.5), (-1.0, high + 0.5)):  # g's low edge: value >= edge; its high edge: value <= edge
                if not (sign * (at_corners - edge) < 0).any():
                    continue  # this edge of g excludes none of f's pixels: no condition, and no margin from it
                limit = edge + sign * margin  # sign * (a * x + rest - limit) >= 0
                if abs(a) < 1e-12:  # does not depend on x: whole rows in or out
                    rows_ok &= sign * (rest - limit) >= 0
                    continue
                bound = (limit - rest) / a
                if sign * a > 0:
                    lo = np.maximum(lo, bound)
                else:
                    hi = np.minimum(hi, bound)
    columns = np.arange(width, dtype=np.float64)
    inside &= rows_ok[:, None] & (columns[None, :] >= lo[:, None]) & (columns[None, :] <= hi[:, None])
    return ~inside


def common_view_key(
    shape: tuple[int, int], frame_matrix: np.ndarray, cube_matrices: Iterable[np.ndarray], margin_px: float, data_box: DataBox | None = None
) -> bytes:
    """16 bytes that identify :func:`outside_common_view`'s result for these inputs without computing it (the cell hash takes this; the order
    of ``cube_matrices`` does not matter)."""
    relative = sorted(np.ascontiguousarray(m, dtype=np.float64).tobytes() for m in _relative_matrices(frame_matrix, cube_matrices))
    h = hashlib.blake2b(digest_size=16)
    box = None if data_box is None else tuple(int(v) for v in data_box)
    h.update(f"fov{FIELD_OF_VIEW_VERSION}|{int(shape[0])}x{int(shape[1])}|{float(margin_px)!r}|{box}|".encode())
    for part in relative:
        h.update(part)
    return h.digest()


class WorkingField:
    """The working field of one frame (module docstring): its own matrix and the matrices of its cube's spectral frames. Immutable.

    Built with :meth:`of`, which gives None when every frame has the frame's own matrix (chromatic correction off, a single wavelength): then
    there is nothing to leave out and the caller passes nothing. :meth:`outside` is what the background estimate leaves out."""

    __slots__ = ("_frame_matrix", "_cube_matrices", "_margin_px")

    def __init__(self, frame_matrix: np.ndarray, cube_matrices: Iterable[np.ndarray], margin_px: float = DEFAULT_MARGIN_PX) -> None:
        self._frame_matrix = _as_matrix(frame_matrix).copy()
        self._cube_matrices = tuple(_as_matrix(m).copy() for m in cube_matrices)
        self._margin_px = float(margin_px)

    @classmethod
    def of(cls, frame_matrix: np.ndarray, cube_matrices: Iterable[np.ndarray], margin_px: float = DEFAULT_MARGIN_PX) -> WorkingField | None:
        matrices = tuple(cube_matrices)
        if not _relative_matrices(frame_matrix, matrices):
            return None
        return cls(frame_matrix, matrices, margin_px)

    @property
    def margin_px(self) -> float:
        return self._margin_px

    def key(self, shape: tuple[int, int], data_box: DataBox | None = None) -> bytes:
        return common_view_key(shape, self._frame_matrix, self._cube_matrices, self._margin_px, data_box)

    def outside(self, shape: tuple[int, int], data_box: DataBox | None = None) -> np.ndarray | None:
        """bool ``shape``: True outside the working field (read-only, shared: never write into it); None when nothing is outside. Kept in a
        small cache keyed by :meth:`key`, so the frames of every cube at one wavelength share one array. ``data_box``: module docstring."""
        key = self.key(shape, data_box)
        with _OUTSIDE_LOCK:
            if key in _OUTSIDE_CACHE:
                _OUTSIDE_CACHE.move_to_end(key)
                return _OUTSIDE_CACHE[key]
        outside = outside_common_view(shape, self._frame_matrix, self._cube_matrices, self._margin_px, data_box)
        result = outside if outside.any() else None
        if result is not None:
            result.setflags(write=False)
        with _OUTSIDE_LOCK:
            _OUTSIDE_CACHE[key] = result
            while len(_OUTSIDE_CACHE) > OUTSIDE_CACHE_ENTRIES:
                _OUTSIDE_CACHE.popitem(last=False)
        return result


_OUTSIDE_CACHE: OrderedDict[bytes, np.ndarray | None] = OrderedDict()
_OUTSIDE_LOCK = threading.Lock()
