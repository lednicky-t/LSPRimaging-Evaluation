"""The metric range (2026-10-25): which part of the FITTED curve the centroid is read from. Pure numpy, no Qt.

**Why.** The centroid used to be taken over the whole fit window with the curve's baseline counting as weight. The baseline pulls the result towards
the middle of the window, so a peak that moves by 1 nm moved the centroid by only 0.2-0.5 nm (measured with real spectra shifted by known amounts),
and the window's edges cut the curve at a non-zero height, so a narrow or moving window made the centroid jump (``docs/spectra_analysis_methods.md``,
sections 4-6). Reading the centroid from part of the curve, with the baseline taken out, removes both. The range is applied to the fitted curve, which
is smooth and continuous, so the 10 nm spacing of the measured wavelengths plays no part.

**The curve.** ``curves`` ``[n, K]`` are fitted curves sampled on one grid ``x`` ``[K]`` (the fit's own grid: ``linspace(first, last window point,
max(400, n_points))``). ``base`` ``[n]`` is each curve's baseline: the fitted offset of a Gaussian, the lowest point of a polynomial's curve.

**Weights ``w``** and the centroid ``sum(w x) / sum(w)`` (trapezoid rule, clipped to the curve's wavelength range; NaN when the weights add up to nothing):

- ``top_fraction`` (``f``): ``level = base + f (top - base)``, ``w = max(curve - level, 0)``, with ``top`` the highest point of the curve. Only the part of the
  peak above the level counts and each point counts by how far it is above the level, so the weights go to zero at the edges of that part: where the
  edges are cannot move the result.
- ``manual``: ``w = max(curve - base, 0)`` for ``metric_range_min <= x <= metric_range_max`` (a missing bound is the end of the curve), zero elsewhere. The
  baseline carries no weight, the edges still cut the curve at a non-zero height.

One implementation: the one-spectrum route (``query.metric_from_fit_in_range``) calls it with ``n = 1``, the batch route (``trace_fit``) with many rows.
"""

from __future__ import annotations

import numpy as np

from .settings import MetricSettings

_MIN_AREA = 1.0e-12  # weights that add up to less than this have no centroid (as for the other centroids)


def curve_base(fit_method: str, coefficients: np.ndarray | None, curves: np.ndarray) -> np.ndarray:
    """The baseline of every curve ``[n]``: a Gaussian's fitted offset (``coefficients`` ``[n, 4]``: amplitude, centre, sigma, offset), else the lowest
    point of the curve."""
    method = str(fit_method).strip().lower()
    if method == "gaussian" and coefficients is not None and coefficients.shape[-1] == 4:
        return np.asarray(coefficients, dtype=np.float64)[:, 3]
    if method == "voigt" and coefficients is not None and coefficients.shape[-1] == 5:  # voigt_fit.VOIGT_PARAMS: the offset is last
        return np.asarray(coefficients, dtype=np.float64)[:, 4]
    return np.min(curves, axis=1)


def trapezoid_weights(grid: np.ndarray) -> np.ndarray:
    """``[len(grid), 2]``: ``curve @ w`` gives ``(trapezoid(curve, grid), trapezoid(curve * grid, grid))`` for every row of ``curve``."""
    weights = np.zeros_like(grid, dtype=np.float64)
    step = np.diff(grid)
    weights[:-1] += step / 2.0
    weights[1:] += step / 2.0
    return np.stack([weights, weights * grid], axis=1)


GAUSSIAN_CENTRE_SHORTCUT = True
"""True: the ranged ``top_fraction`` centroid of a Gaussian that lies well inside its curve is its fitted centre (``gaussian_centre_applies``). False: always sample (the earlier behaviour; tests and comparisons)."""


def gaussian_centre_applies(
    metric: MetricSettings, grid_first: float, grid_last: float, grid_step: float, amplitude: np.ndarray, centre: np.ndarray, sigma: np.ndarray
) -> np.ndarray:
    """Per Gaussian ``amplitude * exp(-(x - centre)^2 / (2 sigma^2)) + offset`` (arrays ``[n]``): True where the ``top_fraction`` centroid of its sampled curve *is* its centre (2026-12-01).

    The weights are ``max(curve - level, 0)`` with ``level = offset + f (top - offset)``; for a Gaussian with a positive amplitude and ``top`` at the peak that is the part of the bell
    above ``f`` of its height, ``|x - centre| < sigma sqrt(-2 ln f)``: symmetric about the centre, so the centroid of the continuous curve is the centre exactly. Sampling it on the grid
    gives the centre plus a trapezoid error (on the maintainer's scan: median 0.0000, 99th percentile 0.0004 nm, against 0.13 nm of noise per cube; ``docs/fit_methods_cost_split_2026-12-01.md``)
    and costs the whole sampling. The shortcut is used only where it is that safe: the curve is a ranged ``top_fraction`` one with ``0 < f < 1``, the amplitude is positive (a peak, not a dip), the
    bell is resolved by the grid (``sigma >= 2`` steps, so the grid's highest point is the peak) and both ends of the part above the level lie at least one step inside the grid (a window that cuts
    the peak makes the sampled centroid asymmetric: that one is sampled as before)."""
    amplitude = np.atleast_1d(np.asarray(amplitude, dtype=np.float64))
    centre = np.atleast_1d(np.asarray(centre, dtype=np.float64))
    sigma = np.atleast_1d(np.asarray(sigma, dtype=np.float64))
    none = np.zeros(centre.shape, dtype=bool)
    if not (GAUSSIAN_CENTRE_SHORTCUT and metric.ranged_centroid and metric.metric_range == "top_fraction"):
        return none
    fraction = float(metric.metric_top_fraction)
    if not (0.0 < fraction < 1.0) or not grid_step > 0.0:
        return none
    with np.errstate(all="ignore"):
        half = sigma * np.sqrt(-2.0 * np.log(fraction))  # half width of the part of the bell above the level
        inside = (centre - half >= grid_first + grid_step) & (centre + half <= grid_last - grid_step)
        return np.isfinite(amplitude) & np.isfinite(centre) & np.isfinite(sigma) & (amplitude > 0.0) & (sigma >= 2.0 * grid_step) & inside


ROW_BLOCK = 256
"""Curves handled at once by `range_centroid`: the working array (rows x grid points x 8 bytes, ~0.8 MB at 400 points) then stays in the processor's cache. One pass over
a 2000-curve batch (6.4 MB) per step was memory-bound (2026-11-25 profile: 92 % of a 160-ROI x 2655-cube fit was this function and the curve sampling)."""


def range_centroid(x: np.ndarray, curves: np.ndarray, base: np.ndarray, metric: MetricSettings) -> np.ndarray:
    """The centroid ``[n]`` of every curve over the part of it the metric range selects (see the module doc). ``metric.metric_range`` must be one of
    ``top_fraction`` and ``manual``.

    The two trapezoid integrals (of the weights and of the weights times x) are one matrix product with the trapezoid weights (`trapezoid_weights`): the same sums as
    ``np.trapezoid`` in another order, so a centroid differs by rounding only (measured: <= 1e-12 nm), at a fraction of the time and memory traffic."""
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(curves, dtype=np.float64)
    base = np.asarray(base, dtype=np.float64)
    n = y.shape[0]
    out = np.full(n, np.nan)
    if n == 0:
        return out
    top_fraction = metric.metric_range == "top_fraction"
    if top_fraction:
        fraction = min(max(float(metric.metric_top_fraction), 0.0), 1.0)
    else:
        keep = np.ones(x.size, dtype=bool)
        if metric.metric_range_min is not None:
            keep &= x >= float(metric.metric_range_min)
        if metric.metric_range_max is not None:
            keep &= x <= float(metric.metric_range_max)
    quadrature = trapezoid_weights(x)
    for start in range(0, n, ROW_BLOCK):
        block = slice(start, start + ROW_BLOCK)
        rows, b = y[block], base[block]
        with np.errstate(all="ignore"):
            if top_fraction:
                level = b + fraction * (np.max(rows, axis=1) - b)
                weights = rows - level[:, None]
            else:
                weights = rows - b[:, None]
            np.maximum(weights, 0.0, out=weights)  # NaN stays NaN, as np.clip did
            if not top_fraction:
                weights *= keep[None, :]
            sums = weights @ quadrature  # [rows, 2]: area, and the first moment
            area = sums[:, 0]
            centroid = sums[:, 1] / area
        ok = np.isfinite(area) & (area > _MIN_AREA) & np.isfinite(centroid)
        found = out[block]
        found[ok] = np.clip(centroid[ok], x[0], x[-1])
    return out
