"""Group colours and the per-ROI tints derived from them. Pure: no Qt.

A group has one **base colour**. Each ROI that joins the group is given a
**tint** of it, so the members are told apart while still reading as one
group. The tint is picked once, when the ROI joins, and stored on the ROI
(`AreaRoi.sample_color_hex`); it does not change when other ROIs come or go.

`tint_color(base, 0)` is the base colour itself, so the first member matches
the group's swatch. The next tints are the same hue at other lightness
levels, each chosen as far as possible from the ones already given out, so
ROIs numbered next to each other contrast strongly (seven are easy to tell
apart). Past seven the hue is nudged for each further round, so a large group
(a whole array) keeps getting new colours instead of repeating.
"""

from __future__ import annotations

import colorsys
import re
from collections.abc import Iterable

HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")

GROUP_BASE_COLORS: tuple[str, ...] = (
    # the first ten are matplotlib "tab10": the same qualitative palette the stable app uses
    # for group colours (gui/roi_color_palettes.py), chosen for being easy to
    # tell apart from each other.
    "#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
    "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf",
    # 11-20 (2026-10-13): further hues picked to stay apart from the ten above, so up to 20 groups differ.
    "#00897b", "#c2185b", "#fbc02d", "#303f9f", "#7cb342",
    "#f4511e", "#5e35b1", "#455a64", "#ff8a80", "#80cbc4",
)

PALETTES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("default", "Default (20 colours)", GROUP_BASE_COLORS),
    # Okabe & Ito (2008), "Color Universal Design": told apart with the common colour-vision deficiencies (black left out: ROIs are drawn on a dark image).
    ("okabe_ito", "Okabe–Ito (colour-blind safe, 7)", ("#e69f00", "#56b4e9", "#009e73", "#f0e442", "#0072b2", "#d55e00", "#cc79a7")),
    # Paul Tol's "bright" scheme (also colour-blind safe), its grey left out.
    ("tol_bright", "Tol bright (colour-blind safe, 6)", ("#4477aa", "#ee6677", "#228833", "#ccbb44", "#66ccee", "#aa3377")),
    # matplotlib "tab20": the ten tab10 hues, each followed by a lighter partner.
    ("tab20", "Paired light / dark (20)", (
        "#1f77b4", "#aec7e8", "#ff7f0e", "#ffbb78", "#2ca02c", "#98df8a", "#d62728", "#ff9896", "#9467bd", "#c5b0d5",
        "#8c564b", "#c49c94", "#e377c2", "#f7b6d2", "#7f7f7f", "#c7c7c7", "#bcbd22", "#dbdb8d", "#17becf", "#9edae5",
    )),
)
"""The named palettes the group colouring offers (key, label, colours). Each is extended past its own length by
`palette_colors`, so none runs out."""

DEFAULT_ROI_COLOR_HEX = "#f59e0b"
"""What a ROI with no stored colour (not in a group, none set by hand) is
shown in. The same amber the Image panel draws sample circles in."""

_LEVELS = (0.25, 0.35, 0.45, 0.55, 0.65, 0.75, 0.85)
"""The lightness levels of one round of tints. Even spacing keeps every tint
of a round distinguishable; the ends stay clear of near-black and near-white."""
_HUE_STEP_PER_ROUND = 0.06
_GREY_LEVEL_STEP_PER_ROUND = 0.02
_GRADIENT_LIGHT_END = 0.85  # the last member of a group whose base is dark
_GRADIENT_DARK_END = 0.22  # ... and of a group whose base is light
_MAX_TINT_SEARCH = 2000


def normalize_hex(color: str) -> str:
    """`"#1F77B4"` -> `"#1f77b4"`. Raises `ValueError` if not `#rrggbb`."""
    if not isinstance(color, str) or not HEX_COLOR.match(color):
        raise ValueError(f"not a #rrggbb colour: {color!r}")
    return color.lower()


def next_group_color(existing_base_colors: Iterable[str]) -> str:
    """The first base colour no group uses yet; once all twenty are used, a further colour as different as possible
    from every colour in use (`next_distinct_color`), so groups past twenty do not repeat. (Until 2026-12-18 it
    cycled by the number of *distinct* colours, which stays at twenty, so every group past the twentieth was blue.)"""
    used = {color.lower() for color in existing_base_colors}
    for color in GROUP_BASE_COLORS:
        if color not in used:
            return color
    return next_distinct_color(used)


def _tint_levels(base_lightness: float) -> list[float]:
    """The six lightness levels a round uses besides the base colour itself,
    in the order they are handed out: the level the base already sits at is
    skipped, and each next one is the level farthest from all those already
    taken (ties go to the lighter), so early tints contrast most."""
    occupied = min(_LEVELS, key=lambda level: (abs(level - base_lightness), -level))
    remaining = [level for level in _LEVELS if level != occupied]
    taken = [base_lightness]
    order: list[float] = []
    while remaining:
        best = max(remaining, key=lambda level: (min(abs(level - t) for t in taken), level))
        order.append(best)
        taken.append(best)
        remaining.remove(best)
    return order


def tint_color(base_hex: str, index: int) -> str:
    """Tint number ``index`` (0, 1, 2, ...) of ``base_hex``, as ``#rrggbb``.
    Index 0 is the base colour itself."""
    base = normalize_hex(base_hex)
    if index <= 0:
        return base
    red, green, blue = (int(base[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    hue, lightness, saturation = colorsys.rgb_to_hls(red, green, blue)
    round_number, position = divmod(index, len(_LEVELS))
    if position == 0:
        level = lightness  # the base's own lightness again, with the hue moved on
    else:
        level = _tint_levels(lightness)[position - 1]
    hue = (hue + round_number * _HUE_STEP_PER_ROUND) % 1.0
    if saturation < 0.05:
        # A grey has no hue to move, so later rounds would repeat the first round exactly: shift the lightness.
        level = min(0.95, max(0.05, level + _GREY_LEVEL_STEP_PER_ROUND * round_number))
    r, g, b = colorsys.hls_to_rgb(hue, level, saturation)
    return "#{:02x}{:02x}{:02x}".format(round(r * 255), round(g * 255), round(b * 255))


def gradient_tints(base_hex: str, count: int) -> list[str]:
    """``count`` colours running smoothly from ``base_hex`` (the first) to a lighter shade of it (the last), or
    to a darker one if the base is already light: same hue, evenly spaced lightness. For colouring the members
    of a group in order, so the first-to-last ROI reads as a gradient of the group's colour."""
    base = normalize_hex(base_hex)
    if count <= 1:
        return [base] * max(count, 0)
    red, green, blue = (int(base[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    hue, lightness, saturation = colorsys.rgb_to_hls(red, green, blue)
    end = _GRADIENT_LIGHT_END if lightness < 0.55 else _GRADIENT_DARK_END
    colours = [base]
    for i in range(1, count):
        level = lightness + (end - lightness) * i / (count - 1)
        r, g, b = colorsys.hls_to_rgb(hue, level, saturation)
        colours.append("#{:02x}{:02x}{:02x}".format(round(r * 255), round(g * 255), round(b * 255)))
    return colours


def member_colors(base_hex: str, count: int, *, shades: bool) -> list[str]:
    """The colours of a group's ``count`` members, in order of id, when the group is (re)coloured ``base_hex``: with
    ``shades`` running from it to a lighter or darker shade (`gradient_tints`), without all ``base_hex`` itself."""
    return gradient_tints(base_hex, count) if shades else [normalize_hex(base_hex)] * max(count, 0)


def first_free_tint_index(base_hex: str, used_colors: Iterable[str]) -> int:
    """The smallest tint index of ``base_hex`` that none of ``used_colors``
    already shows - what the next ROI to join the group should get."""
    used = {color.lower() for color in used_colors if color}
    for index in range(_MAX_TINT_SEARCH):
        if tint_color(base_hex, index) not in used:
            return index
    # Every colour tried is taken (a huge group): a repeated colour is better than a frozen app.
    return len(used)


# --- colours past the end of a palette ------------------------------------------------------------------------

_EXTRA_HUES = 36
_EXTRA_LIGHTNESS_SATURATION = ((0.48, 0.70), (0.36, 0.65), (0.62, 0.70), (0.28, 0.55), (0.72, 0.60))
"""Kept off full saturation (neon) and off near-black / near-white, like the hand-picked colours."""
_candidates: list[tuple[str, tuple[float, float, float]]] | None = None


def _lab(hex_color: str) -> tuple[float, float, float]:
    """CIE L*a*b* (D65) of an sRGB colour: a space where the straight distance follows how different two colours look."""
    def linear(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(int(hex_color[i:i + 2], 16) / 255.0) for i in (1, 3, 5))
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883

    def f(t: float) -> float:
        return t ** (1.0 / 3.0) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116

    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def _distance(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5


def _candidate_colors() -> list[tuple[str, tuple[float, float, float]]]:
    """The colours further ones are picked from: 36 hues x 5 lightness / saturation levels (180), with their Lab."""
    global _candidates
    if _candidates is None:
        found = []
        for lightness, saturation in _EXTRA_LIGHTNESS_SATURATION:
            for step in range(_EXTRA_HUES):
                r, g, b = colorsys.hls_to_rgb(step / _EXTRA_HUES, lightness, saturation)
                color = "#{:02x}{:02x}{:02x}".format(round(r * 255), round(g * 255), round(b * 255))
                found.append((color, _lab(color)))
        _candidates = found
    return _candidates


def next_distinct_color(used_colors: Iterable[str]) -> str:
    """The candidate colour farthest (in Lab) from its nearest colour in ``used_colors``: a new group colour as
    different as possible from all in use. Deterministic (ties go to the earlier candidate)."""
    used = [_lab(normalize_hex(color)) for color in used_colors]
    if not used:
        return _candidate_colors()[0][0]
    best, best_distance = _candidate_colors()[0][0], -1.0
    for color, lab in _candidate_colors():
        distance = min(_distance(lab, other) for other in used)
        if distance > best_distance:
            best, best_distance = color, distance
    return best


def palette_colors(base: Iterable[str], count: int) -> list[str]:
    """``count`` colours: ``base`` (a palette) first, then one candidate after another, each the farthest from all
    colours given so far. No colour repeats until all 180 candidates are used too (a palette of 200+ groups), after
    which the list starts over."""
    chosen = [normalize_hex(color) for color in base][:max(count, 0)]
    if len(chosen) >= count:
        return chosen
    taken = set(chosen)
    pool = [(color, lab) for color, lab in _candidate_colors() if color not in taken]
    nearest = [min((_distance(lab, _lab(c)) for c in chosen), default=float("inf")) for _color, lab in pool]
    while len(chosen) < count and pool:
        pick = max(range(len(pool)), key=lambda i: (nearest[i], -i))
        color, lab = pool.pop(pick)
        nearest.pop(pick)
        chosen.append(color)
        nearest = [min(d, _distance(other, lab)) for d, (_c, other) in zip(nearest, pool)]
    cycle = list(chosen) or [DEFAULT_ROI_COLOR_HEX]
    while len(chosen) < count:  # every candidate given out: start over
        chosen.append(cycle[(len(chosen) - len(cycle)) % len(cycle)])
    return chosen
