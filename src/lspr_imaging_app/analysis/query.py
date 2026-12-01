"""Pillar I's layers 2 and 3 - formula spectrum, curve fit, metric value
(`docs/analysis_pipeline_layers.md`, sketch §6).

Ports `processing/analysis.py`'s formula/fit/metric functions verbatim.
This genuinely is a "mostly as-is" port, unlike `analysis/tasks.py`'s was:
that file's stable-build counterpart was entangled with batch dispatch and
caching, while these are already pure functions over two arrays. The
clamps, fallbacks and candidate-point choices below are all carried over
with their original reasoning intact - see the comments, several of which
record a real bug that was fixed once already.

**What makes this layer separate at all**: `compute_cell` stores raw
reduced (sample, reference) pairs and stops there, so everything in this
file is a re-derivation of already-stored numbers, never a recompute.
Changing formula, fit or metric costs one pass over arrays already in
memory; it never re-reads a pixel and never invalidates a stored cell
(sketch §6's last bullet).

**Never call this from the GUI thread for a whole dataset.** One gaussian
fit is ~1 ms, so a 160-ROI x 300-cube trace is ~48 s of pure fitting.
The caller must run it on a worker and cache the result (the former
`engine.py` did); CLAUDE.md forbids a "live preview" fit on the GUI thread
outright.

No Qt import allowed in this file (CLAUDE.md testing rule).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import curve_fit

from .fit_window import spectrum_window
from .gaussian_fit import solve_gaussian
from .metric_range import curve_base, gaussian_centre_applies, range_centroid
from .settings import MetricSettings
from .spectral_passband import passband_vander
from .template_shift import ReferenceTemplate, fit_template_shift, fitted_curve

FORMULA_KEYS: tuple[str, ...] = ("absorbance", "ratio", "relative_change", "mod_absorbance")
"""A fixed menu, not a user-editable expression - carried over from the old
app along with the reason: a typo'd free-form formula would silently
produce wrong scientific data with no way to catch it in review."""

_VALUE_FLOOR = 1e-9
"""Reduced values are floored before any division or log. A reduced value
of 0 or below is not physically meaningful (it means the ROI saw no light,
or a background subtraction over-subtracted), and the alternative to a
floor is `-inf`/`nan` propagating silently into a fitted peak position."""


@dataclass(slots=True)
class FormulaSpectrum:
    """One ROI's spectrum at one spectral cube, under one formula.

    Carries the reduced pairs it was derived from, not just the result:
    that is what lets a formula change be re-projected from this object
    with no access to the store at all (the old app's
    `project_formula_spectrum`), and it keeps a spectrum self-describing
    about which formula produced it."""

    wavelengths_nm: np.ndarray
    values: np.ndarray
    sample_values: np.ndarray
    reference_values: np.ndarray
    formula_key: str = "absorbance"
    passband: np.ndarray | None = None
    """``[point, order + 1]`` central moments of each point's measured LCTF band (``spectral_passband``), aligned with ``wavelengths_nm``, when the spectral
    correction is the full profile; None otherwise. Only the polynomial fit reads it (the design matrix of the passband-averaged points)."""
    band: np.ndarray | None = None
    """``[point, 3]`` ``(sigma_nm, mean photon energy eV, energy std eV)`` of each point's band (``CorrectionAxis.band``), aligned with ``wavelengths_nm``, for the full-profile correction; None otherwise.
    The Gaussian fit reads column 0, the Voigt fit columns 1-2 (the band average of the peak, ``gaussian_fit`` / ``voigt_fit``)."""


@dataclass(slots=True)
class FitResult:
    """A fitted curve plus the two positions a metric can be read from.

    `coefficients` means polynomial coefficients for a polynomial fit and
    `[amplitude, center, sigma, offset]` for a gaussian one - a shared
    field with two meanings, carried over from the old app, where nothing
    outside the fit functions themselves ever interprets it."""

    fitted_wavelengths_nm: np.ndarray
    fitted_values: np.ndarray
    coefficients: np.ndarray = field(default_factory=lambda: np.array([]))
    peak_wavelength_nm: float | None = None
    centroid_nm: float | None = None
    peak_value: float | None = None


def formula_values(
    sample_values,
    reference_values,
    formula_key: str,
) -> np.ndarray:
    """Combine a ROI's reduced sample/reference values into one value per
    wavelength.

    Vectorized only - the old app kept a scalar `formula_value` alongside
    this and had to pin the two together with a test to stop them drifting.
    Nothing in the rewrite needs the scalar form (a single wavelength is a
    length-1 array), so there is one implementation and nothing to drift.
    """
    sample = np.maximum(np.asarray(sample_values, dtype=np.float64), _VALUE_FLOOR)
    reference = np.maximum(np.asarray(reference_values, dtype=np.float64), _VALUE_FLOOR)
    key = str(formula_key).strip().lower()
    if key == "ratio":
        return sample / reference
    if key == "relative_change":
        return (reference - sample) / reference
    if key == "mod_absorbance":
        return -1000.0 * np.log10(sample / reference)
    return np.log10(reference / sample)  # "absorbance" (default)


def formula_spectrum(
    wavelengths_nm,
    sample_values,
    reference_values,
    formula_key: str,
    passband: np.ndarray | None = None,
    band: np.ndarray | None = None,
) -> FormulaSpectrum:
    """Layer 2: one ROI's stored pairs -> that ROI's own spectrum.

    **Per ROI, never pooled.** `docs/analysis_pipeline_layers.md`'s
    non-negotiable rule, and a real bug that was fixed once: pixels from
    different physical apertures must never be combined before the ratio,
    because pooling-then-dividing is not the same calculation as dividing
    each ROI then averaging. This function only ever sees one ROI's
    numbers, which is the structural version of that guarantee."""
    wavelengths = np.asarray(wavelengths_nm, dtype=np.float64)
    sample = np.asarray(sample_values, dtype=np.float64)
    reference = np.asarray(reference_values, dtype=np.float64)
    return FormulaSpectrum(
        wavelengths_nm=wavelengths,
        values=formula_values(sample, reference, formula_key),
        sample_values=sample,
        reference_values=reference,
        formula_key=str(formula_key).strip().lower(),
        passband=None if passband is None else np.asarray(passband, dtype=np.float64),
        band=None if band is None else np.asarray(band, dtype=np.float64),
    )


def _window_index(x: np.ndarray, y: np.ndarray, wl_min: float | None, wl_max: float | None) -> np.ndarray:
    """The positions (into the arrays given) of the finite points within [wl_min, wl_max], in wavelength order. ``_windowed`` and the passband fit both use it,
    so the points a fit sees and the passband rows that belong to them are chosen by one piece of code."""
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    keep = np.isfinite(x) & np.isfinite(y)
    if wl_min is not None:
        keep &= x >= float(wl_min)
    if wl_max is not None:
        keep &= x <= float(wl_max)
    index = np.flatnonzero(keep)
    return index[np.argsort(x[index])]


def _windowed(x: np.ndarray, y: np.ndarray, wl_min: float | None, wl_max: float | None):
    """Finite points within [wl_min, wl_max], sorted by wavelength.

    Shared by every function below so the fit and the metric can never
    disagree about which points are in the window - in the old app each
    one re-implemented this same block."""
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    index = _window_index(x, y, wl_min, wl_max)
    return x[index], y[index]


def _passband_polynomial(x: np.ndarray, y: np.ndarray, moments: np.ndarray, degree: int) -> np.polynomial.Polynomial:
    """The polynomial of *degree* whose passband-averaged values at the points *x* (the bands' centres of gravity, ascending) fit *y* best in the least-squares sense
    (``spectral_passband`` module docstring). The same steps as ``Polynomial.fit`` (scaled variable on [-1, 1], columns scaled to unit norm, the same ``rcond``) with
    the Vandermonde matrix replaced by ``passband_vander``; with bands of zero width the two give the same polynomial to rounding."""
    x_min, x_max = float(x[0]), float(x[-1])
    half, middle = (x_max - x_min) / 2.0, (x_max + x_min) / 2.0
    design = passband_vander(x, moments, degree, middle, half)
    scale = np.sqrt(np.sum(design * design, axis=0))
    scale[scale == 0.0] = 1.0
    solution = np.linalg.lstsq(design / scale, y, rcond=x.size * np.finfo(np.float64).eps)[0]
    return np.polynomial.Polynomial(solution / scale, domain=[x_min, x_max], window=[-1.0, 1.0]).convert()


def fit_polynomial(
    wavelengths_nm,
    values,
    poly_order: int = 3,
    wl_min: float | None = None,
    wl_max: float | None = None,
    sample_count: int = 400,
    moments: np.ndarray | None = None,
) -> FitResult:
    """A polynomial fitted through the points (inside the window). ``moments`` (``[point, order + 1]``, aligned with the points): the central moments of each
    point's measured passband, for the full-profile spectral correction; the polynomial then is the *underlying* curve, and the points are its passband averages."""
    if moments is None:
        x, y = _windowed(wavelengths_nm, values, wl_min, wl_max)
        passbands = None
    else:
        x_all = np.asarray(wavelengths_nm, dtype=np.float64)
        index = _window_index(x_all, values, wl_min, wl_max)
        x, y, passbands = x_all[index], np.asarray(values, dtype=np.float64)[index], np.asarray(moments, dtype=np.float64)[index]
    if x.size < 2:
        return FitResult(x.copy(), y.copy())

    # Capped at half the point count, not (point count - 1): letting order
    # approach the point count turns the fit into a near-exact interpolation
    # through every point, noise included, which for a polynomial means wild
    # oscillation - worst right at the ends of the range. Since the peak/
    # centroid search below always considers x_min/x_max as fallback
    # candidates, a large oscillation spike at one edge can outscore the real
    # peak and get reported as the metric, landing the "peak" at the edge of
    # the fitted window instead of near the actual feature. Halving the cap
    # keeps enough residual points for the fit to average out noise instead
    # of chasing it.
    effective_order = min(max(int(poly_order), 1), max(int(x.size) // 2, 1))
    if passbands is not None and float(x[-1]) > float(x[0]):
        polynomial = _passband_polynomial(x, y, passbands, effective_order)
    else:
        polynomial = np.polynomial.Polynomial.fit(x, y, effective_order).convert()
    x_min, x_max = float(np.min(x)), float(np.max(x))

    if x_max <= x_min:
        fitted_x = np.asarray([x_min], dtype=np.float64)
    else:
        fitted_x = np.linspace(x_min, x_max, max(int(sample_count), int(x.size)))
    fitted_y = np.asarray(polynomial(fitted_x), dtype=np.float64)

    # The true maximum of a polynomial on a closed interval is at a
    # stationary point or at an endpoint - so both are candidates, rather
    # than taking an argmax over the sampled curve.
    derivative = polynomial.deriv()
    critical = derivative.roots()
    critical = critical.real[np.abs(critical.imag) < 1.0e-8]
    critical = critical[(critical >= x_min) & (critical <= x_max)]
    candidate_x = np.concatenate([np.asarray([x_min, x_max], dtype=np.float64), np.asarray(critical, dtype=np.float64)])
    candidate_y = np.asarray(polynomial(candidate_x), dtype=np.float64)
    peak_wavelength = peak_value = None
    finite = np.isfinite(candidate_x) & np.isfinite(candidate_y)
    if np.any(finite):
        candidate_x, candidate_y = candidate_x[finite], candidate_y[finite]
        peak_index = int(np.argmax(candidate_y))
        peak_wavelength = float(candidate_x[peak_index])
        peak_value = float(candidate_y[peak_index])

    # Analytic, not trapezoidal: the polynomial's own integral is exact,
    # where the gaussian case below has to integrate its sampled curve.
    centroid = None
    integral = polynomial.integ()
    weighted_integral = (polynomial * np.polynomial.Polynomial([0.0, 1.0])).integ()
    area = float(integral(x_max) - integral(x_min))
    if np.isfinite(area) and abs(area) > 1.0e-12:
        weighted_area = float(weighted_integral(x_max) - weighted_integral(x_min))
        centroid_value = weighted_area / area
        if np.isfinite(centroid_value):
            centroid = float(np.clip(centroid_value, x_min, x_max))

    return FitResult(
        fitted_wavelengths_nm=fitted_x,
        fitted_values=fitted_y,
        coefficients=np.asarray(polynomial.coef, dtype=np.float64),
        peak_wavelength_nm=peak_wavelength,
        centroid_nm=centroid,
        peak_value=peak_value,
    )


def _gaussian_model(x: np.ndarray, amplitude: float, center: float, sigma: float, offset: float) -> np.ndarray:
    return amplitude * np.exp(-((x - center) ** 2) / (2.0 * sigma * sigma)) + offset


def _banded_gaussian_model(band_sigma: np.ndarray):
    """``_gaussian_model`` averaged over each point's filter band (a Gaussian of standard deviation ``band_sigma``): ``(sigma / tau) exp(-d^2 / 2 tau^2)``, ``tau^2 = sigma^2 + band_sigma^2``."""
    var = np.asarray(band_sigma, dtype=np.float64) ** 2

    def model(x: np.ndarray, amplitude: float, center: float, sigma: float, offset: float) -> np.ndarray:
        u = sigma * sigma + var
        return amplitude * (sigma / np.sqrt(u)) * np.exp(-((x - center) ** 2) / (2.0 * u)) + offset

    return model


def fit_gaussian(
    wavelengths_nm,
    values,
    wl_min: float | None = None,
    wl_max: float | None = None,
    sample_count: int = 400,
    fast_first: bool = True,
    solved: np.ndarray | None = None,
    band: np.ndarray | None = None,
) -> FitResult:
    """`coefficients` holds `[amplitude, center, sigma, offset]`. ``band`` (``[point, 3]`` ``FormulaSpectrum.band``, aligned with the points): the filter bands of the full-profile spectral
    correction; the fit then models each point as the peak averaged over its band and the coefficients are those of the underlying peak.
     ``solved``: these coefficients from the batch solver (the Spectra panel solves
    all its spectra in one call, 2026-11-03), so the solver is not run again; everything after the solve is the same.

    Solved by `gaussian_fit.solve_gaussian` (centre and width iterated, amplitude and offset solved directly; the same solver the Sensorgram
    uses for all cubes at once). Where that does not converge - in practice a fit window of a handful of points around the top, where the width
    runs away because the data do not determine a bell - scipy's `curve_fit` is tried, as it was before the solver existed, so such a cube still
    gets a value. `fast_first=False` goes straight to scipy (for a spectrum the solver has just failed on).

    Returns an empty `FitResult` - the same shape as the too-few-points case - when there aren't enough points for 4 parameters or when
    `curve_fit` fails to converge as well. A stuck, flat or very noisy spectrum should cost that one cube its metric, not kill the run."""
    band_sigma = None
    if band is None:
        x, y = _windowed(wavelengths_nm, values, wl_min, wl_max)
    else:
        x_all = np.asarray(wavelengths_nm, dtype=np.float64)
        index = _window_index(x_all, values, wl_min, wl_max)
        x, y, band_sigma = x_all[index], np.asarray(values, dtype=np.float64)[index], np.asarray(band, dtype=np.float64)[index, 0]
    if x.size < 4:
        return FitResult(x.copy(), y.copy())

    x_min, x_max = float(np.min(x)), float(np.max(x))
    coefficients = None if solved is None else np.asarray(solved, dtype=np.float64)
    if coefficients is None and fast_first:
        params, converged = solve_gaussian(x, y[None, :], band_sigma=band_sigma)
        if converged[0]:
            coefficients = params[0]
    if coefficients is None:
        offset_guess = float(np.min(y))
        amplitude_guess = float(np.max(y) - offset_guess)
        center_guess = float(x[int(np.argmax(y))])
        sigma_guess = max((x_max - x_min) / 6.0, 1.0e-3)
        try:
            coefficients, _covariance = curve_fit(
                _gaussian_model if band_sigma is None else _banded_gaussian_model(band_sigma), x, y,
                p0=[amplitude_guess, center_guess, sigma_guess, offset_guess],
                maxfev=10000,
            )
        except (RuntimeError, ValueError):
            return FitResult(x.copy(), y.copy())

    amplitude, center, sigma, offset = coefficients
    sigma = abs(float(sigma))

    if x_max <= x_min:
        fitted_x = np.asarray([x_min], dtype=np.float64)
    else:
        fitted_x = np.linspace(x_min, x_max, max(int(sample_count), int(x.size)))
    fitted_y = np.asarray(_gaussian_model(fitted_x, amplitude, center, sigma, offset), dtype=np.float64)

    peak_wavelength = float(np.clip(center, x_min, x_max))
    peak_value = float(_gaussian_model(np.asarray([peak_wavelength]), amplitude, center, sigma, offset)[0])

    # Computed the same way as the polynomial's, so "Centroid" stays a
    # comparable number regardless of which fit produced the curve - for a
    # symmetric gaussian it lands on the centre anyway.
    centroid = None
    area = float(np.trapezoid(fitted_y, fitted_x))
    if np.isfinite(area) and abs(area) > 1.0e-12:
        weighted_area = float(np.trapezoid(fitted_y * fitted_x, fitted_x))
        centroid_value = weighted_area / area
        if np.isfinite(centroid_value):
            centroid = float(np.clip(centroid_value, x_min, x_max))

    return FitResult(
        fitted_wavelengths_nm=fitted_x,
        fitted_values=fitted_y,
        coefficients=np.asarray([amplitude, center, sigma, offset], dtype=np.float64),
        peak_wavelength_nm=peak_wavelength,
        centroid_nm=centroid,
        peak_value=peak_value,
    )


def fit_voigt(
    wavelengths_nm,
    values,
    wl_min: float | None = None,
    wl_max: float | None = None,
    sample_count: int = 400,
    fast_first: bool = True,
    solved: np.ndarray | None = None,
    band: np.ndarray | None = None,
) -> FitResult:
    """(``solved`` and ``band``: as for ``fit_gaussian``; the Voigt fit reads the band's mean energy and energy width, columns 1-2.) A Voigt peak on a flat offset, fitted in photon energy (``voigt_fit.py``, 2026-11-02). ``coefficients`` holds ``voigt_fit.VOIGT_PARAMS``:
    ``[amplitude, centre_ev, sigma_ev, gamma_ev, offset]``.

    Solved by ``voigt_fit.solve_voigt`` (the batch solver, here one spectrum); where it does not converge, by scipy's ``least_squares`` from the
    same start (``fast_first=False``: scipy straight away). Like the Gaussian: the curve is sampled at ``max(400, n)`` wavelengths between the
    window's ends, the maximum is the centre's wavelength (clipped to the window) and the centroid is that of the sampled curve in nm. An empty
    ``FitResult`` (no metric: a gap) for fewer than 5 points or when both solvers fail."""
    from .voigt_fit import model as voigt_model
    from .voigt_fit import peak_wavelength_nm, solve_voigt, solve_voigt_scipy

    energy_band = None
    if band is None:
        x, y = _windowed(wavelengths_nm, values, wl_min, wl_max)
    else:
        x_all = np.asarray(wavelengths_nm, dtype=np.float64)
        index = _window_index(x_all, values, wl_min, wl_max)
        x, y = x_all[index], np.asarray(values, dtype=np.float64)[index]
        energy_band = (np.asarray(band, dtype=np.float64)[index, 1], np.asarray(band, dtype=np.float64)[index, 2])
    if x.size < 5:
        return FitResult(x.copy(), y.copy())
    x_min, x_max = float(np.min(x)), float(np.max(x))
    coefficients = None if solved is None else np.asarray(solved, dtype=np.float64)
    if coefficients is None and fast_first:
        params, converged = solve_voigt(x, y[None, :], band=energy_band)
        if converged[0]:
            coefficients = params[0]
    if coefficients is None:
        coefficients = solve_voigt_scipy(x, y, band=energy_band)
        if coefficients is None:
            return FitResult(x.copy(), y.copy())
    fitted_x = np.asarray([x_min]) if x_max <= x_min else np.linspace(x_min, x_max, max(int(sample_count), int(x.size)))
    fitted_y = voigt_model(fitted_x, coefficients)[0]
    peak_wavelength = float(np.clip(peak_wavelength_nm(coefficients)[0], x_min, x_max))
    peak_value = float(voigt_model(np.asarray([peak_wavelength]), coefficients)[0, 0])
    centroid = None
    area = float(np.trapezoid(fitted_y, fitted_x))
    if np.isfinite(area) and abs(area) > 1.0e-12:
        centroid_value = float(np.trapezoid(fitted_y * fitted_x, fitted_x)) / area
        if np.isfinite(centroid_value):
            centroid = float(np.clip(centroid_value, x_min, x_max))
    return FitResult(
        fitted_wavelengths_nm=fitted_x,
        fitted_values=np.asarray(fitted_y, dtype=np.float64),
        coefficients=np.asarray(coefficients, dtype=np.float64),
        peak_wavelength_nm=peak_wavelength,
        centroid_nm=centroid,
        peak_value=peak_value,
    )


def fit_spectrum(
    spectrum: FormulaSpectrum,
    fit_method: str,
    *,
    poly_order: int = 3,
    wl_min: float | None = None,
    wl_max: float | None = None,
    gaussian_fast_first: bool = True,
    solved: np.ndarray | None = None,
) -> FitResult | None:
    """Single dispatch point for "which fit does this method key use" -
    both the spectrum plot and the sensorgram loop go through here rather
    than duplicating the choice, the same role the old app's
    `fit_curve_for_method` played.

    Returns `None` for `"none"`, which is a real setting, not a failure:
    the metric is then read straight off the measured points (see
    `metric_from_spectrum`). `None` and an empty `FitResult` mean different
    things - "no fit was asked for" versus "a fit was asked for and did not
    converge"."""
    key = str(fit_method).strip().lower()
    if key == "none":
        return None
    if key == "template":  # not a curve fitted to this spectrum alone: it needs the ROI's reference (fit_and_metric); never fall through to the polynomial
        raise ValueError("The template shift needs the reference spectrum of the ROI: use fit_and_metric(..., template=...).")
    if key == "response":  # learned from every ROI of the group, not from one spectrum (scan_trace.response_traces); never fall through to the polynomial
        raise ValueError("The response shape is not a fit of one spectrum: it is computed for every ROI at once (scan_trace.response_traces).")
    if key == "gaussian":
        return fit_gaussian(spectrum.wavelengths_nm, spectrum.values, wl_min=wl_min, wl_max=wl_max, fast_first=gaussian_fast_first, solved=solved, band=spectrum.band)
    if key == "voigt":
        return fit_voigt(spectrum.wavelengths_nm, spectrum.values, wl_min=wl_min, wl_max=wl_max, fast_first=gaussian_fast_first, solved=solved, band=spectrum.band)
    return fit_polynomial(
        spectrum.wavelengths_nm, spectrum.values,
        poly_order=poly_order, wl_min=wl_min, wl_max=wl_max, moments=spectrum.passband,
    )


def metric_from_fit(fit: FitResult, metric_key: str) -> tuple[float | None, float | None]:
    """The metric as (x, y) - a wavelength and the curve's value there."""
    key = str(metric_key).strip().lower()
    if key == "maximum":
        return fit.peak_wavelength_nm, fit.peak_value
    if key == "centroid":
        if fit.centroid_nm is None:
            return None, None
        if fit.fitted_wavelengths_nm.size and fit.fitted_values.size:
            return fit.centroid_nm, float(np.interp(fit.centroid_nm, fit.fitted_wavelengths_nm, fit.fitted_values))
        return fit.centroid_nm, None
    return None, None


def metric_from_fit_in_range(fit: FitResult, fit_method: str, metric: MetricSettings) -> tuple[float | None, float | None]:
    """``metric_from_fit`` with the metric range applied: when the centroid is to be read from part of the fitted curve only (``metric.ranged_centroid``),
    it is read from that part (``metric_range.range_centroid``); in every other case it is ``metric_from_fit``. The one place that decides this."""
    if not metric.ranged_centroid or fit.fitted_wavelengths_nm.size < 2 or fit.fitted_values.size != fit.fitted_wavelengths_nm.size:
        return metric_from_fit(fit, metric.metric_key)
    x, y = fit.fitted_wavelengths_nm, fit.fitted_values
    coefficients = fit.coefficients
    if str(fit_method).strip().lower() == "gaussian" and coefficients is not None and coefficients.shape[-1] == 4:
        amplitude, centre, sigma, _offset = (float(v) for v in coefficients)
        if gaussian_centre_applies(metric, float(x[0]), float(x[-1]), float(x[1] - x[0]), amplitude, centre, sigma)[0]:  # the same rule as the batch route (trace_fit._gaussian_group)
            value = float(np.clip(centre, x[0], x[-1]))
            return value, float(np.interp(value, x, y))
    base = curve_base(str(fit_method), coefficients[None, :] if coefficients is not None else None, y[None, :])
    centroid = float(range_centroid(x, y[None, :], base, metric)[0])
    if not np.isfinite(centroid):
        return None, None
    return centroid, float(np.interp(centroid, x, y))


def metric_from_spectrum(
    spectrum: FormulaSpectrum,
    metric_key: str,
    *,
    wl_min: float | None = None,
    wl_max: float | None = None,
) -> tuple[float | None, float | None]:
    """The same two metrics read straight off the measured points, for when
    the fit method is `"none"`. Maximum is a plain argmax; centroid is the
    intensity-weighted mean wavelength by trapezoidal integration - both
    well-defined without a fitted curve."""
    x, y = _windowed(spectrum.wavelengths_nm, spectrum.values, wl_min, wl_max)
    if x.size == 0:
        return None, None

    key = str(metric_key).strip().lower()
    if key == "maximum":
        peak_index = int(np.argmax(y))
        return float(x[peak_index]), float(y[peak_index])
    if key == "centroid":
        if x.size < 2:
            return float(x[0]), float(y[0])
        area = float(np.trapezoid(y, x))
        if not np.isfinite(area) or abs(area) < 1.0e-12:
            return None, None
        centroid = float(np.trapezoid(y * x, x)) / area
        if not np.isfinite(centroid):
            return None, None
        centroid = float(np.clip(centroid, float(x[0]), float(x[-1])))
        return centroid, float(np.interp(centroid, x, y))
    return None, None


def metric_value(
    spectrum: FormulaSpectrum,
    fit_method: str,
    metric_key: str,
    *,
    poly_order: int = 3,
    wl_min: float | None = None,
    wl_max: float | None = None,
) -> tuple[float | None, float | None]:
    """Layer 3 in one call: spectrum -> (metric wavelength, metric value).

    The wavelength is what a sensorgram plots - a peak *shifting* is the
    measurement. The second value is the curve height there, used to place
    a marker on the spectrum plot."""
    fit = fit_spectrum(spectrum, fit_method, poly_order=poly_order, wl_min=wl_min, wl_max=wl_max)
    if fit is None:
        return metric_from_spectrum(spectrum, metric_key, wl_min=wl_min, wl_max=wl_max)
    return metric_from_fit(fit, metric_key)


def template_fit_and_metric(spectrum: FormulaSpectrum, template: ReferenceTemplate) -> tuple[FitResult, float | None, float | None]:
    """The template shift of one spectrum (``template_shift.py``) as a fit: the curve ``a T(w - d) + b`` through the measured points, the position (template peak + shift) and the
    curve's height there. ``coefficients`` of the result are ``[shift_nm, scale, offset, tilt]`` for this method. A spectrum with no shift gives an empty curve and no position."""
    wavelengths = np.asarray(spectrum.wavelengths_nm, dtype=np.float64)
    order = np.argsort(wavelengths, kind="stable")
    wavelengths, values = wavelengths[order], np.asarray(spectrum.values, dtype=np.float64)[order]
    fit = fit_template_shift(template, wavelengths, values[None, :], np.isfinite(values)[None, :])
    shift = float(fit.shift_nm[0])
    if not np.isfinite(shift):
        return FitResult(np.empty(0), np.empty(0), np.array([np.nan, np.nan, np.nan, np.nan])), None, None
    scale, offset = float(fit.scale[0]), float(fit.offset[0])
    x, y = fitted_curve(template, wavelengths, shift, scale, offset)
    position = float(fit.position_nm[0])
    height = scale * float(template.evaluate(template.spline(), np.array([template.position_nm]))[0]) + offset
    result = FitResult(
        x, y, np.array([shift, scale, offset, float(fit.tilt[0])]), peak_wavelength_nm=position, centroid_nm=None, peak_value=height,
    )
    return result, position, height


def fit_and_metric(
    spectrum: FormulaSpectrum, metric: MetricSettings, *, gaussian_fast_first: bool = True, template: ReferenceTemplate | None = None,
    solved: np.ndarray | None = None,
) -> tuple[FitResult | None, float | None, float | None]:
    """The fit (None for "no fit") and the metric position and height read off it - or, without a fit, off the measured points. The one place
    that decides this, so the Spectra panel (one cube) and the Sensorgram (every cube) cannot disagree. May raise what the fit raises.

    The template shift (``metric.fit_method == "template"``) needs ``template``, the reference spectrum of this ROI (``template_shift.build_template``); without it this raises
    ``ValueError`` rather than quietly using another method. Window, order and maximum / centroid are not read for it."""
    if metric.uses_template:
        if template is None:
            raise ValueError("The template shift needs the reference spectrum of the ROI (no reference cube has data for it).")
        return template_fit_and_metric(spectrum, template)
    wl_min, wl_max = spectrum_window(spectrum.wavelengths_nm, spectrum.values, metric)
    fit = fit_spectrum(
        spectrum, metric.fit_method, poly_order=metric.poly_order, wl_min=wl_min, wl_max=wl_max,
        gaussian_fast_first=gaussian_fast_first, solved=solved,
    )
    if fit is None:
        x, y = metric_from_spectrum(spectrum, metric.metric_key, wl_min=wl_min, wl_max=wl_max)
    else:
        x, y = metric_from_fit_in_range(fit, metric.fit_method, metric)
    return fit, x, y
