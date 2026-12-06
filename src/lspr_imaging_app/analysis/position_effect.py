"""**Estimate effect** of the position correction (2026-12-06): how much switching it on would change the ROI signals, measured on the user's own data.
Pure (no Qt); the runner works off the GUI thread.

Maintainer decision (`docs/corrections_unification_plan_2026-12-06.md` section 13): the position correction is optional and the user decides from a
**measured** hint, not a rule of thumb. This is the benchmark A1 of that plan, done in the app:

1. **Where.** Up to ``MAX_WINDOWS`` stretches of ``WINDOW_CUBES`` consecutive cubes where the correction moves the image most (`choose_windows`):
   where it changes nothing, it cannot help.
2. **Scan** those cubes twice with the app's own scan engine: with today's transforms (chromatic only) and with the position correction added
   (ROIs exact, masks by whole pixels, as when applied). Nothing is written: the session's ``scan.h5`` is not touched.
3. **Fit** each sample ROI (against its own rim) with the session's formula and metric, in the Sensorgram's helper process (`TracePool`). For the
   template shift the session's reference cubes are scanned too, so the template is the one the Sensorgram uses.
4. **Compare** per ROI and stretch: **noise** = SD of successive cube differences / sqrt(2) (slow real signal hardly enters it) and **drift** = mean
   of the last fifth minus the first fifth of the stretch (only meaningful without a solution change in the stretch). Medians over ROIs, plus how
   many ROIs got better or worse by more than 3 %.

Not covered: the spectral correction is not applied to these fits (both sides alike, so the comparison holds); linked reference ROIs are not
pooled (each sample ROI against its own rim, as stored); the response metric (it needs every ROI and the groups at once) is refused.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np

from ..progress import Cancelled
from .scan import scan_cubes
from .scan_jobs import ScanSource, build_scan_plan
from .settings import MetricSettings
from .trace_fit import TraceInput, traces_from_inputs

WINDOW_CUBES = 40  # cubes per stretch: enough cube-to-cube differences for a noise figure, short enough to be quick
MAX_WINDOWS = 3
BETTER, WORSE = 0.97, 1.03  # a ROI's noise ratio (on / off) beyond these counts as better / worse

SAMPLE, REFERENCE = 0, 1


@dataclass(frozen=True)
class Window:
    first: int  # cube numbers, inclusive
    last: int
    cubes: tuple[int, ...]
    moved_px: float  # how far the correction moves the image within the stretch (largest minus smallest, at the corner)


@dataclass(frozen=True)
class WindowEffect:
    window: Window
    rois: int  # sample ROIs with a value
    noise_off: float  # median over ROIs, in the metric's unit (nm for a peak position)
    noise_on: float
    noise_ratio: float  # median of the per-ROI ratios on / off
    better: int
    worse: int
    drift_off: float  # median |drift|
    drift_on: float


@dataclass(frozen=True)
class EffectReport:
    windows: tuple[WindowEffect, ...]
    metric: str  # what was compared, in words
    largest_shift_px: float
    seconds: float

    def summary(self) -> str:
        """One sentence for the status bar."""
        if not self.windows:
            return "Estimate effect: nothing to compare (the correction moves no stretch of cubes)."
        ratios = [w.noise_ratio for w in self.windows if math.isfinite(w.noise_ratio)]
        drift = [abs(w.drift_on) - abs(w.drift_off) for w in self.windows if math.isfinite(w.drift_on) and math.isfinite(w.drift_off)]
        noise = [w.noise_off for w in self.windows if math.isfinite(w.noise_off)]
        if not ratios:
            return "Estimate effect: no ROI gave a value in the compared cubes."
        change = (min(ratios) - 1.0) * 100, (max(ratios) - 1.0) * 100
        text = f"Estimate effect: with the position correction the noise changes by {change[0]:+.1f} to {change[1]:+.1f} %"
        if drift and noise:
            text += f", the drift by {min(drift) * 1e3:+.0f} to {max(drift) * 1e3:+.0f} pm (noise ~{np.median(noise) * 1e3:.0f} pm)"
        return text + f". {self.verdict()}"

    def verdict(self) -> str:
        """A plain judgement from the numbers (the user decides)."""
        ratios = np.array([w.noise_ratio for w in self.windows if math.isfinite(w.noise_ratio)])
        if not ratios.size:
            return ""
        if np.all(ratios < BETTER):
            return "It lowers the noise here: worth switching on."
        if np.all(ratios > WORSE):
            return "It raises the noise here: better left off."
        drift_gain = [abs(w.drift_off) - abs(w.drift_on) for w in self.windows]
        noise = float(np.nanmedian([w.noise_off for w in self.windows]))
        if drift_gain and math.isfinite(noise) and min(drift_gain) > noise / 3:
            return "Noise unchanged, but the drift is clearly lower with it."
        return "No clear effect on these data: switching it on is optional."


def movement_px(shift_px: np.ndarray, angle_rad: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    """How far each cube's correction moves the image corner: [cube, (x, y)] in px (shift plus rotation at the half diagonal, by sign)."""
    r = math.hypot((shape[1] - 1) / 2.0, (shape[0] - 1) / 2.0)
    return np.column_stack([shift_px[:, 0] + angle_rad * r, shift_px[:, 1] + angle_rad * r])


def choose_windows(cubes: Sequence[int], moves_px: np.ndarray, length: int = WINDOW_CUBES, count: int = MAX_WINDOWS) -> tuple[Window, ...]:
    """Up to ``count`` non-overlapping stretches of ``length`` consecutive entries of ``cubes`` (ascending) where the correction changes most
    (range of x plus range of y of ``moves_px`` [cube, 2]); in cube order. Stretches where it changes nothing are left out. Fewer cubes than
    ``length``: one stretch of all."""
    cubes = np.asarray(cubes, dtype=np.int64)
    moves = np.asarray(moves_px, dtype=np.float64).reshape(-1, 2)
    n = cubes.size
    if n < 2:
        return ()
    length = min(int(length), n)
    scores = np.array([np.ptp(moves[i:i + length, 0]) + np.ptp(moves[i:i + length, 1]) for i in range(n - length + 1)])
    chosen: list[int] = []
    for i in np.argsort(-scores, kind="stable"):
        if scores[i] <= 0 or len(chosen) >= count:
            break
        if all(abs(int(i) - j) >= length for j in chosen):
            chosen.append(int(i))
    out = []
    for i in sorted(chosen):
        part = cubes[i:i + length]
        out.append(Window(int(part[0]), int(part[-1]), tuple(int(c) for c in part), float(scores[i])))
    return tuple(out)


def noise(trace: np.ndarray) -> float:
    """SD of successive differences / sqrt(2) over the finite values (NaN with fewer than 5)."""
    x = np.asarray(trace, dtype=np.float64)
    x = x[np.isfinite(x)]
    return float(np.std(np.diff(x), ddof=1) / math.sqrt(2)) if x.size >= 5 else float("nan")


def drift(trace: np.ndarray) -> float:
    """Mean of the last fifth minus the first fifth of the finite values (NaN with fewer than 5)."""
    x = np.asarray(trace, dtype=np.float64)
    x = x[np.isfinite(x)]
    if x.size < 5:
        return float("nan")
    k = max(x.size // 5, 1)
    return float(np.mean(x[-k:]) - np.mean(x[:k]))


def compare(window: Window, rows: np.ndarray, off: dict[int, np.ndarray], on: dict[int, np.ndarray]) -> WindowEffect:
    """The effect in one stretch. ``rows``: the positions of the stretch's cubes in the traces; ``off`` / ``on``: ROI id -> trace."""
    ids = sorted(set(off) & set(on))
    n_off = np.array([noise(off[i][rows]) for i in ids])
    n_on = np.array([noise(on[i][rows]) for i in ids])
    d_off = np.array([drift(off[i][rows]) for i in ids])
    d_on = np.array([drift(on[i][rows]) for i in ids])
    ok = np.isfinite(n_off) & np.isfinite(n_on) & (n_off > 0)
    ratio = n_on[ok] / n_off[ok]

    def med(a: np.ndarray) -> float:
        return float(np.nanmedian(a)) if np.isfinite(a).any() else float("nan")

    return WindowEffect(
        window, int(ok.sum()), med(n_off), med(n_on), float(np.median(ratio)) if ratio.size else float("nan"),
        int(np.sum(ratio < BETTER)), int(np.sum(ratio > WORSE)), med(np.abs(d_off)), med(np.abs(d_on)),
    )


# -- the run (off the GUI thread) ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class EffectRequest:
    """What `run_effect` needs. ``off`` / ``on``: snapshots (`scan_jobs.snapshot_source`, taken on the GUI thread) of the same cubes, with today's
    transforms and with the position correction. ``extra_cubes``: scanned too but not compared (the template shift's reference cubes)."""

    off: ScanSource
    on: ScanSource
    windows: tuple[Window, ...]
    extra_cubes: tuple[int, ...]
    sample_ids: frozenset[int]
    formula_key: str
    metric: MetricSettings
    largest_shift_px: float
    processes: int | None = None  # scan workers: None = automatic (`lspr_core.perf`); tests 1


FitRunner = Callable[..., tuple[dict[int, np.ndarray], bool]]  # `TracePool.run`


def _scan(source: ScanSource, cubes: list[int], report: Callable[[float, str], None], cancelled: Callable[[], bool] | None,
          span: tuple[float, float], label: str, processes: int | None):
    plan = build_scan_plan(source, cubes=cubes)
    shape = (len(cubes), len(plan.roi_ids), len(plan.wavelength_axis_nm), 2)
    mean = np.full(shape, np.nan)
    valid = np.zeros(shape, dtype=np.int32)
    done = [0]

    def progress(_fraction: float, _message: str) -> None:  # reports only; Stop goes through ``cancelled`` (scan_cubes raises Cancelled itself)
        report(span[0] + (span[1] - span[0]) * done[0] / max(len(cubes), 1), f"{label}: cube {done[0]} of {len(cubes)}")

    for res in scan_cubes(plan.jobs, plan.settings, processes=processes, progress=progress, cancelled=cancelled):
        cols = list(plan.axis_positions[res.cube_pos])
        mean[res.cube_pos][:, cols, :] = res.values["mean"]
        valid[res.cube_pos][:, cols, :] = res.n_valid
        done[0] += 1
    return plan, mean, valid


def _inputs(plan, mean: np.ndarray, valid: np.ndarray, cubes: list[int], sample_ids: frozenset[int]) -> list[tuple[int, TraceInput]]:
    wl = np.asarray(plan.wavelength_axis_nm, dtype=np.float64)
    out = []
    for r, roi_id in enumerate(plan.roi_ids):
        if int(roi_id) not in sample_ids:
            continue
        s, ref = mean[:, r, :, SAMPLE], mean[:, r, :, REFERENCE]
        usable = np.isfinite(s) & np.isfinite(ref) & (valid[:, r, :, SAMPLE] > 0) & (valid[:, r, :, REFERENCE] > 0)
        out.append((int(roi_id), TraceInput(wl, s, ref, usable, usable.any(axis=1), np.asarray(cubes, dtype=np.int64))))
    return out


def run_effect(request: EffectRequest, fit: FitRunner | None, *, progress: Callable[[float, str], None] | None = None,
               cancelled: Callable[[], bool] | None = None) -> EffectReport:
    """Scan, fit and compare (see the module docstring). ``fit``: `TracePool.run` (None: fit in this thread, slower). Raises `Cancelled`,
    ValueError (the response metric; nothing to compare)."""
    if request.metric.uses_response:
        raise ValueError("The response metric needs every ROI and the groups at once; choose another metric to estimate the effect.")
    if not request.windows:
        raise ValueError("The position correction moves no stretch of cubes: there is nothing to compare.")
    started = time.perf_counter()

    def check(fraction: float, message: str) -> None:
        if cancelled is not None and cancelled():
            raise Cancelled()
        if progress is not None:
            progress(min(max(fraction, 0.0), 1.0), message)

    def report(fraction: float, message: str) -> None:
        if progress is not None:
            progress(min(max(fraction, 0.0), 1.0), message)

    cubes = sorted({c for w in request.windows for c in w.cubes} | set(request.extra_cubes))
    check(0.0, "Scanning without the correction")
    plan_off, mean_off, valid_off = _scan(request.off, cubes, report, cancelled, (0.0, 0.35), "Scanning without the correction", request.processes)
    check(0.35, "Scanning with the correction")
    plan_on, mean_on, valid_on = _scan(request.on, cubes, report, cancelled, (0.35, 0.7), "Scanning with the correction", request.processes)
    if list(plan_off.roi_ids) != list(plan_on.roi_ids):
        raise RuntimeError("The ROIs changed between the two scans of the estimate; run it again.")
    traces: list[dict[int, np.ndarray]] = []
    for k, (plan, mean, valid) in enumerate(((plan_off, mean_off, valid_off), (plan_on, mean_on, valid_on))):
        jobs = _inputs(plan, mean, valid, cubes, request.sample_ids)
        check(0.7 + 0.15 * k, "Fitting")
        if fit is not None:
            done, stopped = fit(jobs, request.formula_key, request.metric, cancelled=cancelled)
            if stopped:
                raise Cancelled()
        else:
            done = dict(zip([i for i, _ in jobs], traces_from_inputs([j for _, j in jobs], request.formula_key, request.metric)))
        traces.append(done)
    position = {c: i for i, c in enumerate(cubes)}
    effects = tuple(compare(w, np.array([position[c] for c in w.cubes]), traces[0], traces[1]) for w in request.windows)
    check(1.0, "Done")
    metric = "peak position (template shift)" if request.metric.uses_template else f"{request.metric.metric_key} ({request.metric.fit_method})"
    return EffectReport(effects, metric, float(request.largest_shift_px), time.perf_counter() - started)
