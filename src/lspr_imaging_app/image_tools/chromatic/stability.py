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
- **Two diagnostics next to it (2026-12-22)**, to tell a real change of the optics from a weak measurement:
  - *Inside the landmarks*: the same worst point, but only over the area both cubes' landmarks cover (the overlap of the two convex
    hulls at the reference wavelength). Outside that area each fit extrapolates, so a large whole-image number with a small inside number
    points at too few or bunched landmarks, not at drift. The difference of two 2x3 corrections is itself affine, so its length is largest
    at a corner of the (convex) area: the worst point inside is exact from the area's corners, no grid needed.
  - *Cubes against each other*: every measured cube (the reference included) is compared with every other one; each cube's median
    worst point to the others says which cube is the odd one. If it is the reference cube, every row of the table inherits its error.
  Neither changes the verdict (`stable` still reads the whole-image worst point) nor the correction.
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
    "OddOneOut",
    "PROBE_FRACTIONS",
    "STABLE_MAX_PX",
    "StabilityResult",
    "compare_transforms",
    "convex_hull",
    "correction_extent_px",
    "intersect_convex",
    "landmark_area",
    "polygon_area",
    "probe_cubes",
    "run_stability_check",
    "transforms_from_result",
    "worst_inside_px",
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
    inside_max_px: float = float("nan")
    """Worst point over the area both this cube's and the reference cube's landmarks cover (px); NaN for the reference row and when the two
    areas do not overlap."""
    area_fraction: float = 0.0
    """That shared area as a fraction of the image (the reference row: its own landmark area)."""
    error: str = ""
    """Why this cube could not be measured (empty = measured). Shown, never hidden: a cube whose landmarks cannot be followed is itself a finding."""


@dataclass(frozen=True)
class OddOneOut:
    """The measured cube most unlike the others, when at least three cubes were measured."""

    cube_index: int
    median_px: float
    """Its median worst-point difference to the other cubes (px)."""
    rest_max_px: float
    """The largest worst-point difference among the *other* cubes (px): small = they agree with each other and only this one stands out."""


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
    pairs: tuple[tuple[int, int, float], ...] = ()
    """(cube a, cube b, worst point px) for every two measured cubes, the reference cube included, a < b."""

    def peer_median_px(self, cube: int) -> float | None:
        """Median worst-point difference of `cube` to every other measured cube; None when it was compared with none."""
        values = [px for a, b, px in self.pairs if cube in (a, b)]
        return float(np.median(values)) if values else None

    def odd_one_out(self) -> OddOneOut | None:
        """The cube with the largest median difference to the others; None below three measured cubes (with two, neither is "odd")."""
        cubes = sorted({c for a, b, _ in self.pairs for c in (a, b)})
        if len(cubes) < 3:
            return None
        medians = {cube: self.peer_median_px(cube) for cube in cubes}
        odd = max(cubes, key=lambda cube: (medians[cube], -cube))  # a tie goes to the lower cube number, so the result is reproducible
        rest = [px for a, b, px in self.pairs if odd not in (a, b)]
        return OddOneOut(odd, float(medians[odd]), max(rest, default=0.0))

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


def convex_hull(points: np.ndarray) -> np.ndarray:
    """Corners of the convex hull of (x, y) points, counter-clockwise (y up), no repeated corner (Andrew's monotone chain). Fewer than
    three distinct points, or all on one line, give fewer than three corners: no area."""
    unique = sorted({(float(x), float(y)) for x, y in np.asarray(points, dtype=np.float64).reshape(-1, 2)})
    if len(unique) < 3:
        return np.asarray(unique, dtype=np.float64).reshape(-1, 2)

    def cross(o, a, b) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in unique:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(unique):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return np.asarray(lower[:-1] + upper[:-1], dtype=np.float64).reshape(-1, 2)


def intersect_convex(subject: np.ndarray, clip: np.ndarray) -> np.ndarray:
    """The overlap of two convex polygons (both counter-clockwise, as `convex_hull` gives them), as its corners (Sutherland-Hodgman)."""
    output = [tuple(p) for p in np.asarray(subject, dtype=np.float64)]
    clip = np.asarray(clip, dtype=np.float64)
    if len(output) < 3 or len(clip) < 3:
        return np.zeros((0, 2))
    for i in range(len(clip)):
        a, b = clip[i], clip[(i + 1) % len(clip)]

        def side(p, a=a, b=b) -> float:  # > 0: left of a->b, i.e. inside a counter-clockwise polygon
            return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])

        points, output = output, []
        for j in range(len(points)):
            current, previous = points[j], points[j - 1]
            s_current, s_previous = side(current), side(previous)
            if s_current >= 0:
                if s_previous < 0:
                    t = s_previous / (s_previous - s_current)
                    output.append((previous[0] + t * (current[0] - previous[0]), previous[1] + t * (current[1] - previous[1])))
                output.append(current)
            elif s_previous >= 0:
                t = s_previous / (s_previous - s_current)
                output.append((previous[0] + t * (current[0] - previous[0]), previous[1] + t * (current[1] - previous[1])))
        if len(output) < 3:
            return np.zeros((0, 2))
    return np.asarray(output, dtype=np.float64)


def polygon_area(polygon: np.ndarray) -> float:
    """Area (px²) of a polygon given by its corners in order (shoelace formula); 0 below three corners."""
    polygon = np.asarray(polygon, dtype=np.float64)
    if len(polygon) < 3:
        return 0.0
    x, y = polygon[:, 0], polygon[:, 1]
    return float(abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2.0)


def landmark_area(result: AutoLandmarkResult) -> np.ndarray:
    """The convex hull of a cube's kept landmarks at the reference wavelength (processed-image px): the area its fit interpolates in."""
    wavelengths = np.asarray(result.wavelengths_nm, dtype=np.float64)
    if wavelengths.size == 0 or result.kept_count == 0:
        return np.zeros((0, 2))
    index = int(np.argmin(np.abs(wavelengths - float(result.reference_wavelength_nm))))
    return convex_hull(result.positions_px[index])


def worst_inside_px(
    baseline: dict[float, np.ndarray], other: dict[float, np.ndarray], polygon: np.ndarray, reference_wavelength_nm: float
) -> float:
    """Worst-point distance between the two corrections over a convex area, every wavelength both have but the reference one; NaN when the
    area has fewer than three corners. Exact from the corners: the difference of two affine maps is affine, its length convex, so the
    largest value over a convex polygon is at one of its corners."""
    polygon = np.asarray(polygon, dtype=np.float64)
    if len(polygon) < 3:
        return float("nan")
    worst = 0.0
    for wavelength in sorted(set(baseline) & set(other)):
        if abs(wavelength - reference_wavelength_nm) < 1e-6:
            continue
        distance = np.hypot(*(_apply(other[wavelength], polygon) - _apply(baseline[wavelength], polygon)).T)
        worst = max(worst, float(distance.max()))
    return worst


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
    image_px = float(max(image_shape[0], 1) * max(image_shape[1], 1))
    baseline_transforms = transforms_from_result(baseline_result, params, use_similarity=use_similarity)
    baseline_area = landmark_area(baseline_result)
    measured: dict[int, dict[float, np.ndarray]] = {int(baseline_cube): baseline_transforms}  # for the cube-against-cube comparison
    rows: list[CubeStability] = [
        CubeStability(
            int(baseline_cube), position.index(int(baseline_cube)) / last, True,
            kept_count=baseline_result.kept_count, fit_error_px=baseline_result.loo_mean_px,
            area_fraction=polygon_area(baseline_area) / image_px,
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
        shared = intersect_convex(landmark_area(result), baseline_area)
        inside = worst_inside_px(baseline_transforms, transforms, shared, params.reference_wavelength_nm)
        measured[cube] = transforms
        rows.append(
            CubeStability(
                cube, run_fraction, False, kept_count=result.kept_count, fit_error_px=result.loo_mean_px,
                rms_px=rms, max_px=worst, worst_wavelength_nm=worst_at,
                inside_max_px=inside, area_fraction=polygon_area(shared) / image_px,
            )
        )
        log_event(
            logger, "chromatic.stability_cube", logging.DEBUG, cube=cube, rms_px=round(rms, 3), max_px=round(worst, 3),
            inside_max_px=None if np.isnan(inside) else round(inside, 3), run_ms=round((time.perf_counter() - cube_started) * 1000),
        )

    cubes_measured = sorted(measured)
    pairs = tuple(
        (a, b, compare_transforms(measured[a], measured[b], image_shape, params.reference_wavelength_nm)[1])
        for i, a in enumerate(cubes_measured)
        for b in cubes_measured[i + 1:]
    )
    correction = correction_extent_px(baseline_transforms, image_shape)
    outcome = StabilityResult(
        baseline_cube=int(baseline_cube),
        reference_wavelength_nm=float(params.reference_wavelength_nm),
        rows=tuple(sorted(rows, key=lambda row: row.cube_index)),
        correction_px=correction,
        image_shape=image_shape,
        pairs=pairs,
    )
    worst_row = outcome.worst
    odd = outcome.odd_one_out()
    log_event(
        logger, "chromatic.stability_done", logging.INFO, cubes=len(probes) + 1, stable=outcome.stable,
        worst_cube=None if worst_row is None else worst_row.cube_index,
        worst_px=None if worst_row is None else round(worst_row.max_px, 3), correction_px=round(correction, 2),
        odd_cube=None if odd is None else odd.cube_index, odd_median_px=None if odd is None else round(odd.median_px, 3),
        total_ms=round((time.perf_counter() - started) * 1000),
    )
    return outcome
