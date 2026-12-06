"""What a position result says: the position of each cube, the events worth looking at, and the report of the numbers (2026-12-05). Pure (no Qt).

"How far apart" two positions are is the largest distance between where they send the four corners of the image, so a rotation counts for what it
does there. The position of a cube is the median over its measured wavelengths.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from ..image_tools.position import engine
from ..image_tools.position.rigid import rigid_matrix
from .check_report import CheckReport, Finding, ReportTable
from .position_store import FULL, PositionResult
from .step_diagnostics import INFO, OK, WARN

JITTER_LIMIT_PX = 0.1  # per experiment step: cube-to-cube position SD above this is flagged
DRIFT_LIMIT_PX = 0.2  # position above this (from the reference cube; over a step) is flagged
"""Jitter and drift limits, set 2026-12-06 from `docs/position_limits_sensitivity_2026-12-06.md` (bulk run, chromatic correction applied): a
0.2 px shift changes the peak position by ~18 pm, about 1/3-1/2 of its noise (35-57 pm); 0.1 px by ~8 pm. Good to a factor of about 1.5.
Without a chromatic correction the same run is ~6x more sensitive (0.1 px = 48 pm), so such recordings deserve a stricter eye."""
JUMP_PX = 0.2
"""A change between neighbouring cubes, or of one frame against its cube, larger than this is an event. The drift of the 2026-12-05 test run was
0.02 px per cube and its frames scattered by 0.013 px, so this is far above both; a reading of one run, not a measured threshold."""
BACK_WITHIN_CUBES = 5  # a displacement that returns within this many cubes is one event ("moved and came back")

JUMP, BACK, FRAME = "jump", "moved and came back", "single frame"


@dataclass(frozen=True)
class CubePosition:
    """The position of every cube of a result, ascending. NaN where no wavelength of a cube could be measured."""

    cubes: np.ndarray  # int
    shift_px: np.ndarray  # [cube, (x, y)] at the image centre
    angle_rad: np.ndarray
    flagged: np.ndarray  # bool: some frame of the cube carries a flag


@dataclass(frozen=True)
class PositionEvent:
    kind: str  # JUMP, BACK, FRAME or one of the engine's flags
    first_cube: int
    last_cube: int
    wavelength_nm: float | None  # the frame to show (the only one, or the first concerned)
    wavelengths: int  # how many wavelengths are concerned
    size_px: float  # NaN when it is not a distance
    text: str


def _corners(shape: tuple[int, int]) -> np.ndarray:
    h, w = shape
    return np.array([(0.0, 0.0), (w - 1.0, 0.0), (0.0, h - 1.0), (w - 1.0, h - 1.0)])


def apart_px(a: np.ndarray, b: np.ndarray, shape: tuple[int, int]) -> float:
    """The largest distance between where the 2x3 matrices ``a`` and ``b`` send the image's corners."""
    p = _corners(shape)
    return float(np.hypot(*((p @ a[:, :2].T + a[:, 2]) - (p @ b[:, :2].T + b[:, 2])).T).max())


def _matrix(shift: np.ndarray, angle: float, shape: tuple[int, int]) -> np.ndarray:
    return rigid_matrix((shift[0], shift[1]), angle, ((shape[1] - 1) / 2.0, (shape[0] - 1) / 2.0))


def cube_position(result: PositionResult) -> CubePosition:
    by_cube: dict[int, list[engine.FramePosition]] = {}
    for record in result.run.records:
        by_cube.setdefault(record.cube_index, []).append(record.position)
    cubes = np.array(sorted(by_cube), dtype=int)
    shift = np.full((cubes.size, 2), np.nan)
    angle = np.full(cubes.size, np.nan)
    for i, cube in enumerate(cubes):
        measured = [m for m in by_cube[cube] if m.measured]
        if measured:
            shift[i] = np.median([m.shift for m in measured], axis=0)
            angle[i] = float(np.median([m.angle_rad for m in measured]))
    return CubePosition(cubes, shift, angle, np.array([any(m.flags for m in by_cube[c]) for c in cubes], dtype=bool))


@dataclass(frozen=True)
class StepPosition:
    """How the image moved inside one experiment step, pixels, (x, y)."""

    label: str
    first_cube: int
    last_cube: int
    cubes: int  # how many of the step's cubes were measured
    jitter_px: tuple[float, float]  # SD of the cube-to-cube differences / sqrt(2): the shake, steady drift largely removed
    range_px: tuple[float, float]  # largest minus smallest position
    jitter_r_px: float = float("nan")  # the 2-D shake: sqrt(jitter x^2 + jitter y^2) (2026-12-06)
    range_r_px: float = float("nan")  # the largest distance between two positions of the step, in the plane (not "largest r minus smallest r":
    # an image moving around the reference can keep its distance r and still move far) (2026-12-06)


def largest_distance(points: np.ndarray) -> float:
    """The largest distance between two of ``points`` (n x 2). One row at a time: n x n numbers never exist at once (a long step holds
    thousands of cubes)."""
    points = np.asarray(points, dtype=float)
    if len(points) < 2:
        return 0.0
    return float(max(np.hypot(*(points[i + 1:] - points[i]).T).max() for i in range(len(points) - 1)))


def _cube_text(first: int, last: int) -> str:
    return f"cube {first}" if first == last else f"cubes {first}-{last}"


def find_events(result: PositionResult, series: CubePosition | None = None) -> list[PositionEvent]:
    """Jumps, displacements that come back, single frames out of line with their cube, and runs of flagged cubes, in cube order."""
    series = series or cube_position(result)
    shape = result.run.shape
    known = np.flatnonzero(np.isfinite(series.shift_px[:, 0]))
    matrices = {int(i): _matrix(series.shift_px[i], series.angle_rad[i], shape) for i in known}
    events: list[PositionEvent] = []
    k = 1
    while k < known.size:
        before, here = int(known[k - 1]), int(known[k])
        step = apart_px(matrices[before], matrices[here], shape)
        if step <= JUMP_PX:
            k += 1
            continue
        back = next((j for j in range(k + 1, min(k + 1 + BACK_WITHIN_CUBES, known.size))
                     if apart_px(matrices[before], matrices[int(known[j])], shape) <= JUMP_PX), None)
        if back is not None:
            away = [int(known[j]) for j in range(k, back)]
            size = max(apart_px(matrices[before], matrices[i], shape) for i in away)
            first, last = int(series.cubes[away[0]]), int(series.cubes[away[-1]])
            events.append(PositionEvent(BACK, first, last, None, 0, size, f"{_cube_text(first, last)}: moved by {size:.2f} px and came back"))
            k = back + 1
        else:
            cube = int(series.cubes[here])
            events.append(PositionEvent(JUMP, cube, cube, None, 0, step, f"cube {cube}: jumped by {step:.2f} px from cube {int(series.cubes[before])}"))
            k += 1
    index = {int(c): i for i, c in enumerate(series.cubes)}
    flagged: dict[str, dict[int, list[float]]] = {}
    for record in result.run.records:
        position, i = record.position, index[record.cube_index]
        for flag in position.flags:
            flagged.setdefault(flag, {}).setdefault(record.cube_index, []).append(record.wavelength_nm)
        if position.measured and i in matrices:
            off = apart_px(matrices[i], position.matrix, shape)
            if off > JUMP_PX:
                events.append(PositionEvent(FRAME, record.cube_index, record.cube_index, record.wavelength_nm, 1, off,
                                          f"cube {record.cube_index}, {record.wavelength_nm:g} nm: this frame is {off:.2f} px from the rest of its cube"))
    for flag, cubes in flagged.items():
        ordered = sorted(cubes)
        start = 0
        for end in range(1, len(ordered) + 1):
            if end < len(ordered) and index[ordered[end]] == index[ordered[end - 1]] + 1:
                continue
            run = ordered[start:end]
            start = end
            waves = sorted({w for c in run for w in cubes[c]})
            which = f"{waves[0]:g} nm" if len(waves) == 1 else f"{len(waves)} wavelengths"
            events.append(PositionEvent(flag, run[0], run[-1], waves[0], len(waves), float("nan"), f"{_cube_text(run[0], run[-1])}: {flag} ({which})"))
    return sorted(events, key=lambda e: (e.first_cube, e.kind, e.wavelength_nm or 0.0))


def largest_displacement(result: PositionResult, series: CubePosition) -> tuple[float, int | None]:
    """(the furthest any cube is from the reference, px; the first cube further than `DRIFT_LIMIT_PX`, or None)."""
    still = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
    furthest, first = 0.0, None
    for i in np.flatnonzero(np.isfinite(series.shift_px[:, 0])):
        distance = apart_px(still, _matrix(series.shift_px[i], series.angle_rad[i], result.run.shape), result.run.shape)
        furthest = max(furthest, distance)
        if first is None and distance > DRIFT_LIMIT_PX:
            first = int(series.cubes[i])
    return furthest, first


def step_position(series: CubePosition, steps: Sequence[tuple[str, Sequence[int]]]) -> tuple[StepPosition, ...]:
    """Jitter and range of every step with at least 3 measured cubes. ``steps``: ``(label, cubes wholly inside it)``."""
    index = {int(c): i for i, c in enumerate(series.cubes)}
    out = []
    for label, cubes in steps:
        measured = [int(c) for c in cubes if c in index and np.isfinite(series.shift_px[index[c], 0])]
        if len(measured) < 3:
            continue
        shift = np.array([series.shift_px[index[c]] for c in measured], dtype=float)
        jitter = np.diff(shift, axis=0).std(axis=0, ddof=1) / np.sqrt(2.0)
        span = np.ptp(shift, axis=0)
        out.append(StepPosition(
            label, min(measured), max(measured), len(measured), (float(jitter[0]), float(jitter[1])), (float(span[0]), float(span[1])),
            float(np.hypot(jitter[0], jitter[1])), largest_distance(shift),
        ))
    return tuple(out)


def _step_table(series: CubePosition, steps: Sequence[tuple[str, Sequence[int]]]) -> ReportTable | None:
    rows = []
    for step in step_position(series, steps):
        over = []
        if max(step.jitter_px) > JITTER_LIMIT_PX:
            over.append("jitter")
        if max(step.range_px) > DRIFT_LIMIT_PX:
            over.append("drift")
        rows.append((step.label, step.cubes, *step.jitter_px, step.jitter_r_px, *step.range_px, step.range_r_px, " and ".join(over) or "ok"))
    if not rows:
        return None
    columns = ("Step", "Cubes", "Jitter x (px)", "Jitter y (px)", "Jitter r (px)", "Range x (px)", "Range y (px)", "Range r (px)", "Over limit")
    return ReportTable("Position per experiment step", columns, tuple(rows))  # r: 2026-12-06; "Over limit" still judges x and y


def build_report(result: PositionResult, steps: Sequence[tuple[str, Sequence[int]]] = ()) -> CheckReport:
    """The findings in sentences, and the per-step numbers when there are steps. ``steps``: ``(label, cubes wholly inside it)``."""
    series = cube_position(result)
    events = find_events(result, series)
    furthest, first = largest_displacement(result, series)
    frames = len(result.run.records)
    wavelengths = sorted({r.wavelength_nm for r in result.run.records})
    what = "every wavelength" if result.depth == FULL else f"{wavelengths[0]:g} nm" if wavelengths else "no wavelength"
    findings: list[Finding] = []
    if first is None:
        findings.append(Finding("position", OK, "No drift over the limit", f"No cube is further than {furthest:.2f} px from cube "
                                f"{result.run.reference_cube} (limit {DRIFT_LIMIT_PX} px).", {"furthest_px": furthest}))
    else:
        findings.append(Finding("position", WARN, "The image has moved",
                                f"Up to {furthest:.2f} px from cube {result.run.reference_cube}; first over {DRIFT_LIMIT_PX} px in cube {first}.",
                                {"furthest_px": furthest, "first_cube": first}))
    for event in events:
        findings.append(Finding("position", WARN, event.kind.capitalize(), event.text,
                                {"first_cube": event.first_cube, "last_cube": event.last_cube, "size_px": event.size_px}))
    if not events:
        findings.append(Finding("position", OK, "No jumps and no disturbed frames", f"No change over {JUMP_PX} px between neighbouring cubes and no flagged frame.", {}))
    unmeasured = sum(not r.position.measured for r in result.run.records)
    if unmeasured:
        findings.append(Finding("position", INFO, "Frames not measured", f"{unmeasured} of {frames} frames.", {"frames": unmeasured}))
    subtitle = (f"{'Full' if result.depth == FULL else 'Quick'} check: {frames} frames ({what}) against cube {result.run.reference_cube}, "
                f"{len(result.run.tiles)} patches. Measured {result.created_at_utc.replace('T', ' ')[:16]} UTC.")
    if first is None and not events:
        summary = f"Position check: nothing over the limits ({what}); at most {furthest:.2f} px from cube {result.run.reference_cube}."
    else:
        count = f", {len(events)} event{'s' if len(events) != 1 else ''}" if events else ""
        summary = f"Position check ({what}): up to {furthest:.2f} px from cube {result.run.reference_cube}{count}. See the position window."
    return CheckReport("Position check", subtitle, tuple(findings), _step_table(series, steps), summary)
