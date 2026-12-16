"""Is one static chromatic correction good for the whole run? An extension of the landmark Run (2026-12-01).

The app applies **one** correction (fitted on the reference cube) to every cube. That is right only while the optics do not change during the
measurement. When "check stability" is ticked in the Chromatic settings, Run does its normal landmark search on the reference cube and then
this: it repeats the automatic landmark fit on cubes spread evenly over the run (0, 25, 50, 75, 100 % of the spectral cubes), each time
**with the reference wavelength of that same cube**, and compares every cube's correction with the reference cube's. The reference cube's own
fit (the one Run installs) is the baseline and is not repeated.

- Same method as the lab study (`docs/chromatic_landmark_lab_findings_2026-10-04.md`, "Is the correction static or time dependent?"): a
  stage shift between cubes is removed by construction, because each cube is measured against its own reference wavelength.
- **The number is a distance in pixels of the processed image** (after rotate / flip / crop): at each wavelength (the reference wavelength
  itself left out, it is the identity in both) the two corrections are applied to a grid of points over the *whole* image and the distance
  between where they send each point is taken. `max_px` is the largest such distance over all points and wavelengths ("the worst point"),
  `rms_px` the root mean square over all of them.
- **Noise floor:** two landmark sets on the *same* cube already differ by about 0.07 px rms / 0.24 px worst point (lab table), so a
  difference below that is not drift. `STABLE_MAX_PX` is set just above it.
- Everything the cube runs use is the caller's: the same landmark settings as a normal Run, the same fit (`fit_wavelength_transforms`, as
  `ChromaticModule.refit` calls it) - so a cube's row here is the correction that a Run on that cube would have produced.

Pure computation, like `auto_landmarks.py`: images come in through `load_image(cube, wavelength_nm)`, progress and cancellation follow the
rule in CLAUDE.md. Nothing is written anywhere and the module's own correction is never touched.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np

from ...applog.events import log_event
from ...progress import Cancelled, ProgressCallback
from .auto_landmarks import AutoLandmarkError, AutoLandmarkParams, AutoLandmarkResult, detect_and_track
from .wavelength_interpolation import fit_wavelength_transforms

__all__ = [
    "CubeStability",
    "PROBE_FRACTIONS",
    "STABLE_MAX_PX",
    "StabilityResult",
    "compare_transforms",
    "correction_extent_px",
    "probe_cubes",
    "run_stability_check",
    "transforms_from_result",
]

logger = logging.getLogger(__name__)

PROBE_FRACTIONS = (0.0, 0.25, 0.5, 0.75, 1.0)
"""Where in the run (as a fraction of the spectral cubes, by position) the cubes are taken."""

STABLE_MAX_PX = 0.3
"""Worst-point difference (px) up to which the cubes count as agreeing. Just above the same-cube noise floor (0.24 px worst point between two
landmark sets, lab 2026-10-04); the cubes of the lab run that agreed were at 0.10-0.18, the liquid-exchange cube at 0.67. A reading of that
table, not a measured threshold: change it here if the maintainer wants it stricter or looser."""

_GRID_X, _GRID_Y = 9, 6  # evaluation points over the image, corners and edges included (that is where a scale difference is largest)


@dataclass(frozen=True)
class CubeStability:
    """One cube's correction compared with the reference cube's."""

    cube_index: int
    run_fraction: float
    """Position of the cube among the spectral cubes, 0 = first, 1 = last."""
    is_reference: bool
    kept_count: int = 0
    fit_error_px: float = 0.0
    """The cube's own leave-one-out landmark fit error (px): how noisy its measurement is."""
    rms_px: float = 0.0
    max_px: float = 0.0
    worst_wavelength_nm: float = 0.0
    error: str = ""
    """Why this cube could not be measured (empty = measured). Shown, never hidden: a cube whose landmarks cannot be followed is itself a finding."""


@dataclass(frozen=True)
class StabilityResult:
    baseline_cube: int
    reference_wavelength_nm: float
    rows: tuple[CubeStability, ...]
    """Ascending cube index; includes the reference cube's own row (zero difference by definition)."""
    correction_px: float
    """How far the reference cube's correction moves a point at most (px): the size the differences are small or large against."""
    image_shape: tuple[int, int]
    stable_max_px: float = STABLE_MAX_PX

    @property
    def compared(self) -> tuple[CubeStability, ...]:
        """The rows that were measured against the reference (not the reference itself, not the failed ones)."""
        return tuple(row for row in self.rows if not row.is_reference and not row.error)

    @property
    def failed(self) -> tuple[CubeStability, ...]:
        return tuple(row for row in self.rows if row.error)

    @property
    def worst(self) -> CubeStability | None:
        compared = self.compared
        return max(compared, key=lambda row: row.max_px) if compared else None

    @property
    def stable(self) -> bool:
        worst = self.worst
        return not self.failed and (worst is None or worst.max_px <= self.stable_max_px)


def probe_cubes(spectral_cubes: Sequence[int], fractions: Sequence[float] = PROBE_FRACTIONS) -> tuple[int, ...]:
    """The cubes at `fractions` of the run, by position in the sorted list of spectral cubes; duplicates (a short run) are dropped."""
    cubes = sorted({int(c) for c in spectral_cubes})
    if not cubes:
        return ()
    last = len(cubes) - 1
    return tuple(sorted({cubes[int(float(f) * last + 0.5)] for f in fractions}))  # half rounds up (Python's round() would go to even)


def transforms_from_result(
    result: AutoLandmarkResult, params: AutoLandmarkParams, *, use_similarity: bool
) -> dict[float, np.ndarray]:
    """The 2x3 correction of every wavelength in `params.all_wavelengths_nm`, from one cube's tracked landmarks: the very call
    `ChromaticModule.refit` makes, so this is the correction a Run on that cube would install."""
    landmarks_by_wavelength = {
        float(wavelength): {k + 1: (float(x), float(y)) for k, (x, y) in enumerate(result.positions_px[index])}
        for index, wavelength in enumerate(result.wavelengths_nm)
    }
    fitted = fit_wavelength_transforms(
        landmarks_by_wavelength,
        [float(w) for w in params.sample_wavelengths_nm],
        list(range(1, result.kept_count + 1)),
        float(params.reference_wavelength_nm),
        [float(w) for w in params.all_wavelengths_nm],
        use_similarity=use_similarity,
    )
    return {wavelength: np.asarray(matrix, dtype=np.float64) for wavelength, (matrix, _rmse, _count) in fitted.items()}


def _grid_points(image_shape: tuple[int, int]) -> np.ndarray:
    height, width = image_shape
    xs = np.linspace(0.0, max(width - 1, 1), _GRID_X)
    ys = np.linspace(0.0, max(height - 1, 1), _GRID_Y)
    return np.array([(x, y) for y in ys for x in xs], dtype=np.float64)


def _apply(matrix: np.ndarray, points: np.ndarray) -> np.ndarray:
    return points @ matrix[:2, :2].T + matrix[:2, 2]


def compare_transforms(
    baseline: dict[float, np.ndarray],
    other: dict[float, np.ndarray],
    image_shape: tuple[int, int],
    reference_wavelength_nm: float,
) -> tuple[float, float, float]:
    """(rms px, worst-point px, wavelength of the worst point) of the distance between where `other` and `baseline` send a grid of points
    over the whole image, over every wavelength both have, the reference wavelength left out (the identity in both)."""
    points = _grid_points(image_shape)
    squared: list[np.ndarray] = []
    worst, worst_at = 0.0, float(reference_wavelength_nm)
    for wavelength in sorted(set(baseline) & set(other)):
        if abs(wavelength - reference_wavelength_nm) < 1e-6:
            continue
        distance = np.hypot(*(_apply(other[wavelength], points) - _apply(baseline[wavelength], points)).T)
        squared.append(distance**2)
        if float(distance.max()) > worst:
            worst, worst_at = float(distance.max()), wavelength
    if not squared:
        return 0.0, 0.0, float(reference_wavelength_nm)
    return float(np.sqrt(np.mean(np.concatenate(squared)))), worst, worst_at


def correction_extent_px(transforms: dict[float, np.ndarray], image_shape: tuple[int, int]) -> float:
    """The largest distance (px) the correction moves any grid point of the image, over every wavelength."""
    points = _grid_points(image_shape)
    moved = [float(np.hypot(*(_apply(matrix, points) - points).T).max()) for matrix in transforms.values()]
    return max(moved, default=0.0)


def run_stability_check(
    params: AutoLandmarkParams,
    baseline_cube: int,
    baseline_result: AutoLandmarkResult,
    cubes: Sequence[int],
    load_image: Callable[[int, float], np.ndarray],
    *,
    spectral_cubes: Sequence[int] | None = None,
    use_similarity: bool = True,
    progress: ProgressCallback | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> StabilityResult:
    """Run the landmark fit on each of `cubes` and compare each with the reference cube's.

    `baseline_result` is the landmark fit of `baseline_cube` that Run has just made (same `params`): it is the baseline and is **not** repeated.
    `params` is the one Run used (its reference wavelength, wavelengths and landmark settings, the same for every cube); `load_image(cube,
    wavelength_nm)` returns a processed-space plane. `cubes` may contain the baseline cube (it is skipped). `spectral_cubes` (default `cubes`
    plus the baseline) only gives the "position in the run" of each row. Raises `Cancelled` when `cancelled()` turns true. A cube that cannot
    be measured does not stop the check: its row carries the reason. Progress runs 0..1 over `cubes` (the caller scales it)."""
    probes = [int(c) for c in sorted(set(cubes)) if int(c) != int(baseline_cube)]
    position = sorted({int(c) for c in (spectral_cubes if spectral_cubes is not None else cubes)} | set(probes) | {int(baseline_cube)})
    last = max(len(position) - 1, 1)
    started = time.perf_counter()

    image_shape = baseline_result.image_shape
    baseline_transforms = transforms_from_result(baseline_result, params, use_similarity=use_similarity)
    rows: list[CubeStability] = [
        CubeStability(
            int(baseline_cube), position.index(int(baseline_cube)) / last, True,
            kept_count=baseline_result.kept_count, fit_error_px=baseline_result.loo_mean_px,
        )
    ]
    for number, cube in enumerate(probes):
        if cancelled is not None and cancelled():
            raise Cancelled()
        run_fraction = position.index(cube) / last

        def cube_progress(fraction: float, message: str, number: int = number, cube: int = cube) -> None:
            if progress is not None:
                progress((number + fraction) / len(probes), f"Stability, cube {cube} ({number + 1}/{len(probes)}): {message}")

        cube_started = time.perf_counter()
        try:
            result = detect_and_track(
                params, lambda wavelength, cube=cube: load_image(cube, wavelength), progress=cube_progress, cancelled=cancelled
            )
            transforms = transforms_from_result(result, params, use_similarity=use_similarity)
        except (AutoLandmarkError, KeyError) as exc:
            # KeyError: the cube has no image at one of the wavelengths (an acquisition stopped mid-cube). Before 2026-12-16 it escaped
            # and threw away the whole Run, the reference cube's correction included (`docs/corrections_tab_audit_2026-12-16.md` B2).
            error = str(exc) if isinstance(exc, AutoLandmarkError) else "the cube lacks an image at one of the wavelengths (incomplete cube?)"
            rows.append(CubeStability(cube, run_fraction, False, error=error))
            log_event(logger, "chromatic.stability_cube", logging.INFO, cube=cube, error=error)
            continue
        rms, worst, worst_at = compare_transforms(baseline_transforms, transforms, image_shape, params.reference_wavelength_nm)
        rows.append(
            CubeStability(
                cube, run_fraction, False, kept_count=result.kept_count, fit_error_px=result.loo_mean_px,
                rms_px=rms, max_px=worst, worst_wavelength_nm=worst_at,
            )
        )
        log_event(
            logger, "chromatic.stability_cube", logging.DEBUG, cube=cube, rms_px=round(rms, 3), max_px=round(worst, 3),
            run_ms=round((time.perf_counter() - cube_started) * 1000),
        )

    correction = correction_extent_px(baseline_transforms, image_shape)
    outcome = StabilityResult(
        baseline_cube=int(baseline_cube),
        reference_wavelength_nm=float(params.reference_wavelength_nm),
        rows=tuple(sorted(rows, key=lambda row: row.cube_index)),
        correction_px=correction,
        image_shape=image_shape,
    )
    worst_row = outcome.worst
    log_event(
        logger, "chromatic.stability_done", logging.INFO, cubes=len(probes) + 1, stable=outcome.stable,
        worst_cube=None if worst_row is None else worst_row.cube_index,
        worst_px=None if worst_row is None else round(worst_row.max_px, 3), correction_px=round(correction, 2),
        total_ms=round((time.perf_counter() - started) * 1000),
    )
    return outcome
