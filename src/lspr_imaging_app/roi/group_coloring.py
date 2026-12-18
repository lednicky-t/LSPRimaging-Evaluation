"""Colouring many groups at once (the ROI / Groups table's "Color groups…" window, 2026-12-18). Pure: no Qt.

Two ways, chosen in the window:

* **Palette**: every group a different colour from a named palette (`palette.PALETTES`), extended past its end so it
  never runs out (`palette.palette_colors`); the members get shades of their group's colour, as when a group is made.
* **Gradient**: the groups take colours along a continuous colour scheme (`colour_schemes.py`), in the order they lie
  on the image (left to right, top to bottom) or in table order, so a sample that changes along x reads as a colour
  gradient; the members take their group's colour unchanged (shades would clash with the neighbouring groups' colours).

Options: which way runs first (``order`` / ``reverse``), whether the gradient is stepped evenly or by the groups'
distances on the image (``spacing``), which part of the scheme is used (``start`` / ``end``) and how many times it is
run through (``repeats``: neighbouring groups differ more). ``include_references`` is remembered here but is a display
switch (`roi/color_rule.py`): off (default), a group's reference ROIs show the Reference colour. Only display colours change: they are stored per group and
per ROI as before.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass

from ..colour_schemes import SCHEMES, sample
from .palette import PALETTES, palette_colors

MODE_PALETTE = "palette"
MODE_GRADIENT = "gradient"
ORDER_TABLE = "table"  # the groups' order in the table
ORDER_X = "x"  # left to right on the image (by the mean centre of each group's ROIs)
ORDER_Y = "y"  # top to bottom
SPACING_EVEN = "even"  # equal colour steps between neighbours
SPACING_POSITION = "position"  # colour steps in proportion to the distances between the groups on the image
MEMBERS_SHADES = "shades"  # members: lighter / darker shades of the group's colour
MEMBERS_SAME = "same"  # members: the group's colour itself

GRADIENT_KEYS: tuple[str, ...] = ("turbo", "rainbow", "viridis", "plasma", "magma", "inferno", "cividis")
"""The schemes offered for a gradient: the sequential ones (a diverging scheme's white middle would hide groups)."""
PALETTE_KEYS: tuple[str, ...] = tuple(key for key, _label, _colors in PALETTES)
MAX_REPEATS = 10


@dataclass(frozen=True)
class GroupColoring:
    mode: str = MODE_PALETTE
    palette: str = "default"
    gradient: str = "turbo"
    order: str = ORDER_X
    reverse: bool = False
    spacing: str = SPACING_EVEN
    start: float = 0.0  # the part of the scheme used: 0 = its first colour .. 1 = its last
    end: float = 1.0
    repeats: int = 1
    members: str = MEMBERS_SHADES
    include_references: bool = False  # off: a group's reference ROIs show the Reference colour (`RoiDisplayStyle.references_take_group_color`)

    def to_payload(self) -> dict:
        return asdict(self)

    @classmethod
    def from_payload(cls, payload: object) -> GroupColoring:
        """Options remembered in the UI state; anything missing or not understood takes its default."""
        if not isinstance(payload, Mapping):
            return cls()
        default = cls()

        def pick(name: str, allowed: Sequence[str]) -> str:
            value = payload.get(name)
            return value if isinstance(value, str) and value in allowed else getattr(default, name)

        def fraction(name: str) -> float:
            value = payload.get(name)
            ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
            return min(1.0, max(0.0, float(value))) if ok else getattr(default, name)

        repeats = payload.get("repeats")
        return cls(
            mode=pick("mode", (MODE_PALETTE, MODE_GRADIENT)),
            palette=pick("palette", PALETTE_KEYS),
            gradient=pick("gradient", GRADIENT_KEYS),
            order=pick("order", (ORDER_TABLE, ORDER_X, ORDER_Y)),
            reverse=payload.get("reverse") is True,
            spacing=pick("spacing", (SPACING_EVEN, SPACING_POSITION)),
            start=fraction("start"),
            end=fraction("end"),
            repeats=min(MAX_REPEATS, max(1, repeats)) if isinstance(repeats, int) and not isinstance(repeats, bool) else 1,
            members=pick("members", (MEMBERS_SHADES, MEMBERS_SAME)),
            include_references=payload.get("include_references") is True,
        )


def default_members(mode: str) -> str:
    """What the members get unless chosen otherwise: shades with a palette, the group's own colour with a gradient."""
    return MEMBERS_SAME if mode == MODE_GRADIENT else MEMBERS_SHADES


def visiting_order(positions: Sequence[tuple[float, float] | None], order: str, reverse: bool) -> list[int]:
    """The indices of the groups in the order colours are handed out. A group with no position (no ROIs on the cube
    shown) goes last, keeping table order among such groups; ``reverse`` turns the whole order round."""
    indices = list(range(len(positions)))
    if order in (ORDER_X, ORDER_Y):
        axis = 0 if order == ORDER_X else 1
        indices.sort(key=lambda i: (positions[i] is None, positions[i][axis] if positions[i] is not None else 0.0, i))
    return indices[::-1] if reverse else indices


def _fractions(positions: Sequence[tuple[float, float] | None], visit: list[int], options: GroupColoring) -> list[float]:
    """0 .. 1 for each group in visiting order, before ``repeats`` and the range are applied."""
    n = len(visit)
    if n == 1:
        return [0.0]
    even = [rank / (n - 1) for rank in range(n)]
    if options.spacing != SPACING_POSITION or options.order == ORDER_TABLE or any(positions[i] is None for i in visit):
        return even
    axis = 0 if options.order == ORDER_X else 1
    coordinates = [positions[i][axis] for i in visit]  # type: ignore[index]
    span = abs(coordinates[-1] - coordinates[0])
    if span <= 0.0:
        return even
    return [abs(c - coordinates[0]) / span for c in coordinates]


def _repeated(fraction: float, repeats: int) -> float:
    """``fraction`` run through the scheme ``repeats`` times: each pass ends on the scheme's last colour and the next
    starts again from its first."""
    if repeats <= 1 or fraction <= 0.0:
        return fraction
    t = fraction * repeats
    return t - math.ceil(t) + 1.0


def group_colors(positions: Sequence[tuple[float, float] | None], options: GroupColoring) -> list[str]:
    """One ``#rrggbb`` per group, in the order ``positions`` are given (table order). ``positions[i]`` is the mean
    centre of group i's ROIs (pixels, y down), or ``None``."""
    n = len(positions)
    if n == 0:
        return []
    visit = visiting_order(positions, options.order, options.reverse)
    out = [""] * n
    if options.mode == MODE_GRADIENT:
        stops = next(s for s in SCHEMES if s.key == options.gradient).stops
        for index, fraction in zip(visit, _fractions(positions, visit, options)):
            t = options.start + (options.end - options.start) * _repeated(fraction, options.repeats)
            out[index] = "#{:02x}{:02x}{:02x}".format(*sample(stops, t))
        return out
    base = next(colors for key, _label, colors in PALETTES if key == options.palette)
    for index, color in zip(visit, palette_colors(base, n)):
        out[index] = color
    return out
