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

**Fit.** Weighted least squares (weights 1 / SEM^2; `WEIGHT_EQUAL` = every cycle the same), bounded (`tau_min` .. `tau_max`, `a_min` .. `a_max`). Uncertainties as
for S_bulk (`bulk_sensitivity`): from the points' own uncertainties, raised by the Birge ratio ``max(1, sqrt(chi2_red))`` when the points scatter about the curve more
than their error bars allow, never lowered. Unweighted, the scatter alone sets them (as scipy's ``curve_fit(absolute_sigma=False)``).

**Solver: variable projection, every ROI at once** (`_solve`). For a fixed tau the model is linear in B and A, so their best values have a closed form (weighted
linear least squares; A clamped to its limits, B then the best for that A: the exact minimum of a convex quadratic with A bounded). Only tau is searched: chi2(tau)
on a log grid over ``tau_min .. tau_max`` for all ROIs together, the best grid point refined by golden-section search, the two limits and the grid point tried too.
The search covers the whole tau range, so a second, shallower minimum cannot trap it. The covariance is the inverse of JᵀWJ with the analytic Jacobian at the minimum,
by `curve_fit`'s own recipe (SVD, near-zero singular values dropped). Against `curve_fit(method="trf")` on the 12-24 LbL session (1,710 ROIs): the same chi2 in every
ROI (within 4e-10), S0 / A / tau and their uncertainties within 1e-5 relative (median 2e-8; where chi2 is flat), 0.6 s instead of 9-11 s
(`docs/lbl_fit_speed_2026-12-31.md`). A ROI's points are padded to the length of its own series (the same for every ROI of a run), so its numbers do not depend
on which ROIs are fitted with it.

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
_TAU_GRID = 64  # log-spaced tau values searched first (1.7e-9 in log tau after the golden steps; 60 already found every minimum on real data)
_GOLDEN_STEPS = 48  # golden-section steps between the grid neighbours of the best grid point
_CHUNK_ROIS = 256  # ROIs solved together: bounds the memory of the grid search (ROIs x grid x cycles) to a few MB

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
        if not (0.0 < self.tau_min < self.tau_max) or not math.isfinite(self.tau_max):
            return "the decay limits need 0 < minimum < maximum, both finite"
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


@dataclass(frozen=True)
class _Points:
    """One ROI's points as the solver takes them: n from the origin, the data turned to a rise, the SEMs (None unweighted), and the length of its series
    (what the points are padded to)."""

    x: np.ndarray
    y: np.ndarray
    s: np.ndarray | None
    origin: int
    end: int
    sign: int
    length: int


def fit_lbl(means: Sequence[float], sems: Sequence[float], options: LblFitOptions | None = None) -> LblFit:
    """Fit one ROI's LbL series: `means` and `sems` are its step means and their SEMs per cycle (cycle 0 first; NaN = no value)."""
    return fit_many([(None, means, sems)], options or LblFitOptions())[0][1]


def fit_many(series: Sequence[tuple[object, Sequence[float], Sequence[float]]], options: LblFitOptions) -> list[tuple[object, LblFit]]:
    """The fit of each ``(key, means, sems)``: ``[(key, fit)]`` in the same order. One task of the helper process (`TracePool.run_batches`). The ROIs are solved
    together but each on its own numbers, so the results do not depend on how the ROIs are cut into tasks (pinned by a test). The poor-fit flag needs all ROIs
    together: the caller adds it (`mark_poor_fits`)."""
    problem = options.problem()
    if problem:
        raise ValueError(problem)
    fits: list[LblFit | None] = []
    todo: dict[int, list[tuple[int, _Points]]] = {}  # series length -> [(index, points)]
    for i, (_key, means, sems) in enumerate(series):
        found = _points(means, sems, options)
        if isinstance(found, LblFit):
            fits.append(found)
        else:
            fits.append(None)
            todo.setdefault(found.length, []).append((i, found))
    for group in todo.values():
        for start in range(0, len(group), _CHUNK_ROIS):
            chunk = group[start:start + _CHUNK_ROIS]
            b, a, tau = _solve([p for _i, p in chunk], options)
            for k, (i, p) in enumerate(chunk):
                fits[i] = _finish(p, float(b[k]), float(a[k]), float(tau[k]), options)
    return [(key, fit) for (key, _m, _s), fit in zip(series, fits)]  # type: ignore[misc]


def _points(means: Sequence[float], sems: Sequence[float], options: LblFitOptions) -> _Points | LblFit:
    """The window and the points of one ROI; an `LblFit` without numbers (with the reason) when there is nothing to fit."""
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
    return _Points(x, sign * y[use], s[use] if weighted else None, origin, end, sign, len(y_all))


def _solve(points: Sequence[_Points], options: LblFitOptions) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(B, A, tau) of each ROI at its least-squares minimum within the limits, all ROIs at once (variable projection; see the module docstring). The ROIs must
    share one series length: each is padded to it with points of weight 0, which add exact zeros to every sum."""
    m, length = len(points), points[0].length
    x = np.zeros((m, length))
    y = np.zeros((m, length))
    w = np.zeros((m, length))
    for i, p in enumerate(points):
        k = len(p.x)
        x[i, :k], y[i, :k] = p.x, p.y
        w[i, :k] = 1.0 if p.s is None else 1.0 / p.s**2
    w_sum = w.sum(axis=-1)
    y_mean = (w * y).sum(axis=-1) / w_sum

    def profile(tau: np.ndarray, xs: np.ndarray, ys: np.ndarray, ws: np.ndarray, w_sums: np.ndarray, y_means: np.ndarray):
        """chi2 (the weighted sum of squares), A and B at these tau values: the best B and A for each, A within its limits. Shapes: tau (rois,) with 2-D points,
        or (rois, grid) with points (rois, 1, cycles)."""
        g = 1.0 - np.exp(-xs / tau[..., None])
        g_mean = (ws * g).sum(axis=-1) / w_sums
        dg = g - g_mean[..., None]
        a = (ws * dg * (ys - y_means[..., None])).sum(axis=-1) / (ws * dg * dg).sum(axis=-1)
        a = np.clip(a, options.a_min, options.a_max)
        b = y_means - a * g_mean
        r = ys - b[..., None] - a[..., None] * g
        return (ws * r * r).sum(axis=-1), a, b

    def on(tau: np.ndarray):
        return profile(tau, x, y, w, w_sum, y_mean)

    grid = np.geomspace(options.tau_min, options.tau_max, _TAU_GRID)
    chi_grid = profile(np.broadcast_to(grid, (m, _TAU_GRID)), x[:, None, :], y[:, None, :], w[:, None, :], w_sum[:, None], y_mean[:, None])[0]
    best = np.argmin(chi_grid, axis=1)
    log_grid = np.log(grid)
    lo, hi = log_grid[np.maximum(best - 1, 0)], log_grid[np.minimum(best + 1, _TAU_GRID - 1)]
    ratio = (math.sqrt(5.0) - 1.0) / 2.0
    c, d = hi - ratio * (hi - lo), lo + ratio * (hi - lo)
    fc, fd = on(np.exp(c))[0], on(np.exp(d))[0]
    for _ in range(_GOLDEN_STEPS):  # golden-section search on log tau, every ROI one step at a time
        left = fc < fd  # the minimum is in [lo, d]
        hi, lo = np.where(left, d, hi), np.where(left, lo, c)
        c, d = np.where(left, hi - ratio * (hi - lo), d), np.where(left, c, lo + ratio * (hi - lo))
        fc, fd = np.where(left, on(np.exp(c))[0], fd), np.where(left, fc, on(np.exp(d))[0])
    # the refined minimum, the best grid point and the two limits (a limit can be the minimum): the lowest chi2 of the four, the first of equals
    candidates = np.stack([np.exp((lo + hi) / 2.0), grid[best], np.full(m, options.tau_min), np.full(m, options.tau_max)])
    results = [on(t) for t in candidates]
    pick = np.argmin(np.stack([r[0] for r in results]), axis=0)
    rows = np.arange(m)
    tau = candidates[pick, rows]
    a = np.stack([r[1] for r in results])[pick, rows]
    b = np.stack([r[2] for r in results])[pick, rows]
    return b, a, tau


def _finish(p: _Points, b: float, a: float, tau: float, options: LblFitOptions) -> LblFit:
    """The numbers, uncertainties and flags of one ROI at its minimum."""
    n_points = len(p.x)
    if not (math.isfinite(b) and math.isfinite(a) and math.isfinite(tau)):
        return _no_fit(p.origin, p.end, n_points, "the fit found no finite minimum")
    weighted = p.s is not None
    dof = n_points - _N_PARAMETERS
    residual = p.y - _model(p.x, b, a, tau)
    sigma = p.s if weighted else np.ones(n_points)
    ssr = float(np.sum((residual / sigma) ** 2))
    cov = _covariance(p.x, sigma, a, tau)
    chi2_red = ssr / dof if weighted and dof > 0 else NAN
    if weighted:
        if math.isfinite(chi2_red):
            cov = cov * max(1.0, chi2_red)  # Birge ratio, squared: raised when the points scatter more than their error bars, never lowered
    else:
        cov = cov * (ssr / dof if dof > 0 else math.inf)  # unweighted: the scatter about the curve sets the uncertainties
    var_a, var_tau, cov_a_tau = float(cov[1, 1]), float(cov[2, 2]), float(cov[1, 2])
    s0 = a / tau
    var_s0 = var_a / tau**2 + var_tau * a**2 / tau**4 - 2.0 * cov_a_tau * a / tau**3  # S0 = A / tau, first-order propagation with the A-tau correlation
    flags = []
    if (p.end - p.origin) < options.levelled_factor * tau:
        flags.append(FLAG_NOT_LEVELLED)
    if _on_limit(tau, options.tau_min, options.tau_max) or _on_limit(a, options.a_min, options.a_max):
        flags.append(FLAG_AT_LIMIT)
    s = p.sign
    return LblFit(s * s0, _sqrt(var_s0), s * a, _sqrt(var_a), tau, _sqrt(var_tau), s * b, chi2_red, p.origin, p.end, n_points, flags=tuple(flags))


def _covariance(x: np.ndarray, sigma: np.ndarray, a: float, tau: float) -> np.ndarray:
    """The covariance of (B, A, tau) for unit-scaled residuals: (JᵀJ)⁻¹ of the Jacobian divided by the SEMs, by `curve_fit`'s recipe (SVD; singular values
    below eps · size · the largest are dropped, so a direction the data do not fix, e.g. tau with A on its limit 0, adds no variance)."""
    e = np.exp(-x / tau)
    jac = np.column_stack([np.ones_like(x), 1.0 - e, -a * x * e / tau**2]) / sigma[:, None]
    _u, sv, vt = np.linalg.svd(jac, full_matrices=False)
    keep = sv > np.finfo(np.float64).eps * max(jac.shape) * sv[0]
    return (vt[keep].T / sv[keep] ** 2) @ vt[keep]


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
