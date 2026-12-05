"""The cube / wavelength range (2026-12-04, maintainer request): what "from - to" means. Pure, no Qt.

A range is ``(low, high)`` **in the dataset's own values** (cube numbers; wavelengths in nm), both included, or ``None`` = everything. It
lives in `SelectionModule`, limits the two sliders and Play, and the export and the scan (cubes only) can each be told to follow it. It
is not saved and it never changes a stored number: a scan that follows it only computes fewer cubes.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

Bounds = tuple[float, float]


def ordered_bounds(bounds: Bounds | None) -> Bounds | None:
    if bounds is None:
        return None
    low, high = bounds
    return (low, high) if low <= high else (high, low)


def in_bounds(value: float, bounds: Bounds | None) -> bool:
    return bounds is None or bounds[0] <= value <= bounds[1]


def index_limits(values: Sequence[float], bounds: Bounds | None) -> tuple[int, int] | None:
    """``(first, last)`` index of the ascending `values` that lie inside `bounds`; ``None`` = no limit (no bounds, every value inside, or
    none inside: a range that misses this cube's wavelengths must not leave the slider empty)."""
    if bounds is None:
        return None
    inside = [i for i, value in enumerate(values) if in_bounds(value, bounds)]
    if not inside or len(inside) == len(values):
        return None
    return inside[0], inside[-1]


def export_axes(
    cubes: Sequence[int],
    wavelengths: Sequence[float],
    cube_bounds: Bounds | None,
    wavelength_bounds: Bounds | None,
    always: Iterable[float] = (),
    skip_cubes: Iterable[int] = (),
    skip_wavelengths: Iterable[float] = (),
) -> tuple[list[int], list[float]]:
    """The cubes and wavelengths an export of a part writes. `always`: wavelengths kept whatever the range says (the dark frame: it is a
    measurement of the sensor, not a point of the spectrum). `skip_cubes` / `skip_wavelengths`: left out altogether (the ones marked
    Ignore, when the export skips them). Either list is empty when nothing is left of it."""
    keep = {float(w) for w in always}
    no_cubes = {int(c) for c in skip_cubes}
    no_wavelengths = {float(w) for w in skip_wavelengths}
    chosen_cubes = [int(c) for c in cubes if int(c) not in no_cubes and in_bounds(c, cube_bounds)]
    candidates = [float(w) for w in wavelengths if float(w) not in no_wavelengths]
    if not any(in_bounds(w, wavelength_bounds) for w in candidates):
        return chosen_cubes, []
    return chosen_cubes, [w for w in candidates if w in keep or in_bounds(w, wavelength_bounds)]
