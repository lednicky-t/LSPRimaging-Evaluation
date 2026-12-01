"""The Gaussian solver of ``gaussian_fit.solve_gaussian`` compiled with numba (2026-12-01). Pure numpy + numba, no Qt. **Optional**: used only where ``gaussian_fit.use_compiled_solver`` switched it on
(the Sensorgram's helper processes); the numpy solver stays the reference, the fallback and the only path for the spectral-correction band.

**What it is.** The same algorithm, one spectrum at a time in plain loops: variable projection over (centre, sigma) with the amplitude and offset solved at every step, exact Newton steps where the curvature is
positive definite (else Gauss-Newton), Levenberg-Marquardt damping, a step accepted only when the cost goes down, and the same stopping rules and constants (``gaussian_fit`` module docstring has the maths; the
formulas below are those of ``_reduced_terms``, with the residual-curvature sums taken directly over the points). The numpy solver spends its time on memory traffic over ~45 temporary
``[spectrum, point]`` arrays per pass (~12 us per spectrum); the loop here touches 26 points a few times (~4 us). Measured on the maintainer's scan, 63 720 spectra: 0.26 s against 0.78-0.89 s; through
``trace_fit`` for all 160 ROIs x 2655 cubes, one thread: Gaussian 2.0-2.2x, Voigt (whose first guess is this solver) 1.5-1.8x (``docs/gaussian_solver_cost_2026-12-01.md``).

**Same results, not the same bits.** Sums are taken in order (numpy sums pairwise) and ``exp`` is the compiler's, so a converged centre differs from the numpy solver's by <= ~1e-7 nm (the stop-point noise any rounding
change causes; trace noise is 0.13 nm), and the same spectra converge. Per spectrum the result does not depend on the batch it is in (sequential loops, nothing shared between rows).

**Why single-threaded.** The helper processes are the parallelism (worker counts come from ``lspr_core.perf``); numba's own threads would oversubscribe them. **Why not in the window's process.** The first ever call
compiles (~5 s of Python-heavy work that would take the interpreter lock from the window); later processes load the compiled code from numba's on-disk cache (~0.25 s) and importing numba costs 0.5-0.7 s. The helper
processes pay that at start-up, off the GUI.
"""

from __future__ import annotations

import math

import numpy as np
from numba import njit

_MAX_ITERATIONS = 100
_CONVERGED_REDUCTION = 1.0e-12  # (the constants of gaussian_fit, kept equal by a test)
_CONVERGED_STEP = 1.0e-9
_DAMPING_LIMIT = 1.0e12
_MAX_SIGMA_SPANS = 100.0
_TINY = 1.0e-300
_DAMPING_START = 1.0
_SHRINK = 10.0


@njit(cache=True)
def _linear(x, y, c, s, bell, bell_centred, residual):
    """The bell at (c, s), its centred version and the residual of the best straight-line fit of ``y`` against it; returns ``(amplitude, offset, sum of squares of the centred bell, cost)``."""
    n = x.size
    s2 = s * s
    bell_mean = 0.0
    for k in range(n):
        d = x[k] - c
        bell[k] = math.exp(-(d * d) / (2.0 * s2))
        bell_mean += bell[k]
    bell_mean /= n
    y_mean = 0.0
    for k in range(n):
        y_mean += y[k]
    y_mean /= n
    sum_bb = 0.0
    sum_by = 0.0
    for k in range(n):
        bell_centred[k] = bell[k] - bell_mean
        sum_bb += bell_centred[k] * bell_centred[k]
        sum_by += bell_centred[k] * (y[k] - y_mean)
    amplitude = sum_by / sum_bb
    offset = y_mean - amplitude * bell_mean
    cost = 0.0
    for k in range(n):
        residual[k] = (y[k] - y_mean) - amplitude * bell_centred[k]
        cost += residual[k] * residual[k]
    return amplitude, offset, sum_bb, 0.5 * cost


@njit(cache=True)
def _solve_row(x, y, span, out):
    """Fit one spectrum; ``out`` = ``[amplitude, centre, sigma, offset]`` when it returns True (converged)."""
    n = x.size
    bell = np.empty(n)
    bell_centred = np.empty(n)
    residual = np.empty(n)
    top = 0
    for k in range(1, n):
        if y[k] > y[top]:
            top = k
    c = x[top]
    s = max(span / 6.0, 1.0e-3)
    damping = _DAMPING_START
    amplitude, offset, sum_bb, cost = _linear(x, y, c, s, bell, bell_centred, residual)
    if not (math.isfinite(cost) and sum_bb > _TINY):
        return False
    converged = False
    have_terms = True  # bell / bell_centred / residual / amplitude / sum_bb / cost are those of (c, s)
    for _iteration in range(_MAX_ITERATIONS):
        if not have_terms:
            amplitude, offset, sum_bb, cost = _linear(x, y, c, s, bell, bell_centred, residual)
            have_terms = True
        s2 = s * s
        s4 = s2 * s2
        mean_c = 0.0
        mean_s = 0.0
        for k in range(n):
            d = x[k] - c
            mean_c += bell[k] * d / s2
            mean_s += bell[k] * (d * d) / (s2 * s)
        mean_c /= n
        mean_s /= n
        bc_gc = 0.0
        bc_gs = 0.0
        gc_gc = 0.0
        gc_gs = 0.0
        gs_gs = 0.0
        r_c = 0.0
        r_s = 0.0
        for k in range(n):
            d = x[k] - c
            d2 = d * d
            g_c = bell[k] * d / s2
            g_s = bell[k] * d2 / (s2 * s)
            bc_gc += bell_centred[k] * g_c
            bc_gs += bell_centred[k] * g_s
            gc_gc += g_c * g_c
            gc_gs += g_c * g_s
            gs_gs += g_s * g_s
            r_c += residual[k] * g_c
            r_s += residual[k] * g_s
        beta_c = bc_gc / sum_bb
        beta_s = bc_gs / sum_bb
        cc = gc_gc - n * mean_c * mean_c - sum_bb * beta_c * beta_c
        cs = gc_gs - n * mean_c * mean_s - sum_bb * beta_c * beta_s
        ss = gs_gs - n * mean_s * mean_s - sum_bb * beta_s * beta_s
        a2 = amplitude * amplitude
        gn_cc = a2 * cc
        gn_cs = a2 * cs
        gn_ss = a2 * ss
        grad_c = -amplitude * r_c
        grad_s = -amplitude * r_s
        rg_cc = 0.0
        rg_cs = 0.0
        rg_ss = 0.0
        for k in range(n):
            d = x[k] - c
            d2 = d * d
            rb = residual[k] * bell[k]
            rg_cc += rb * (d2 / s4 - 1.0 / s2)
            rg_cs += rb * (d * (d2 / (s4 * s) - 2.0 / (s2 * s)))
            rg_ss += rb * (d2 * (d2 / (s4 * s2) - 3.0 / s4))
        h_cc = gn_cc - amplitude * rg_cc + 2.0 * amplitude * r_c * beta_c - r_c * r_c / sum_bb
        h_cs = gn_cs - amplitude * rg_cs + amplitude * (r_s * beta_c + r_c * beta_s) - r_c * r_s / sum_bb
        h_ss = gn_ss - amplitude * rg_ss + 2.0 * amplitude * r_s * beta_s - r_s * r_s / sum_bb
        m_cc = gn_cc
        m_cs = gn_cs
        m_ss = gn_ss
        if math.isfinite(h_cc) and math.isfinite(h_cs) and math.isfinite(h_ss) and h_cc > 0.0 and h_cc * h_ss - h_cs * h_cs > 0.0:
            m_cc = h_cc  # the exact curvature where it is positive definite, the Gauss-Newton matrix elsewhere
            m_cs = h_cs
            m_ss = h_ss
        d_cc = m_cc * (1.0 + damping)
        d_ss = m_ss * (1.0 + damping)
        det = d_cc * d_ss - m_cs * m_cs
        step_c = -(d_ss * grad_c - m_cs * grad_s) / det
        step_s = -(d_cc * grad_s - m_cs * grad_c) / det
        predicted = -(step_c * grad_c + step_s * grad_s)
        new_c = c + step_c
        new_s = s + step_s
        better = False
        new_cost = cost
        if math.isfinite(new_c) and math.isfinite(new_s) and new_s > 0.0 and math.isfinite(det):
            t_amplitude, t_offset, t_sum_bb, new_cost = _linear(x, y, new_c, new_s, bell, bell_centred, residual)  # (overwrites the arrays)
            better = math.isfinite(new_cost) and t_sum_bb > _TINY and new_cost < cost
            if better:  # the trial point becomes the current one: its terms are already in the arrays
                amplitude = t_amplitude
                offset = t_offset
                sum_bb = t_sum_bb
            else:
                have_terms = False
        nothing_left = predicted <= _CONVERGED_REDUCTION * cost or cost <= _TINY
        small_step = abs(step_c) <= _CONVERGED_STEP * span and abs(step_s) <= _CONVERGED_STEP * s
        if better:
            c = new_c
            s = new_s
            cost = new_cost
            damping = max(damping / _SHRINK, 1.0e-12)
        else:
            damping = damping * 4.0
        blown = better and new_s > _MAX_SIGMA_SPANS * span  # a width of 100 spans is a parabola, not a bell
        done = (nothing_left or (better and small_step)) and not blown
        if done:
            converged = True
            break
        if blown or ((not better) and damping > _DAMPING_LIMIT):
            return False
    if not converged:
        return False
    amplitude, offset, sum_bb, cost = _linear(x, y, c, s, bell, bell_centred, residual)
    if not (math.isfinite(amplitude) and math.isfinite(offset) and sum_bb > _TINY):
        return False
    out[0] = amplitude
    out[1] = c
    out[2] = s
    out[3] = offset
    return True


@njit(cache=True)
def _solve_all(x, y):
    n = y.shape[0]
    params = np.full((n, 4), np.nan)
    converged = np.zeros(n, dtype=np.bool_)
    span = max(x[-1] - x[0], 1.0e-12)
    row = np.empty(4)
    for i in range(n):
        if _solve_row(x, y[i], span, row):
            converged[i] = True
            params[i, 0] = row[0]
            params[i, 1] = row[1]
            params[i, 2] = row[2]
            params[i, 3] = row[3]
    return params, converged


def solve(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """``gaussian_fit.solve_gaussian`` for point samples (no band): ``(params [n, 4] = amplitude, centre, sigma, offset (NaN where not converged), converged [n])``."""
    return _solve_all(np.ascontiguousarray(x, dtype=np.float64), np.ascontiguousarray(y, dtype=np.float64))


def warm() -> None:
    """Load (or, the first time on this machine, compile) the kernel by running it once on a small spectrum, so the first real call does not wait for it."""
    grid = np.linspace(500.0, 750.0, 26)
    solve(grid, 0.4 * np.exp(-0.5 * ((grid - 620.0) / 40.0) ** 2)[None, :] + 0.1)
