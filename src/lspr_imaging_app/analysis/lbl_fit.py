"""Layer-by-layer (LbL) fit: one saturating exponential per ROI, and the initial shift per bilayer S0 from it. Pure, no Qt, no files.

Screen purpose (of the numbers): how strongly a ROI's resonance answers the first bilayers (S0, nm per bilayer; the surface counterpart of S_bulk), from the LbL
series of one ROI (`lbl_series.lbl_points`: one step mean per cycle). One fit per ROI: per-ROI values are fitted and averaged, never one fit of an averaged curve.

**Model** (Jung/Campbell 1998 for SPR; Haes/Van Duyne 2004 for LSPR), with n the cycle counted from the origin cycle (n = cycle - origin):

    y(n) = B + A * (1 - exp(-n / tau))

y is the step mean of the line as drawn (not the accumulated shift): every point then has its own, independent SEM, and the free offset B takes the start level
(the accumulated shift ``mean_k - mean_0`` would share the error of cycle 0 between all points). A is the saturation height (the trace unit), tau the decay in bilayers.

**S0 = A / tau**: the slope of the curve at the origin cycle, the shift the first bilayer after the origin would give if the curve were still straight there. It is
defined even when the series stops before the curve levels off, where A and tau alone are not (they then trade off against each other; S0 stays stable: trial on
real data, `docs/unfinished_ideas_plan_2026-12-04.md`, Item 17). Its uncertainty counts that correlation (the fit's covariance of A and tau).

**Which cycles** (`LblFitOptions`, all saved with the session by the caller):

- ``start_cycle`` (default 3): the first cycle fitted after the origin; the origin is the cycle before it (so the fit's first point is the origin cycle, n = 0).
  Leaving out the first cycles is usual: the first bilayers form poorly.
- the end, by ``end_rule``: ``END_FALLS`` (default) stops before the shift per cycle has gone against the rise ``falls_in_row`` times in a row (default 2; one alone is
  often noise), ``END_LAST`` at ``last_cycle``, ``END_ALL`` at the last cycle with a value. ``last_cycle``, when given, caps every rule. The decline after the top is not
  part of the near-field model (trial: it starts at cycles 17-21 on every line, whatever its sensitivity), so the default leaves it out.
- A cycle with no value is left out; it neither ends the window nor counts as a fall.

**Direction.** A wavelength shifts up as the film grows, an energy down. The fit works on the rise: the sign is taken from the first cycles of the window (the mean of
the first three shifts after the origin), the data are flipped when it is negative, and A, B and S0 are flipped back. The limits on A apply to the size of the rise.

**Fit.** Weighted least squares (weights 1 / SEM^2; `WEIGHT_EQUAL` = every cycle the same), bounded (`tau_min` .. `tau_max`, `a_min` .. `a_max`), scipy's trust-region
reflective solver. Uncertainties as for S_bulk (`bulk_sensitivity`): from the points' own uncertainties, raised by the Birge ratio ``max(1, sqrt(chi2_red))`` when the
points scatter about the curve more than their error bars allow, never lowered. Unweighted, the scatter alone sets them (``absolute_sigma=False``).

**Flags** (the result keeps every number; a flag says how far to trust it, never hides it):

- ``FLAG_NOT_LEVELLED``: the window is shorter than ``levelled_factor * tau`` (default 2): A and tau are poorly defined; S0 still holds.
- ``FLAG_POOR_FIT`` (`mark_poor_fits`, over all ROIs fitted together): ``chi2_red > poor_fit_factor * the median chi2_red`` (default 3): this ROI's curve
  follows the model much worse than the other ROIs' do (e.g. a second, faster component). Relative, not a fixed limit, because the model rarely fits to the noise
  (the SEMs are too small with smoothing, and the film is not an ideal exponential: real data, chi2_red median 4.2, 90 % 11); a fixed limit of 2 flagged 83 % of the
  ROIs, the factor 3 flags 9 %. The fit is there to characterise ROIs, so the flag marks the odd ones out.
- ``FLAG_AT_LIMIT``: tau or A ended on one of its limits: the limit, not the data, set it.
- No numbers, with ``reason``: too few points (``min_points``, default 5), or the solver failed.
"""

from __future__ import annotations

import math
import warnings
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

import numpy as np

END_FALLS = "falls"
END_LAST = "last"
END_ALL = "all"
END_RULES = (END_FALLS, END_LAST, END_ALL)

WEIGHT_INVERSE_VARIANCE = "inverse_variance"
WEIGHT_EQUAL = "equal"
WEIGHTINGS = (WEIGHT_INVERSE_VARIANCE, WEIGHT_EQUAL)

FLAG_NOT_LEVELLED = "not levelled off"
FLAG_POOR_FIT = "poor fit"
FLAG_AT_LIMIT = "at a limit"

_N_PARAMETERS = 3  # B, A, tau
_DIRECTION_SHIFTS = 3  # shifts after the origin that set the direction of the rise
_LIMIT_REL = 1e-6  # a parameter within this (relative) of a limit counts as on it

NAN = float("nan")


@dataclass(frozen=True)
class LblFitOptions:
    """What the fit takes: which cycles, the limits, the weighting and the flag thresholds. Defaults are the maintainer's rules from the trial of 2026-12-24."""

    start_cycle: int = 3
    end_rule: str = END_FALLS
    falls_in_row: int = 2
    last_cycle: int | None = None  # caps every end rule; required by END_LAST
    weighting: str = WEIGHT_INVERSE_VARIANCE
    tau_min: float = 0.3  # bilayers
    tau_max: float = 100.0  # bilayers
    a_min: float = 0.0  # trace unit, size of the rise
    a_max: float = math.inf
    min_points: int = 5
    levelled_factor: float = 2.0
    poor_fit_factor: float = 3.0  # times the median chi2_red of the ROIs fitted together

    def problem(self) -> str:
        """Empty when the options can be used, else why not (in words for the user)."""
        if self.end_rule not in END_RULES:
            return f"unknown end rule {self.end_rule!r}"
        if self.weighting not in WEIGHTINGS:
            return f"unknown weighting {self.weighting!r}"
        if self.start_cycle < 1:
            return "the first fitted cycle must be 1 or later (the cycle before it is the origin)"
        if self.end_rule == END_LAST and self.last_cycle is None:
            return "the end rule 'last cycle' needs a last cycle"
        if self.last_cycle is not None and self.last_cycle < self.start_cycle:
            return "the last cycle must not be before the first fitted cycle"
        if self.falls_in_row < 1:
            return "the number of falls in a row must be 1 or more"
        if not (0.0 < self.tau_min < self.tau_max):
            return "the decay limits need 0 < minimum < maximum"
        if not (self.a_min < self.a_max) or self.a_min < 0.0:
            return "the height limits need 0 <= minimum < maximum"
        if not self.poor_fit_factor > 1.0:
            return "the poor-fit factor must be more than 1 (times the median)"
        if self.min_points < _N_PARAMETERS + 1:
            return f"a fit needs at least {_N_PARAMETERS + 1} points"
        return ""


@dataclass(frozen=True)
class LblFit:
    """One ROI's fit. NaN where a number cannot be given (``reason`` then says why); ``flags`` say how far to trust the numbers that are there."""

    s0: float  # A / tau, trace unit per bilayer, signed as the data
    s0_u: float
    a: float  # saturation height, trace unit, signed as the data
    a_u: float
    tau: float  # bilayers
    tau_u: float
    offset: float  # B, the fitted level at the origin cycle
    chi2_red: float  # NaN unweighted or with no degrees of freedom
    origin_cycle: int
    end_cycle: int  # the last cycle in the window (-1 when there is none)
    n_points: int
    reason: str = ""
    flags: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return math.isfinite(self.s0)

    def curve(self, cycles: Sequence[float]) -> np.ndarray:
        """The fitted curve at `cycles` (absolute cycle numbers), for drawing; NaN without a fit."""
        n = np.asarray(cycles, dtype=np.float64) - self.origin_cycle
        if not self.ok:
            return np.full(n.shape, NAN)
        return self.offset + self.a * (1.0 - np.exp(-n / self.tau))


def _no_fit(origin: int, end: int, n: int, reason: str) -> LblFit:
    return LblFit(NAN, NAN, NAN, NAN, NAN, NAN, NAN, NAN, origin, end, n, reason)


def fit_window(means: Sequence[float], options: LblFitOptions) -> tuple[int, int, int]:
    """``(origin, end, sign)`` of the fit window over `means` (one per cycle, cycle 0 first; NaN = no value): the cycles from ``origin`` to ``end`` both included,
    and the direction of the rise (+1 or -1). ``end`` is -1 when no cycle after the origin has a value."""
    y = np.asarray(means, dtype=np.float64)
    origin = options.start_cycle - 1
    last = len(y) - 1 if options.last_cycle is None else min(len(y) - 1, options.last_cycle)
    if options.end_rule == END_LAST:
        last = min(last, int(options.last_cycle))  # (problem() guarantees a last cycle)
    finite = [k for k in range(origin, last + 1) if math.isfinite(y[k])] if origin < len(y) else []
    if len(finite) < 2 or finite[0] != origin:
        return origin, -1, 1
    shifts = [y[b] - y[a] for a, b in zip(finite, finite[1:])]
    head = shifts[:_DIRECTION_SHIFTS]
    sign = -1 if sum(head) < 0 else 1
    end = finite[-1]
    if options.end_rule == END_FALLS:
        run = 0
        for i, shift in enumerate(shifts):  # shift i goes from finite[i] to finite[i + 1]
            run = run + 1 if sign * shift <= 0 else 0
            if run == options.falls_in_row:
                end = finite[i + 1 - options.falls_in_row]  # the cycle before the first fall of the run
                break
    return origin, end, sign


def fit_lbl(means: Sequence[float], sems: Sequence[float], options: LblFitOptions | None = None) -> LblFit:
    """Fit one ROI's LbL series: `means` and `sems` are its step means and their SEMs per cycle (cycle 0 first; NaN = no value)."""
    from scipy.optimize import curve_fit  # (imported here: scipy is slow to import, and only the fit needs it)

    options = options or LblFitOptions()
    problem = options.problem()
    if problem:
        raise ValueError(problem)
    y_all = np.asarray(means, dtype=np.float64)
    s_all = np.asarray(sems, dtype=np.float64)
    if y_all.shape != s_all.shape:
        raise ValueError("means and sems must have the same length")
    origin, end, sign = fit_window(y_all, options)
    if end < 0:
        return _no_fit(origin, end, 0, f"needs a value at the origin cycle {origin} and at least one after it")
    cycles = np.arange(origin, end + 1)
    y, s = y_all[origin:end + 1], s_all[origin:end + 1]
    use = np.isfinite(y)
    weighted = options.weighting == WEIGHT_INVERSE_VARIANCE
    if weighted:
        use &= np.isfinite(s) & (s > 0.0)  # a point with no uncertainty cannot be weighted; left out, never given a guessed weight
    n_points = int(use.sum())
    if n_points < options.min_points:
        return _no_fit(origin, end, n_points, f"{n_points} cycles in the window, the fit needs {options.min_points}")
    x = (cycles[use] - origin).astype(np.float64)
    y = sign * y[use]
    s = s[use] if weighted else None

    rise = float(np.max(y) - y[0])
    tau0 = min(max(4.0, options.tau_min * 1.5), options.tau_max * 0.9)
    a0 = min(max(rise * 1.2, options.a_min * 1.1, 1e-3), options.a_max * 0.9 if math.isfinite(options.a_max) else math.inf)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # a poorly defined covariance is reported through the numbers (inf / NaN), not a warning
            p, cov = curve_fit(
                _model, x, y, p0=[float(y[0]), a0, tau0], sigma=s, absolute_sigma=weighted,
                bounds=([-np.inf, options.a_min, options.tau_min], [np.inf, options.a_max, options.tau_max]), method="trf", maxfev=20000,
            )
    except (RuntimeError, ValueError) as exc:
        return _no_fit(origin, end, n_points, f"the fit did not converge ({exc})")

    b, a, tau = (float(v) for v in p)
    dof = n_points - _N_PARAMETERS
    residual = y - _model(x, b, a, tau)
    chi2_red = float(np.sum((residual / s) ** 2)) / dof if weighted and dof > 0 else NAN
    if weighted and math.isfinite(chi2_red):
        cov = cov * max(1.0, chi2_red)  # Birge ratio, squared: raised when the points scatter more than their error bars, never lowered
    var_a, var_tau, cov_a_tau = float(cov[1, 1]), float(cov[2, 2]), float(cov[1, 2])
    s0 = a / tau
    var_s0 = var_a / tau**2 + var_tau * a**2 / tau**4 - 2.0 * cov_a_tau * a / tau**3  # S0 = A / tau, first-order propagation with the A-tau correlation
    flags = []
    if (end - origin) < options.levelled_factor * tau:
        flags.append(FLAG_NOT_LEVELLED)
    if _on_limit(tau, options.tau_min, options.tau_max) or _on_limit(a, options.a_min, options.a_max):
        flags.append(FLAG_AT_LIMIT)
    return LblFit(
        sign * s0, _sqrt(var_s0), sign * a, _sqrt(var_a), tau, _sqrt(var_tau), sign * b, chi2_red, origin, end, n_points, flags=tuple(flags),
    )


def fit_many(series: Sequence[tuple[object, Sequence[float], Sequence[float]]], options: LblFitOptions) -> list[tuple[object, LblFit]]:
    """`fit_lbl` for each ``(key, means, sems)``: ``[(key, fit)]`` in the same order. One task of the helper process (`TracePool.run_batches`); each ROI is fitted
    on its own, so the results do not depend on how the ROIs are cut into tasks. The poor-fit flag needs all ROIs together: the caller adds it (`mark_poor_fits`)."""
    return [(key, fit_lbl(means, sems, options)) for key, means, sems in series]


def mark_poor_fits(fits: Sequence[LblFit], options: LblFitOptions | None = None) -> tuple[list[LblFit], float]:
    """`fits` with ``FLAG_POOR_FIT`` added where ``chi2_red > poor_fit_factor * median``, and that median (NaN when no fit has a chi2_red: unweighted or none
    fitted). The median is over the fits given: the caller passes the ROIs fitted together (one session's sample ROIs), and shows the median with the flag."""
    options = options or LblFitOptions()
    chi2 = [f.chi2_red for f in fits if f.ok and math.isfinite(f.chi2_red)]
    if not chi2:
        return list(fits), NAN
    median = float(np.median(chi2))
    limit = options.poor_fit_factor * median
    out = [
        replace(f, flags=f.flags + (FLAG_POOR_FIT,)) if f.ok and math.isfinite(f.chi2_red) and f.chi2_red > limit and FLAG_POOR_FIT not in f.flags else f
        for f in fits
    ]
    return out, median


def _model(n: np.ndarray, b: float, a: float, tau: float) -> np.ndarray:
    return b + a * (1.0 - np.exp(-n / tau))


def _sqrt(var: float) -> float:
    return math.sqrt(var) if math.isfinite(var) and var >= 0.0 else NAN


def _on_limit(value: float, low: float, high: float) -> bool:
    scale = max(abs(value), 1e-12)
    return abs(value - low) <= _LIMIT_REL * scale or (math.isfinite(high) and abs(high - value) <= _LIMIT_REL * scale)
