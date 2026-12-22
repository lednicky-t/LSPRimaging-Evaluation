"""Stripes: find a striped sample's bands in an image and lay a 2D array of sample and reference rectangles on them (pure: numpy only, no Qt, no ROIs).

Made for samples deposited as parallel stripes (film) with bare substrate between them (design: `docs/stripe_roi_pattern_design_2026-12-18.md`). The
stripes are equivalent copies across; along a stripe the film may change, so each stripe is cut into **columns** (width and gap set by the user) and
every (stripe, column) cell becomes one sample rectangle. The **gaps** between stripes are the reference regions: one reference rectangle per (gap,
column), shared by the stripes on both sides of it.

Words (one meaning each): a **band** is one run across the stripes, either a *stripe* (the kind the samples are: darker by default) or a *gap* (the
kind between them). *Across* is the direction the bands follow each other (y for horizontal stripes), *along* the direction a stripe runs. Positions are
processed-image **pixel-index** coordinates (pixel ``(row, col)`` is the point ``(col, row)``), the space ROIs are stored in.

Steps:

1. **Orientation**: horizontal or vertical stripes; *auto* picks the direction whose median profile varies more.
2. **Bands**: the median profile across the stripes (median along them: robust to dust and the ruler's ticks), split at Otsu's threshold; runs shorter
   than `MIN_BAND_PX` join their neighbours; each edge is the sub-pixel crossing of the threshold.
3. **Odd bands** are not used: a band cut by the region's edge, or one whose height or level is far from the typical band of its kind
   (``height_tolerance`` as a share of the typical height, ``level_tolerance`` as a share of the stripe / gap contrast). That keeps out a ruler sitting in
   a gap and the seal at the edge of the chip. *Skip edge stripes* also leaves out the first and the last usable stripe. A band cut by the region's
   edge is left out too, unless ``use_cut_bands`` is on: then its visible part is used when that is a fair share of a typical band (``cut_min_share``,
   and not longer than the others), measured only from the edge that is really there (the region's edge needs no margin).
4. **Columns** along the stripes: as many of ``column_width_px`` (``column_gap_px`` apart) as fit in the region, centred in it.
5. **Each column finds its own edges**: the column's median profile, its own threshold (halfway between its stripe and gap levels), the crossing
   nearest the global edge. So a small tilt or bow of the stripes is followed with upright rectangles. An edge the column cannot find keeps the global
   one (counted in ``unrefined_edges``).
   *Align columns* (``align_columns``) instead gives every rectangle of one band the same rows in every column: the band's **common span**, from the
   latest start to the earliest end over all columns, so no rectangle reaches past an edge in any column; on a tilted sample the rectangles get lower
   by the tilt (said in a warning).
6. **Rectangles cover whole pixels**: across, a band's core is the pixel rows whose centres lie at least ``edge_margin_px`` inside its edges
   (*measured* height), or a fixed number of rows centred on the band (*fixed* height); along, the column's pixels. So which pixels a ROI holds is never
   decided by a centre that sits exactly on its edge.

Sample rectangle -> reference rectangles, as ``references`` says:

* *both*, *before*, *after*, *none*: the gap before its stripe (above / left) and the one after it (below / right), each only if it is usable, in the
  same column.
* *radius*: every usable gap's rectangle whose centre lies within ``link_radius_px`` of the sample rectangle's centre, in any column; with
  ``link_max`` above 0 only the nearest that many (ties: the lower gap, then the lower column). A gap no sample links to is not made (`SPARE`).
"""

from __future__ import annotations

import math
import warnings
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from ..progress import Cancelled

__all__ = [
    "Band",
    "HEIGHT_MODES",
    "MIN_BAND_PX",
    "ORIENTATIONS",
    "REFERENCE_MODES",
    "StripeError",
    "StripeResult",
    "StripeSettings",
    "find_stripes",
]

ORIENTATIONS = ("auto", "horizontal", "vertical")
HEIGHT_MODES = ("measured", "fixed")
REFERENCE_MODES = ("both", "before", "after", "radius", "none")
NEIGHBOUR_SIDES = {"both": (-1, 1), "before": (-1,), "after": (1,), "none": ()}
"""Neighbour reference modes: which bands beside a stripe (band index offsets) are its reference gaps."""
MIN_BAND_PX = 3
"""A run across the stripes shorter than this (px) is noise, not a band: it joins its neighbours."""
MIN_CONTRAST_TO_NOISE = 5.0
"""The stripe and gap levels must differ by at least this many times the profile's noise, or there is no stripe pattern."""

STRIPE, GAP = "stripe", "gap"
# What a band is used for (`Band.status`)
SAMPLE, REFERENCE, EDGE, ODD, CUT, SPARE = "sample", "reference", "edge", "odd", "cut", "spare"


class StripeError(ValueError):
    """Nothing can be made: the reason, as one sentence for the user."""


@dataclass(frozen=True, slots=True)
class StripeSettings:
    orientation: str = "auto"
    sample_dark: bool = True
    """The stripes (samples) are the darker bands; off: the brighter ones."""
    column_width_px: int = 20
    column_gap_px: int = 0
    edge_margin_px: float = 4.0
    """Measured height: how far inside a band's edges its rectangle starts, each side (the edges are blurred)."""
    height_mode: str = "measured"
    sample_height_px: int = 18
    """Fixed height only: rows of a sample rectangle."""
    reference_height_px: int = 18
    """Fixed height only: rows of a reference rectangle."""
    skip_edge_stripes: bool = True
    align_columns: bool = False
    """Every rectangle of one band gets the same rows in every column (the band's common span over all columns); off: each column follows its own edges."""
    references: str = "both"
    link_radius_px: float = 50.0
    """References *radius* only: a sample links every reference rectangle whose centre is at most this far from its own centre (px)."""
    link_max: int = 0
    """References *radius* only: link at most this many (the nearest); 0 = every one within the radius."""
    height_tolerance: float = 0.25
    level_tolerance: float = 0.15
    use_cut_bands: bool = False
    """Use a band the region's edge cuts (a stripe touching the image border) from its visible part, when it is at least `cut_min_share` of a typical band."""
    cut_min_share: float = 0.5
    """Cut bands only: the smallest visible part, as a share of the typical height of its kind."""

    def validate(self) -> None:
        """Raises `StripeError` for a value the finder cannot use."""
        if self.orientation not in ORIENTATIONS:
            raise StripeError(f"Unknown orientation {self.orientation!r}.")
        if self.height_mode not in HEIGHT_MODES:
            raise StripeError(f"Unknown height mode {self.height_mode!r}.")
        if self.references not in REFERENCE_MODES:
            raise StripeError(f"Unknown reference choice {self.references!r}.")
        if int(self.column_width_px) < 1 or int(self.column_gap_px) < 0:
            raise StripeError("The column width must be at least 1 px and the gap between columns at least 0 px.")
        if not (float(self.edge_margin_px) >= 0.0):
            raise StripeError("The edge margin must be 0 px or more.")
        if int(self.sample_height_px) < 1 or int(self.reference_height_px) < 1:
            raise StripeError("A fixed height must be at least 1 px.")
        if not (float(self.height_tolerance) > 0.0 and float(self.level_tolerance) > 0.0):
            raise StripeError("The odd-band tolerances must be above 0.")
        if not (float(self.link_radius_px) > 0.0) or int(self.link_max) < 0:
            raise StripeError("The link radius must be above 0 px and the most references per sample 0 (no limit) or more.")
        if not (0.0 < float(self.cut_min_share) <= 1.0):
            raise StripeError("The smallest visible share of a cut band must be above 0 and at most 100 %.")


@dataclass(frozen=True, slots=True)
class Band:
    kind: str
    """`STRIPE` or `GAP`."""
    start: float
    """Edge before the band, across, in image pixel-index coordinates (y for horizontal stripes, x for vertical); NaN when the region cuts it."""
    end: float
    level: float
    """Median of the profile over the band's middle half (image values)."""
    status: str
    """`SAMPLE`, `REFERENCE`, `EDGE` (a skipped edge stripe), `ODD`, `CUT` or `SPARE` (a usable gap no sample uses)."""
    reason: str = ""

    @property
    def height(self) -> float:
        return float(self.end - self.start)

    @property
    def is_cut(self) -> bool:
        return not (math.isfinite(self.start) and math.isfinite(self.end))


@dataclass(frozen=True)
class StripeResult:
    orientation: str
    """``"horizontal"`` or ``"vertical"`` (never auto: what was used)."""
    region: tuple[int, int, int, int]
    """``(x0, y0, x1, y1)``, inclusive pixel indices of the image part that was searched."""
    bands: tuple[Band, ...]
    """Every band across the region, in order."""
    threshold: float
    period_px: float
    """Median distance of neighbouring usable stripes' centres; NaN with fewer than two."""
    columns: tuple[tuple[int, int], ...]
    """``(first, last)`` pixel index of each column along the stripes (x for horizontal stripes), inclusive."""
    sample_bands: tuple[int, ...]
    """Index into `bands` of each sample stripe, in order across."""
    reference_bands: tuple[int, ...]
    """Index into `bands` of each reference gap, in order across."""
    sample_boxes: np.ndarray
    """``(stripes, columns, 4)``: ``cx, cy, width, height`` of each sample rectangle (image pixel-index)."""
    reference_boxes: np.ndarray
    """``(gaps, columns, 4)``: the same for each reference rectangle."""
    links: tuple[tuple[tuple[tuple[int, int], ...], ...], ...]
    """``links[stripe][column]``: the ``(gap, column)`` cells of `reference_boxes` that sample rectangle is measured against, ascending (neighbour modes:
    0, 1 or 2 gaps in its own column; *radius*: any number, any column)."""
    unrefined_edges: int
    warnings: tuple[str, ...]

    @property
    def stripe_count(self) -> int:
        return len(self.sample_bands)

    @property
    def column_count(self) -> int:
        return len(self.columns)

    @property
    def sample_count(self) -> int:
        return int(self.sample_boxes.shape[0] * self.sample_boxes.shape[1])

    @property
    def reference_count(self) -> int:
        return int(self.reference_boxes.shape[0] * self.reference_boxes.shape[1])

    @property
    def cut_stripe_count(self) -> int:
        """How many of the sample stripes are cut by the region's edge (used from their visible part only)."""
        return sum(1 for i in self.sample_bands if self.bands[i].is_cut)

    def counts(self) -> dict[str, int]:
        """How many bands of each status (`Band.status`), stripes and gaps together."""
        out: dict[str, int] = {}
        for band in self.bands:
            out[band.status] = out.get(band.status, 0) + 1
        return out


def find_stripes(
    image: np.ndarray,
    settings: StripeSettings,
    *,
    region: tuple[int, int, int, int] | None = None,
    progress: Callable[[float, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> StripeResult:
    """The stripe array of ``image`` (2D, processed space) under ``settings``, searched inside ``region`` (``(x0, y0, x1, y1)`` inclusive, clipped to the image;
    ``None`` = the whole image). NaN pixels are ignored. Raises `StripeError` when nothing can be made, `Cancelled` when ``cancelled()`` turns true."""
    settings.validate()

    def report(fraction: float, message: str) -> None:
        if cancelled is not None and cancelled():
            raise Cancelled()
        if progress is not None:
            progress(fraction, message)

    plane = np.asarray(image, dtype=np.float64)
    if plane.ndim != 2 or plane.size == 0:
        raise StripeError("The image is empty.")
    x0, y0, x1, y1 = _clip_region(region, plane.shape)
    crop = plane[y0 : y1 + 1, x0 : x1 + 1]
    orientation = settings.orientation if settings.orientation != "auto" else _auto_orientation(crop)
    horizontal = orientation == "horizontal"
    across_origin, along_origin = (y0, x0) if horizontal else (x0, y0)
    oriented = crop if horizontal else crop.T  # rows = across the stripes, columns = along them
    sign = 1.0 if settings.sample_dark else -1.0
    signed = oriented * sign  # stripes are the low values from here on
    has_nan = bool(np.isnan(signed).any())
    report(0.05, "Stripes: reading the profile...")

    profile = _fill_nan(_median_rows(signed, has_nan))
    threshold = _otsu(profile)
    bands_raw = _bands(profile, threshold)
    if not any(kind == STRIPE and not _cut(s, e) for kind, s, e in bands_raw):
        raise StripeError("No stripe found: no complete band darker than its surroundings in the region." if settings.sample_dark else
                          "No stripe found: no complete band brighter than its surroundings in the region.")
    levels = [_core_median(profile, s, e) for _kind, s, e in bands_raw]
    _check_contrast(profile, bands_raw, levels)

    # -- which bands are usable -------------------------------------------------------------------------------------------
    length_across = len(profile)
    status, reasons = _classify(bands_raw, levels, settings, length_across)
    stripes = [i for i, (kind, _s, _e) in enumerate(bands_raw) if kind == STRIPE and status[i] == SAMPLE]
    if not stripes:
        found = sum(1 for i, (kind, _s, _e) in enumerate(bands_raw) if kind == STRIPE and status[i] in (SAMPLE, EDGE))
        if found:
            raise StripeError(f"Skip edge stripes leaves no stripe ({found} found): switch it off or widen the region.")
        raise StripeError("No usable stripe: every stripe found is cut by the region's edge or unlike the others.")
    usable_gaps = [j for j, (kind, _s, _e) in enumerate(bands_raw) if kind == GAP and status[j] in (REFERENCE, SPARE)]
    radius_mode = settings.references == "radius"
    neighbour_links: list[tuple[int, ...]] = []  # neighbour modes: per sample stripe, its gap bands
    if radius_mode:
        gaps = usable_gaps  # candidates: which are used is known once the rectangles are placed
    else:
        for i in stripes:
            neighbour_links.append(tuple(i + d for d in NEIGHBOUR_SIDES[settings.references] if 0 <= i + d < len(bands_raw) and status[i + d] in (REFERENCE, SPARE)))
        gaps = sorted({j for mine in neighbour_links for j in mine})
    warnings_out: list[str] = []
    # A band the region cuts has its visible part from here on: the region's edge stands in for the missing edge.
    region_start, region_end = -0.5, length_across - 0.5
    eff = [(kind, region_start if math.isnan(s) else s, region_end if math.isnan(e) else e) for kind, s, e in bands_raw]
    cut_used = sum(1 for i in stripes + gaps if _cut(bands_raw[i][1], bands_raw[i][2]))
    if cut_used:
        warnings_out.append(f"{cut_used} band{'s' if cut_used != 1 else ''} cut by the region's edge: only the visible part is used.")
    _check_heights(eff, bands_raw, stripes, gaps, settings, warnings_out)

    # -- columns along the stripes -------------------------------------------------------------------------------------------
    length = signed.shape[1]
    width, gap = int(settings.column_width_px), int(settings.column_gap_px)
    count = (length + gap) // (width + gap)
    if count < 1:
        raise StripeError(f"A column of {width} px does not fit in the region ({length} px along the stripes).")
    offset = (length - (count * width + (count - 1) * gap)) // 2
    starts = [offset + k * (width + gap) for k in range(count)]

    # -- each column's own edges, then the rectangles ---------------------------------------------------------------------------
    last_boundary = len(bands_raw) - 1
    needed = sorted({b for i in stripes + gaps for b in (i - 1, i) if 0 <= b < last_boundary})  # boundary b lies between band b and band b + 1
    global_edge = {b: bands_raw[b][2] for b in needed}
    window = {b: max(1.5, min(_height(eff[b]), _height(eff[b + 1])) / 3.0) for b in needed}
    stripe_cores = [_middle(eff[i]) for i, (k, s, e) in enumerate(bands_raw) if k == STRIPE and status[i] in (SAMPLE, EDGE)]
    gap_cores = [_middle(eff[j]) for j, (k, s, e) in enumerate(bands_raw) if k == GAP and status[j] in (REFERENCE, SPARE)]
    profile_median = float(np.median(profile))
    sample_boxes = np.zeros((len(stripes), count, 4))
    reference_boxes = np.zeros((len(gaps), count, 4))
    unrefined = 0
    column_edges: list[dict[int, float]] = []  # per column: boundary -> its edge across (profile-index)
    for k, start in enumerate(starts):
        report(0.1 + 0.8 * k / count, f"Stripes: column {k + 1} of {count}...")
        column = _fill_nan(_median_rows(signed[:, start : start + width], has_nan))
        local = _local_threshold(column, stripe_cores, gap_cores, threshold + float(np.median(column)) - profile_median)
        edges: dict[int, float] = {-1: region_start, last_boundary: region_end}  # the region's own edges: no crossing to find
        for b in needed:
            found = _crossing(column, local, global_edge[b], window[b])
            if math.isnan(found):
                unrefined += 1
                found = global_edge[b]
            edges[b] = found
        column_edges.append(edges)

    def spans(i: int) -> list[tuple[float, float]]:
        """``(start, end)`` of band ``i`` in each column: its own edges, or with Align columns its common span in every column."""
        own = [(edges[i - 1], edges[i]) for edges in column_edges]
        if not settings.align_columns:
            return own
        common = (max(s for s, _e in own), min(e for _s, e in own))
        return [common] * count

    band_spans = {i: spans(i) for i in stripes + gaps}
    if settings.align_columns:
        shifts = [max(e[b] for e in column_edges) - min(e[b] for e in column_edges) for b in needed]
        _check_aligned(stripes, gaps, bands_raw, band_spans, settings, max(shifts, default=0.0), warnings_out)
    for k, start in enumerate(starts):
        along_centre = along_origin + start + (width - 1) / 2.0
        for boxes, indices, fixed_px in ((sample_boxes, stripes, settings.sample_height_px), (reference_boxes, gaps, settings.reference_height_px)):
            for row, i in enumerate(indices):
                band_start, band_end = band_spans[i][k]
                unrefined += _place(boxes, row, k, band_start, band_end, bands_raw[i], settings, fixed_px, along_centre, across_origin, width, horizontal)
    if unrefined:
        warnings_out.append(f"{unrefined} band edge{'s' if unrefined != 1 else ''} could not be found in its column and kept the edge of the whole region.")

    # -- links ------------------------------------------------------------------------------------------------------------
    report(0.92, "Stripes: linking reference ROIs...")
    if radius_mode:
        cell_links = _radius_links(sample_boxes, reference_boxes, float(settings.link_radius_px), int(settings.link_max))
        kept = sorted({g for row in cell_links for cell in row for g, _k in cell})
        new_row = {g: r for r, g in enumerate(kept)}
        links = tuple(tuple(tuple((new_row[g], c) for g, c in cell) for cell in row) for row in cell_links)
        reference_boxes = reference_boxes[kept] if kept else np.zeros((0, count, 4))
        gaps = [gaps[g] for g in kept]
    else:
        gap_row = {j: row for row, j in enumerate(gaps)}
        links = tuple(tuple(tuple((gap_row[j], k) for j in mine) for k in range(count)) for mine in neighbour_links)
    used = set(gaps)
    for j in usable_gaps:
        status[j] = REFERENCE if j in used else SPARE
    report(1.0, "Stripes: done.")

    centres = [(bands_raw[i][1] + bands_raw[i][2]) / 2.0 for i in stripes if not _cut(bands_raw[i][1], bands_raw[i][2])]
    period = float(np.median(np.diff(centres))) if len(centres) > 1 else math.nan
    bands = tuple(
        Band(kind, _image_across(s, across_origin), _image_across(e, across_origin), float(levels[i] * sign), status[i], reasons[i])
        for i, (kind, s, e) in enumerate(bands_raw)
    )
    return StripeResult(
        orientation=orientation, region=(x0, y0, x1, y1), bands=bands, threshold=float(threshold * sign), period_px=period,
        columns=tuple((along_origin + s, along_origin + s + width - 1) for s in starts), sample_bands=tuple(stripes), reference_bands=tuple(gaps),
        sample_boxes=sample_boxes, reference_boxes=reference_boxes, links=links, unrefined_edges=unrefined, warnings=tuple(warnings_out),
    )


# -- the profile -------------------------------------------------------------------------------------------------------------------


def _clip_region(region: tuple[int, int, int, int] | None, shape: tuple[int, int]) -> tuple[int, int, int, int]:
    height, width = shape
    if region is None:
        return 0, 0, width - 1, height - 1
    x0, y0, x1, y1 = (int(v) for v in region)
    x0, x1 = max(0, min(x0, x1)), min(width - 1, max(x0, x1))
    y0, y1 = max(0, min(y0, y1)), min(height - 1, max(y0, y1))
    if x1 < x0 or y1 < y0:
        raise StripeError("The region lies outside the image.")
    return x0, y0, x1, y1


def _median_rows(block: np.ndarray, has_nan: bool) -> np.ndarray:
    """Median of each row (along the stripes). NaN pixels are left out; a row of NaN only gives NaN."""
    if not has_nan:
        return np.median(block, axis=1)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # "All-NaN slice": that row is NaN, filled in by `_fill_nan`
        return np.nanmedian(block, axis=1)


def _fill_nan(profile: np.ndarray) -> np.ndarray:
    good = np.isfinite(profile)
    if good.all():
        return profile
    if not good.any():
        raise StripeError("The region holds no valid pixel.")
    index = np.arange(len(profile))
    return np.interp(index, index[good], profile[good])


def _auto_orientation(crop: np.ndarray) -> str:
    """The direction whose median profile varies more (5th to 95th percentile) has the bands following each other."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        rows, cols = np.nanmedian(crop, axis=1), np.nanmedian(crop, axis=0)

    def spread(p: np.ndarray) -> float:
        p = p[np.isfinite(p)]
        return float(np.percentile(p, 95) - np.percentile(p, 5)) if len(p) > 1 else 0.0

    return "horizontal" if spread(rows) >= spread(cols) else "vertical"


def _otsu(values: np.ndarray) -> float:
    """Otsu's threshold of ``values`` (256 bins): the split that makes the two groups most different."""
    low, high = float(values.min()), float(values.max())
    if not high > low:
        raise StripeError("The region has no contrast: every row looks the same.")
    hist, edges = np.histogram(values, bins=256, range=(low, high))
    centres = (edges[:-1] + edges[1:]) / 2.0
    w0 = np.cumsum(hist).astype(np.float64)
    w1 = w0[-1] - w0
    s0 = np.cumsum(hist * centres)
    with np.errstate(divide="ignore", invalid="ignore"):
        between = w0 * w1 * (s0 / w0 - (s0[-1] - s0) / w1) ** 2
    between[~np.isfinite(between)] = -1.0
    return float(edges[int(np.argmax(between)) + 1])


def _bands(profile: np.ndarray, threshold: float) -> list[tuple[str, float, float]]:
    """``(kind, start, end)`` of every run across, edges as profile-index positions (NaN where the profile ends)."""
    low = profile < threshold
    low = _merge_short_runs(low)
    change = np.flatnonzero(low[1:] != low[:-1])  # a run ends at index c, the next starts at c + 1
    starts = np.concatenate(([0], change + 1))
    ends = np.concatenate((change, [len(low) - 1]))
    bands = []
    for first, last in zip(starts, ends):
        kind = STRIPE if low[first] else GAP
        start = math.nan if first == 0 else _edge(profile, threshold, first - 0.5)
        end = math.nan if last == len(low) - 1 else _edge(profile, threshold, last + 0.5)
        bands.append((kind, start, end))
    return bands


def _merge_short_runs(low: np.ndarray) -> np.ndarray:
    """Runs shorter than `MIN_BAND_PX` take their neighbours' kind (shortest first, so a noisy edge never splits a band)."""
    low = low.copy()
    while True:
        change = np.flatnonzero(low[1:] != low[:-1])
        starts = np.concatenate(([0], change + 1))
        ends = np.concatenate((change, [len(low) - 1]))
        lengths = ends - starts + 1
        inner = [(lengths[k], k) for k in range(len(starts)) if lengths[k] < MIN_BAND_PX and 0 < k < len(starts) - 1]
        if not inner:
            return low
        _length, k = min(inner)
        low[starts[k] : ends[k] + 1] = not low[starts[k]]


def _edge(profile: np.ndarray, threshold: float, around: float) -> float:
    found = _crossing(profile, threshold, around, MIN_BAND_PX)
    return around if math.isnan(found) else found


def _crossing(profile: np.ndarray, threshold: float, around: float, window: float) -> float:
    """The threshold crossing of ``profile`` nearest ``around`` within ``window`` (sub-pixel, linear between neighbouring samples); NaN when there is none."""
    first = max(0, int(math.floor(around - window)))
    last = min(len(profile) - 1, int(math.ceil(around + window)))
    if last <= first:
        return math.nan
    part = profile[first : last + 1] - threshold
    sides = part < 0
    flips = np.flatnonzero(sides[1:] != sides[:-1])
    if len(flips) == 0:
        return math.nan
    a, b = part[flips], part[flips + 1]
    positions = first + flips + a / (a - b)
    near = positions[np.abs(positions - around) <= window]
    if len(near) == 0:
        return math.nan
    return float(near[np.argmin(np.abs(near - around))])


def _cut(start: float, end: float) -> bool:
    return not (math.isfinite(start) and math.isfinite(end))


def _height(band: tuple[str, float, float]) -> float:
    _kind, start, end = band
    return end - start if not _cut(start, end) else math.inf


def _middle(band: tuple[str, float, float]) -> tuple[int, int]:
    """The profile indices of a band's middle half (at least one), for its level."""
    _kind, start, end = band
    quarter = (end - start) / 4.0
    first, last = int(math.ceil(start + quarter)), int(math.floor(end - quarter))
    return (first, last) if last >= first else (int(round((start + end) / 2.0)),) * 2


def _core_median(profile: np.ndarray, start: float, end: float) -> float:
    first = 0 if math.isnan(start) else int(math.ceil(start + (end - start) / 4.0 if math.isfinite(end) else start + 1))
    last = len(profile) - 1 if math.isnan(end) else int(math.floor(end - (end - start) / 4.0 if math.isfinite(start) else end - 1))
    first, last = max(0, first), min(len(profile) - 1, last)
    if last < first:
        middle = int(round(np.clip(((0 if math.isnan(start) else start) + (len(profile) - 1 if math.isnan(end) else end)) / 2.0, 0, len(profile) - 1)))
        return float(profile[middle])
    return float(np.median(profile[first : last + 1]))


def _check_contrast(profile: np.ndarray, bands: list[tuple[str, float, float]], levels: list[float]) -> None:
    """Refuse a region whose stripe and gap levels differ by less than `MIN_CONTRAST_TO_NOISE` times the profile's noise (a uniform, noisy region)."""
    stripe_levels = [lv for (kind, _s, _e), lv in zip(bands, levels) if kind == STRIPE]
    gap_levels = [lv for (kind, _s, _e), lv in zip(bands, levels) if kind == GAP]
    if not stripe_levels or not gap_levels:
        raise StripeError("No stripe pattern: the region holds stripes but no gap beside them (widen the region).")
    contrast = float(np.median(gap_levels) - np.median(stripe_levels))
    residual = np.diff(profile) / math.sqrt(2.0)  # neighbouring rows: the noise, nearly free of the bands (edges are few)
    noise = 1.4826 * float(np.median(np.abs(residual - np.median(residual))))
    if noise > 0 and contrast < MIN_CONTRAST_TO_NOISE * noise:
        raise StripeError(f"No clear stripes: stripes and gaps differ by {contrast:.3g}, only {contrast / noise:.1f} times the noise.")


def _classify(bands: list[tuple[str, float, float]], levels: list[float], settings: StripeSettings, length: int) -> tuple[list[str], list[str]]:
    """Status and reason of each band (before the reference choice: a usable gap is `REFERENCE` here). ``length``: rows across the region."""
    status = [""] * len(bands)
    reasons = [""] * len(bands)
    complete = [i for i, (_k, s, e) in enumerate(bands) if not _cut(s, e)]
    typical: dict[str, tuple[float, float]] = {}
    for kind in (STRIPE, GAP):
        mine = [i for i in complete if bands[i][0] == kind]
        if mine:
            typical[kind] = (float(np.median([_height(bands[i]) for i in mine])), float(np.median([levels[i] for i in mine])))
    stripe_level = typical[STRIPE][1] if STRIPE in typical else float(np.median([lv for (k, _s, _e), lv in zip(bands, levels) if k == STRIPE]))
    gap_level = typical[GAP][1] if GAP in typical else float(np.median([lv for (k, _s, _e), lv in zip(bands, levels) if k == GAP]))
    contrast = abs(gap_level - stripe_level)
    for i, (kind, start, end) in enumerate(bands):
        used = SAMPLE if kind == STRIPE else REFERENCE
        if _cut(start, end):
            status[i], reasons[i] = _classify_cut(kind, start, end, levels[i], typical.get(kind), contrast, settings, length)
            if status[i] == SAMPLE and kind == GAP:
                status[i] = REFERENCE
            continue
        height, level = typical[kind]
        if abs(_height(bands[i]) - height) > settings.height_tolerance * height:
            status[i], reasons[i] = ODD, f"{_height(bands[i]):.1f} px high, the others {height:.1f} px"
        elif contrast > 0 and abs(levels[i] - level) > settings.level_tolerance * contrast:
            status[i], reasons[i] = ODD, f"level {abs(levels[i] - level) / contrast:.0%} of the contrast away from the others"
        else:
            status[i] = used
    if settings.skip_edge_stripes:
        usable = [i for i, (kind, _s, _e) in enumerate(bands) if kind == STRIPE and status[i] == SAMPLE]
        for i in {usable[0], usable[-1]} if usable else set():
            status[i], reasons[i] = EDGE, "first or last stripe (Skip edge stripes)"
    return status, reasons


def _classify_cut(kind: str, start: float, end: float, level: float, typical: tuple[float, float] | None, contrast: float, settings: StripeSettings,
                  length: int) -> tuple[str, str]:
    """Status and reason of a band the region's edge cuts: `CUT` (not used), or `SAMPLE` (used from its visible part; the caller turns a gap into `REFERENCE`)."""
    if not settings.use_cut_bands:
        return CUT, "cut by the edge of the region"
    if math.isnan(start) and math.isnan(end):
        return CUT, "fills the whole region"
    if typical is None:
        return CUT, "cut by the edge of the region, and no complete band of its kind to compare it with"
    height, typical_level = typical
    visible = (length - 0.5 if math.isnan(end) else end) - (-0.5 if math.isnan(start) else start)
    real_edges = 1  # the one side the region does not cut
    inside = visible - (float(settings.edge_margin_px) * real_edges if settings.height_mode == "measured" else 0.0)
    if visible < settings.cut_min_share * height:
        return CUT, f"cut by the edge of the region: {visible:.1f} px visible, less than {settings.cut_min_share:.0%} of the others' {height:.1f} px"
    if visible > height * (1.0 + settings.height_tolerance):
        return CUT, f"cut by the edge of the region and {visible:.1f} px high, the others {height:.1f} px (a wide band, not a stripe)"
    if inside < 1.0:
        return CUT, f"cut by the edge of the region: nothing is left of the {visible:.1f} px visible after the edge margin"
    if contrast > 0 and abs(level - typical_level) > settings.level_tolerance * contrast:
        return CUT, f"cut by the edge of the region and its level is {abs(level - typical_level) / contrast:.0%} of the contrast away from the others"
    return SAMPLE, f"cut by the edge of the region: its {visible:.1f} px visible are used"


def _check_heights(bands, raw, stripes: list[int], gaps: list[int], settings: StripeSettings, out: list[str]) -> None:
    """Refuse an edge margin that leaves nothing of a band, and warn about a fixed height taller than the lowest band. Only complete bands count: a band the
    region cuts was already judged by `_classify_cut` (its visible part, one margin), and its low height is the region's edge, not the stripe's."""
    margin = float(settings.edge_margin_px)
    for indices, what, fixed in ((stripes, "stripe", settings.sample_height_px), (gaps, "gap", settings.reference_height_px)):
        complete = [i for i in indices if not _cut(raw[i][1], raw[i][2])]
        for i in complete:
            height = _height(bands[i])
            if settings.height_mode == "measured" and height - 2.0 * margin < 1.0:
                raise StripeError(f"The edge margin ({margin:g} px on each side) leaves nothing of a {what} {height:.1f} px high: make it smaller.")
        if settings.height_mode == "fixed" and complete:
            low = min(_height(bands[i]) for i in complete)
            if fixed > low:
                out.append(f"The fixed {what} height ({fixed} px) is more than the lowest {what} ({low:.1f} px): those ROIs reach past its edges.")


def _local_threshold(column: np.ndarray, stripe_cores: list[tuple[int, int]], gap_cores: list[tuple[int, int]], fallback: float) -> float:
    """Halfway between this column's stripe and gap levels (the illumination changes along the stripes); ``fallback`` without both."""
    if not stripe_cores or not gap_cores:
        return fallback
    stripe = float(np.median(np.concatenate([column[a : b + 1] for a, b in stripe_cores])))
    gap = float(np.median(np.concatenate([column[a : b + 1] for a, b in gap_cores])))
    return (stripe + gap) / 2.0


def _place(boxes: np.ndarray, row: int, k: int, start: float, end: float, band, settings: StripeSettings, fixed_px: int, along_centre: float,
           across_origin: int, width: int, horizontal: bool) -> int:
    """Write one rectangle (whole pixels across) into ``boxes[row, k]``; returns 1 when the column's edges left no row and the band's global edges were used."""
    fallback = 0
    margin_before, margin_after = _margins(band, settings)
    if settings.height_mode == "measured":
        first, last = int(math.ceil(start + margin_before - 1e-9)), int(math.floor(end - margin_after + 1e-9))
        if last < first:  # this column's edges came out too close: the band's own edges (checked to leave at least one row)
            fallback = 1
            own_start, own_end = (start if math.isnan(band[1]) else band[1]), (end if math.isnan(band[2]) else band[2])
            first, last = int(math.ceil(own_start + margin_before - 1e-9)), int(math.floor(own_end - margin_after + 1e-9))
    else:
        centre = (start + end) / 2.0
        first = int(math.floor(centre - (fixed_px - 1) / 2.0 + 0.5))
        last = first + int(fixed_px) - 1
        if math.isnan(band[1]):
            first = max(first, int(math.ceil(start)))  # a cut band's rows stay inside the region
            last = max(last, first)
        if math.isnan(band[2]):
            last = min(last, int(math.floor(end)))
            first = min(first, last)
    across_centre = across_origin + (first + last) / 2.0
    size = float(last - first + 1)
    if horizontal:
        boxes[row, k] = (along_centre, across_centre, float(width), size)
    else:
        boxes[row, k] = (across_centre, along_centre, size, float(width))
    return fallback


def _margins(band, settings: StripeSettings) -> tuple[float, float]:
    """Edge margin before and after a band (*measured* height). The region's own edge (a cut band's missing side) needs none and holds no rows past it."""
    margin = float(settings.edge_margin_px)
    return (0.0 if math.isnan(band[1]) else margin), (0.0 if math.isnan(band[2]) else margin)


def _check_aligned(stripes: list[int], gaps: list[int], bands, band_spans: dict[int, list[tuple[float, float]]], settings: StripeSettings, shift: float,
                   out: list[str]) -> None:
    """Align columns: refuse a band whose common span leaves no row (*measured* height: after the edge margins), and say how far the edges move across the
    region (``shift``, px), since that much is lost from every aligned rectangle."""
    if settings.height_mode == "measured":
        for indices, what in ((stripes, "stripe"), (gaps, "gap")):
            for number, i in enumerate(indices, start=1):
                start, end = band_spans[i][0]
                before, after = _margins(bands[i], settings)
                if int(math.floor(end - after + 1e-9)) < int(math.ceil(start + before - 1e-9)):
                    raise StripeError(f"Align columns: no row lies inside {what} {number} in every column (its edges move by up to {shift:.1f} px across the "
                                      "region). Switch Align columns off, search a narrower region, or lower the edge margin.")
    if shift >= 1.0:
        out.append(f"Align columns: the band edges move by up to {shift:.1f} px across the region (a tilt or bow); the aligned ROIs keep only the rows "
                   "inside the band in every column.")


def _radius_links(sample_boxes: np.ndarray, reference_boxes: np.ndarray, radius: float, most: int) -> list[list[tuple[tuple[int, int], ...]]]:
    """``links[stripe][column]``: the ``(gap, column)`` reference cells whose centres lie within ``radius`` of the sample's centre, ascending; with ``most``
    above 0 only the nearest ``most`` of them (equal distances: the lower gap, then the lower column, so the answer never depends on float order)."""
    stripes, columns = sample_boxes.shape[:2]
    ref_columns = reference_boxes.shape[1]
    centres = reference_boxes[:, :, :2].reshape(-1, 2)  # flat index = gap * columns + column
    out: list[list[tuple[tuple[int, int], ...]]] = []
    for s in range(stripes):
        row = []
        for k in range(columns):
            distance = np.hypot(centres[:, 0] - sample_boxes[s, k, 0], centres[:, 1] - sample_boxes[s, k, 1])
            inside = np.flatnonzero(distance <= radius + 1e-9)
            nearest = inside[np.lexsort((inside, distance[inside]))]
            if most > 0:
                nearest = nearest[:most]
            row.append(tuple(sorted((int(f) // ref_columns, int(f) % ref_columns) for f in nearest)))
        out.append(row)
    return out


def _image_across(position: float, origin: int) -> float:
    return position + origin if math.isfinite(position) else math.nan
