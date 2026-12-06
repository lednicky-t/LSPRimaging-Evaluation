"""The shift of one square patch ("tile") against the same patch of the reference frame, to a fraction of a pixel.

**Method.** Least squares (Lucas-Kanade): with ``T`` the reference patch and ``B(x) = frame(x + d)`` the frame patch read at the current guess ``d``,

    B - T  =  gx * u + gy * v + g * T + o + px * x + py * y

(``gx, gy``: the reference's gradients). ``(u, v) / (1 + g)`` is how much the guess is off; subtract it and repeat. ``g`` and ``o`` absorb a change of
brightness (a lamp change, or the plasmon shift changing a spot's contrast overall); ``px, py`` absorb an illumination slope, which is fixed to the
camera and must not read as position. Pixels that do not fit (something that appeared or disappeared) are left out of the solve.

It only converges from a guess within about two pixels, so a patch that fails from its first guess is searched for with template matching first.
Both patches are smoothed alike (Gaussian, `SMOOTH_SIGMA_PX`) to keep pixel noise out of the gradients. Shifts are in pixels, ``(x, y)``, positive when
the frame's content sits further right / down than the reference's.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import prod

import numpy as np

SMOOTH_SIGMA_PX = 1.0
FILTER_PAD_PX = 4  # rows / columns beyond the search margin: the smoothing's and the interpolation's own reach
_TAPS = 3  # half width of the interpolation kernel (6 taps)
_OUTLIER_SIGMAS = 4.0  # a pixel whose misfit is beyond this many robust SD is left out of the solve
_STEP_LIMIT_PX = 1.5  # one Gauss-Newton step is never larger than this
_SHARP_FINE_SIGMA = 1.0
_SHARP_COARSE_SIGMA = 3.0
_SHARP_TRIM_PX = 6  # rows / columns of a patch left out of the sharpness: the blurs' edge effects


@dataclass(frozen=True)
class TileReference:
    """One patch of the reference frame, prepared once and used for every frame of its wavelength."""

    patch: np.ndarray  # smoothed, float32, (size, size)
    columns: np.ndarray  # the least-squares columns [gx, gy, T, 1, x, y], float32, (size * size, 6)
    normal: np.ndarray  # columns' transpose times columns, float64, (6, 6)
    flat: np.ndarray  # orthonormal columns spanning brightness and slope [1, x, y], float64, (size * size, 3)
    detail: np.ndarray  # the patch with brightness and slope removed, unit length, float64
    fine: np.ndarray  # the patch's finest detail and the detail one step coarser, for the sharpness of a frame against it
    middle: np.ndarray


@dataclass(frozen=True)
class TileShift:
    shift: tuple[float, float]  # (x, y) px
    correlation: float  # Pearson r of the aligned frame patch and the reference patch, brightness and slope removed
    sharpness: float  # see `relative_sharpness`
    converged: bool


def smooth(image: np.ndarray, sigma: float = SMOOTH_SIGMA_PX) -> np.ndarray:
    """A smoothed float32 **copy** (the caller's array is never touched)."""
    import cv2

    return cv2.GaussianBlur(np.array(image, dtype=np.float32), (0, 0), float(sigma))


def _bands(patch: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(finest detail, the detail one step coarser) of a patch, as flat float64."""
    once, more = smooth(patch, _SHARP_FINE_SIGMA), smooth(patch, _SHARP_COARSE_SIGMA)
    t = _SHARP_TRIM_PX
    return (patch - once)[t:-t, t:-t].ravel().astype(np.float64), (once - more)[t:-t, t:-t].ravel().astype(np.float64)


def relative_sharpness(reference: TileReference, aligned: np.ndarray) -> float:
    """How much of the reference's finest detail the aligned frame patch has, relative to how much of its coarser detail it has. Both are projections
    onto the reference, so the frame's own noise cancels instead of counting as detail, and overall contrast cancels in the ratio. Defocus and blur
    during the exposure lower it. A sharp frame reads somewhat below 1 (the reference has noise of its own), the same for every frame of a
    wavelength: compare with the usual value there (`engine.flag_run` does)."""
    fine, middle = _bands(aligned)
    coarse_gain = float(middle @ reference.middle) / float(reference.middle @ reference.middle)
    fine_gain = float(fine @ reference.fine) / float(reference.fine @ reference.fine)
    return fine_gain / coarse_gain if coarse_gain > 0 else 0.0


def prepare_tile(region: np.ndarray, margin: int) -> TileReference:
    """``region``: the reference frame around the tile, ``size + 2 * (margin + FILTER_PAD_PX)`` square."""
    pad = int(margin) + FILTER_PAD_PX
    smoothed = smooth(region)
    patch = smoothed[pad:-pad, pad:-pad].copy()
    gy, gx = np.gradient(smoothed)
    gx, gy = gx[pad:-pad, pad:-pad], gy[pad:-pad, pad:-pad]
    size = patch.shape[0]
    ramp = np.linspace(-1.0, 1.0, size, dtype=np.float32)
    x = np.broadcast_to(ramp, (size, size))
    columns = np.stack([gx.ravel(), gy.ravel(), patch.ravel() - patch.mean(), np.ones(size * size, np.float32), x.ravel(), x.T.ravel()], axis=1)
    columns = columns.astype(np.float32)
    flat = np.linalg.qr(columns[:, 3:].astype(np.float64))[0]
    detail = patch.ravel().astype(np.float64)
    detail -= flat @ (flat.T @ detail)
    length = float(np.linalg.norm(detail))
    wide = columns.astype(np.float64)
    return TileReference(patch, columns, wide.T @ wide, flat, detail / length if length > 0 else detail, *_bands(patch))


def _kernel(fraction: float) -> np.ndarray:
    """Weights of the pixels at offsets ``-2 .. 3`` for the value ``fraction`` of a pixel past offset 0: the polynomial through those six pixels
    (Lagrange). It places content exactly where asked for anything up to a fifth-degree curve; a windowed sinc or OpenCV's cubic do not, and the
    error would read as a shift of some hundredths of a pixel."""
    nodes, f = range(1 - _TAPS, _TAPS + 1), float(fraction)  # plain Python numbers: this runs tens of times per patch
    return np.array([prod((f - m) / (k - m) for m in nodes if m != k) for k in nodes], dtype=np.float32)


def _read_at(smoothed: np.ndarray, size: int, pad: int, shift: np.ndarray) -> np.ndarray:
    """The ``size`` square of ``smoothed`` displaced by ``shift`` (x, y) from the tile's own place, interpolated."""
    import cv2

    whole = np.floor(shift).astype(int)
    fraction = shift - whole
    x0, y0 = pad + whole[0] - (_TAPS - 1), pad + whole[1] - (_TAPS - 1)
    block = smoothed[y0 : y0 + size + 2 * _TAPS - 1, x0 : x0 + size + 2 * _TAPS - 1]
    out = cv2.sepFilter2D(block, cv2.CV_32F, _kernel(fraction[0]), _kernel(fraction[1]), anchor=(_TAPS - 1, _TAPS - 1))
    return out[_TAPS - 1 : _TAPS - 1 + size, _TAPS - 1 : _TAPS - 1 + size]


def _fit(reference: TileReference, smoothed: np.ndarray, margin: int, start: np.ndarray, iterations: int, tolerance: float) -> tuple[np.ndarray, np.ndarray, float, bool]:
    """Gauss-Newton from ``start``: (shift, aligned frame patch, correlation, converged)."""
    size = reference.patch.shape[0]
    pad = int(margin) + FILTER_PAD_PX
    columns = reference.columns
    template = reference.patch.ravel()
    shift = np.clip(np.asarray(start, dtype=np.float64), -margin, margin)
    left_out = np.zeros(0, dtype=np.int64)  # pixels that did not fit in the pass before
    converged = False
    for _ in range(iterations):
        aligned = _read_at(smoothed, size, pad, shift)
        difference = aligned.ravel() - template
        normal, target = reference.normal, difference
        if left_out.size:  # take the few misfits out of the prepared sums instead of summing all the others again
            rows = columns[left_out]
            normal = normal - (rows.T @ rows).astype(np.float64)
            target = difference.copy()
            target[left_out] = 0.0
        try:
            solution = np.linalg.solve(normal, (columns.T @ target).astype(np.float64))
        except np.linalg.LinAlgError:  # a patch without structure in some direction
            return shift, aligned, 0.0, False
        gain = 1.0 + solution[2]
        if not np.isfinite(solution).all() or gain <= 0.05:
            return shift, aligned, 0.0, False
        step = np.clip(solution[:2] / gain, -_STEP_LIMIT_PX, _STEP_LIMIT_PX)
        shift = np.clip(shift - step, -margin, margin)
        misfit = difference - columns @ solution.astype(np.float32)
        spread = 1.4826 * float(np.median(np.abs(misfit[::7])))
        left_out = np.flatnonzero(np.abs(misfit) > _OUTLIER_SIGMAS * spread) if spread > 0 else left_out[:0]
        if left_out.size > template.size // 2:
            left_out = left_out[:0]
        if np.abs(step).max() < tolerance:
            converged = bool(np.abs(shift).max() < margin)  # a shift stuck at the search limit is not a measurement
            break
    aligned = _read_at(smoothed, size, pad, shift)
    # Correlation over all pixels, brightness and slope taken out of both patches.
    values = aligned.ravel().astype(np.float64)
    values -= reference.flat @ (reference.flat.T @ values)
    norm = float(np.linalg.norm(values))
    correlation = float(values @ reference.detail) / norm if norm > 0 else 0.0
    return shift, aligned, correlation, converged


def _search(reference: TileReference, smoothed: np.ndarray, margin: int) -> np.ndarray:
    """The whole-pixel shift within +-``margin`` at which the reference patch matches best (normalised cross-correlation)."""
    import cv2

    window = smoothed[FILTER_PAD_PX:-FILTER_PAD_PX, FILTER_PAD_PX:-FILTER_PAD_PX]
    score = cv2.matchTemplate(window, reference.patch, cv2.TM_CCOEFF_NORMED)
    _low, _high, _low_at, best = cv2.minMaxLoc(score)
    return np.array(best, dtype=np.float64) - margin


def measure_tile(reference: TileReference, region: np.ndarray, margin: int, *, iterations: int = 8, tolerance: float = 0.003,
                 good_correlation: float = 0.8) -> TileShift:
    """The shift of one frame's ``region`` (same size and place as the reference's) against ``reference``."""
    smoothed = smooth(region)
    shift, aligned, correlation, converged = _fit(reference, smoothed, margin, np.zeros(2), iterations, tolerance)
    if not converged or correlation < good_correlation:
        again = _fit(reference, smoothed, margin, _search(reference, smoothed, margin), iterations, tolerance)
        if (again[3], again[2]) > (converged, correlation):
            shift, aligned, correlation, converged = again
    return TileShift((float(shift[0]), float(shift[1])), correlation, relative_sharpness(reference, aligned), converged)
