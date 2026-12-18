"""Continuous colour schemes (colour maps), as a few colour stops each. Pure: standard library only, a leaf module.

One home for the stops, so the Signal map (`analysis/signal_map.py`, which shows a subset) and the group colouring
(`roi/group_coloring.py`, a gradient over groups) draw the same scheme the same way. Moved here from `signal_map.py`
on 2026-12-18; that module's keys and colours did not change.

The stops are coarse samples of the published maps (matplotlib's viridis / cividis / magma / inferno / plasma,
Google's turbo, ColorBrewer's RdBu / PuOr), linearly interpolated in RGB between them: close enough for showing a
value or telling groups apart, never used to compute anything.
"""

from __future__ import annotations

import colorsys
from dataclasses import dataclass

Rgb = tuple[int, int, int]


@dataclass(frozen=True)
class Scheme:
    key: str
    label: str
    diverging: bool
    stops: tuple[tuple[float, Rgb], ...]


def _rainbow_stops(count: int = 13) -> tuple[tuple[float, Rgb], ...]:
    """Red -> orange -> yellow -> green -> cyan -> blue -> violet: the hue circle from 0 to 0.8 (stopping before
    it comes back to red, so the two ends differ), slightly darkened so yellow and cyan stay visible on white."""
    stops = []
    for i in range(count):
        t = i / (count - 1)
        r, g, b = colorsys.hls_to_rgb(0.8 * t, 0.48, 0.9)
        stops.append((t, (round(r * 255), round(g * 255), round(b * 255))))
    return tuple(stops)


SCHEMES: tuple[Scheme, ...] = (
    Scheme("rdbu", "Blue – white – red", True, (
        (0.0, (33, 102, 172)), (0.25, (103, 169, 207)), (0.5, (247, 247, 247)), (0.75, (239, 138, 98)), (1.0, (178, 24, 43)),
    )),
    Scheme("puor", "Purple – white – orange", True, (
        (0.0, (84, 39, 136)), (0.25, (153, 142, 195)), (0.5, (247, 247, 247)), (0.75, (241, 163, 64)), (1.0, (179, 88, 6)),
    )),
    Scheme("viridis", "Viridis", False, (
        (0.0, (68, 1, 84)), (0.25, (59, 82, 139)), (0.5, (33, 144, 141)), (0.75, (93, 200, 99)), (1.0, (253, 231, 37)),
    )),
    Scheme("cividis", "Cividis", False, (
        (0.0, (0, 34, 78)), (0.25, (64, 77, 107)), (0.5, (124, 123, 120)), (0.75, (188, 175, 111)), (1.0, (254, 232, 56)),
    )),
    Scheme("magma", "Magma", False, (
        (0.0, (0, 0, 4)), (0.25, (81, 18, 124)), (0.5, (183, 55, 121)), (0.75, (252, 137, 97)), (1.0, (252, 253, 191)),
    )),
    Scheme("inferno", "Inferno", False, (
        (0.0, (0, 0, 4)), (0.25, (87, 16, 110)), (0.5, (188, 55, 84)), (0.75, (249, 142, 9)), (1.0, (252, 255, 164)),
    )),
    Scheme("plasma", "Plasma", False, (
        (0.0, (13, 8, 135)), (0.25, (126, 3, 168)), (0.5, (204, 71, 120)), (0.75, (248, 149, 64)), (1.0, (240, 249, 33)),
    )),
    Scheme("turbo", "Turbo", False, (
        (0.0, (48, 18, 59)), (0.1, (68, 73, 180)), (0.2, (70, 123, 240)), (0.3, (51, 168, 250)), (0.4, (24, 212, 204)),
        (0.5, (52, 241, 148)), (0.6, (125, 253, 82)), (0.7, (196, 240, 52)), (0.8, (246, 193, 56)), (0.9, (246, 114, 26)),
        (1.0, (122, 4, 3)),
    )),
    Scheme("rainbow", "Rainbow", False, _rainbow_stops()),
)


def scheme(key: str, default: str) -> Scheme:
    """The scheme named ``key``; the one named ``default`` for an unknown key (a remembered key from a later version)."""
    return next((s for s in SCHEMES if s.key == key), next(s for s in SCHEMES if s.key == default))


def sample(stops: tuple[tuple[float, Rgb], ...], t: float) -> Rgb:
    """The colour at ``t`` (0 = first stop .. 1 = last, clipped), linearly between the two stops around it."""
    t = min(1.0, max(0.0, float(t)))
    for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
        if t <= p1:
            f = 0.0 if p1 == p0 else (t - p0) / (p1 - p0)
            return tuple(round(a + (b - a) * f) for a, b in zip(c0, c1))  # type: ignore[return-value]
    return stops[-1][1]
