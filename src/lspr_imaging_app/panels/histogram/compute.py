"""Pure-math half of the Histogram panel: binning and the "wand" auto-range.

No Qt, no window/module references - takes plain arrays and numbers, returns
plain arrays and numbers, so it is testable and reusable without a running
GUI (CLAUDE.md: "Don't mix scientific code with GUI code").
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field, replace

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.signal import find_peaks

DEFAULT_INTENSITY_MIN = 0.0
DEFAULT_INTENSITY_MAX = 65535.0
"""A 16-bit sensor's full range - the common case (CLAUDE.md: "x-axis is
more or less given by image depth, usually 16bit"). Passed as a parameter
everywhere below rather than hard-coded into the functions themselves, so a
future dtype-aware caller can supply a different depth without another
refactor - unlike the stable app, where this pair was a `MainWindow` class
constant reached into from several unrelated methods."""

DEFAULT_BIN_WIDTH = 512.0
"""Matches the stable app's default (`histogram_bins_spin`'s starting
value) - a validated starting point for a 16-bit sensor, not re-derived
here."""


def histogram_edges(
    bin_width: float,
    *,
    floor: float = DEFAULT_INTENSITY_MIN,
    ceiling: float = DEFAULT_INTENSITY_MAX,
) -> np.ndarray:
    """Bin edges `bin_width` apart, spanning the full `[floor, ceiling]`
    range - fixed regardless of what the current frame's own pixel values
    happen to span (maintainer's spec, 2026-09-29: "x-axis should be from
    min to max, using 0 as min and max of 16bit value as max"). Every curve
    is binned against the same edges either way, so this only changes how
    much empty axis is visible around the data, never a curve's shape.
    """
    if bin_width <= 0:
        raise ValueError(f"bin_width must be > 0, got {bin_width}")
    if ceiling <= floor:
        raise ValueError(f"ceiling must be > floor, got floor={floor}, ceiling={ceiling}")
    return np.arange(floor, ceiling + bin_width, bin_width)


def snap_bin_width(bin_width: float, value_step: int) -> float:
    """The bin width to use for data whose values are all multiples of ``value_step`` (16 for a 12-bit camera writing
    16-bit files, `DatasetModule.value_step`): the nearest multiple of the step, at least one step. 1 = no step, the width
    is kept.

    Why (2026-12-16, maintainer's choice of "option 1", `docs/histogram_value_step_2026-12-16.md`): bins start at 0, so
    with a width that is a multiple of the step every bin holds the same number of possible values and the curve is
    smooth. A width under the step leaves empty bins between full ones (gaps: half the bins at 8 DN), and any other width
    puts one more possible value into every few bins: a regular ripple that looks like structure (worst bin off by 63 % at
    20 DN, 37 % at 24, 13 % at 100, on simulated 12-bit frames with 490 DN of noise)."""
    step = int(value_step)
    if step <= 1:
        return float(bin_width)
    return float(max(step, int(np.floor(float(bin_width) / step + 0.5)) * step))


def population_counts(values: np.ndarray, edges: np.ndarray) -> np.ndarray:
    """Raw per-bin counts for `values` against `edges` - non-finite values
    (NaN from a masked/invalid pixel) are dropped first, matching
    `histogram_edges`'s own finite-only convention."""
    finite = np.asarray(values, dtype=np.float64)
    return counts_of_finite(finite[np.isfinite(finite)], edges)


def counts_of_finite(finite_values: np.ndarray, edges: np.ndarray) -> np.ndarray:
    """`population_counts` for values the caller has already reduced to the finite ones (no NaN / inf):
    skips the `float64` copy, `isfinite` pass and boolean indexing `population_counts` repeats. The
    redraw does those once for the whole frame (measured 2026-10-14: ~12 of ~39 ms per redraw on a
    1.2 MP image; the sort inside `np.histogram` is the other ~21 ms and cannot be avoided: a
    searchsorted + bincount version is identical but slower)."""
    counts, _ = np.histogram(np.asarray(finite_values, dtype=np.float64), bins=edges)
    return counts.astype(np.float64)


_CODE_BLOCK_PIXELS = 32768
"""Pixels per block in `bin_codes`: the block's float64 copy and its temporaries (~256 KB each) stay in the CPU cache.
Measured 2026-12-17 (`docs/histogram_update_when_ready_2026-12-17.md`): the same work on the whole frame at once is
about twice as slow, because every step then reads and writes main memory."""

_EXACT_LIMIT = float(2**24)
"""Edges and bin width at most this (and whole numbers) keep `bin_codes` exact; see there."""


def bin_codes(image: np.ndarray, edges: np.ndarray) -> np.ndarray | None:
    """Each pixel's bin, as a flat array of `image.size` codes: ``0 .. n - 1`` the bin (``n = edges.size - 1``), ``n``
    a finite value outside the edges, ``n + 1`` no value (NaN or infinite). The same bins `np.histogram(values,
    bins=edges)` gives, bin for bin: below the first edge and above the last are outside, the last bin includes its
    right edge.

    Why (2026-12-17): `np.histogram` with an array of edges sorts the pixels (O(n log n)) and every curve sorts its own
    pixels again. The edges here are evenly spaced, so a pixel's bin is just ``floor((value - first edge) / width)``:
    one pass, done once, and each curve is then a `np.bincount` of the codes it covers. 1.2 MP frame: 15.9 -> 7.4 ms,
    bin width 1 40.7 -> 7.3 ms; 4 MP: 55 -> 25 ms (`docs/histogram_update_when_ready_2026-12-17.md`).

    **Exact, not approximately equal**, when the conditions below hold (otherwise `None`: the caller sorts as before):

    - float32 (or 8 / 16-bit integer) pixels: in float64 ``value - first edge`` is then exact, and a value just below
      an edge differs from it by at least a float32 step, far more than the float64 rounding of the division, so the
      floor never jumps to the next bin;
    - whole-number, evenly spaced edges below 2**24 (the Histogram's own: `histogram_edges` with a whole bin width,
      which `snap_bin_width` and the settings' whole-number spin box give).

    Pinned against `np.histogram` by `tests/unit/test_lspri_histogram_redraw_counts.py`."""
    if image.dtype not in (np.float32, np.uint8, np.int8, np.uint16, np.int16) or edges.size < 2:
        return None
    first, width = float(edges[0]), float(edges[1] - edges[0])
    n = int(edges.size - 1)
    last = float(edges[-1])
    if (
        width <= 0.0 or first != np.floor(first) or width != np.floor(width)
        or max(abs(first), abs(last)) > _EXACT_LIMIT
        or not np.array_equal(edges, first + width * np.arange(n + 1, dtype=np.float64))
    ):
        return None
    flat = np.ascontiguousarray(image).reshape(-1)
    codes = np.empty(flat.size, dtype=np.intp)  # intp: `np.bincount` would copy any other integer type first
    for start in range(0, flat.size, _CODE_BLOCK_PIXELS):
        stop = min(start + _CODE_BLOCK_PIXELS, flat.size)
        values = flat[start:stop]  # the pixels' own type: the edges are whole numbers below 2**24, exact in float32 too
        with np.errstate(invalid="ignore"):
            if first == 0.0:
                bins = np.divide(values, width, dtype=np.float64)
            else:
                bins = np.subtract(values, first, dtype=np.float64)
                np.divide(bins, width, out=bins)
            np.floor(bins, out=bins)
            outside = (values < first) | (values > last)  # NaN is neither: it gets its own code just below
        bins[outside] = n
        bins[values == last] = n - 1  # the last bin includes its right edge
        bins[~np.isfinite(values)] = n + 1
        codes[start:stop] = bins  # whole numbers 0 .. n + 1 here: the cast to integers is exact
    return codes


def _bounding_box(region: np.ndarray) -> tuple[slice, slice] | None:
    """The rows and columns `region` (a 2-D boolean map) touches, or `None` when it is empty."""
    rows = np.flatnonzero(region.any(axis=1))
    if rows.size == 0:
        return None
    columns = np.flatnonzero(region[rows[0] : rows[-1] + 1].any(axis=0))
    return slice(int(rows[0]), int(rows[-1]) + 1), slice(int(columns[0]), int(columns[-1]) + 1)


def _code_counts(codes: np.ndarray, n: int, where: np.ndarray | None) -> np.ndarray:
    """`np.bincount` of the codes at `where` (a boolean map of the frame; `None` = every pixel): ``n + 2`` counts,
    the bins, then "outside the edges", then "no value"."""
    chosen = codes if where is None else codes[where.reshape(-1)]
    return np.bincount(chosen, minlength=n + 2)


@dataclass(frozen=True)
class RedrawCounts:
    """What one Histogram redraw needs from the frame, worked out away from the GUI thread."""

    total_pixels: int
    """Pixels with a value (finite) in `image`."""
    in_domain: int
    """Pixels the area selection allows: every pixel when there is no selection."""
    all_counts: np.ndarray
    ignore_counts: np.ndarray | None
    """Counts of the Ignore-mask pixels, or None when there is no mask."""
    region_counts: dict[str, np.ndarray] = field(default_factory=dict)
    """Counts of the pixels inside each extra region asked for (the "Everything" view's selection and lock curves), by name."""
    roi_counts: dict[str, np.ndarray | None] = field(default_factory=dict)
    """Counts of the finite pixels inside each ROI mask asked for (sample, reference, and the same for the ROIs selected in the
    ROI table), by name; `None` where the mask was `None` (no ROIs, or the masks are still being built)."""


def redraw_counts(
    image: np.ndarray,
    region: np.ndarray | None,
    ignore_mask: np.ndarray | None,
    edges: np.ndarray,
    extra_regions: dict[str, np.ndarray] | None = None,
    roi_masks: dict[str, np.ndarray | None] | None = None,
) -> RedrawCounts:
    """The heavy numeric half of a Histogram redraw (~25 ms on a 1.2 MP frame, 17 of it the sort inside
    `np.histogram`), written so it can run on a worker thread: it only reads its arguments (the frame, the
    area-selection region and the ignore mask are never modified in place by the app) and returns new ones.
    Pixels outside `region` count as "no data", like NaN pixels; `ignore_mask` must have `image`'s shape.
    `extra_regions` ({name: boolean map of `image`'s shape}) are counted *besides* the whole-frame curve, not instead of
    it: `region_counts[name]` holds the counts of the finite pixels inside that map (same bins, raw counts).
    `roi_masks` the same, into `roi_counts` (the ROI curves; they were counted on the GUI thread until 2026-12-16, up to
    ~12 ms per curve on a 1.2 MP frame: `docs/histogram_perf_audit_2026-12-16.md`).

    Counts through `bin_codes` when it is exact for these inputs (always, for the Histogram's own edges and frames), else
    by sorting (`_redraw_counts_by_sorting`); both give the same numbers, bin for bin."""
    n = int(edges.size - 1)
    in_domain = int(np.count_nonzero(region)) if region is not None else int(image.size)
    # With an area selection nothing outside it is counted, so only its bounding box is coded (a small selection costs
    # little); every map is cut to the same box. Same counts: what is cut away lies outside the selection.
    box = None if region is None or image.ndim != 2 else _bounding_box(region)
    if region is not None and image.ndim == 2 and box is None:  # an empty selection: every curve is empty
        box = (slice(0, 0), slice(0, 0))
    if box is not None:
        image, region = image[box], region[box]
        ignore_mask = None if ignore_mask is None else ignore_mask[box]
        extra_regions = {name: mask[box] for name, mask in (extra_regions or {}).items()}
        roi_masks = {name: None if mask is None else mask[box] for name, mask in (roi_masks or {}).items()}
    codes = bin_codes(image, edges)
    if codes is None:
        return replace(_redraw_counts_by_sorting(image, region, ignore_mask, edges, extra_regions, roi_masks), in_domain=in_domain)

    def within(mask: np.ndarray | None) -> np.ndarray | None:
        """Where a curve counts: its own map, inside the area selection when there is one (outside it is "no data")."""
        if mask is None:
            return region
        return mask if region is None else mask & region

    frame = _code_counts(codes, n, region)
    return RedrawCounts(
        total_pixels=int(frame[: n + 1].sum()),  # the finite pixels: in a bin or outside the edges
        in_domain=in_domain,
        all_counts=frame[:n].astype(np.float64),
        ignore_counts=None if ignore_mask is None else _code_counts(codes, n, within(ignore_mask))[:n].astype(np.float64),
        region_counts={
            name: _code_counts(codes, n, within(mask))[:n].astype(np.float64) for name, mask in (extra_regions or {}).items()
        },
        roi_counts={
            name: None if mask is None else _code_counts(codes, n, within(mask))[:n].astype(np.float64)
            for name, mask in (roi_masks or {}).items()
        },
    )


def _redraw_counts_by_sorting(
    image: np.ndarray,
    region: np.ndarray | None,
    ignore_mask: np.ndarray | None,
    edges: np.ndarray,
    extra_regions: dict[str, np.ndarray] | None = None,
    roi_masks: dict[str, np.ndarray | None] | None = None,
) -> RedrawCounts:
    """`redraw_counts` through `np.histogram` (which sorts the pixels): for edges or pixel types `bin_codes` cannot
    count exactly, and the reference the fast path is tested against. Its numbers were the Histogram's until 2026-12-17."""
    if region is not None:
        image = np.where(region, image, np.float32(np.nan))
    finite = np.isfinite(image)
    total_pixels = int(np.count_nonzero(finite))
    in_domain = int(np.count_nonzero(region)) if region is not None else int(image.size)
    all_counts = counts_of_finite(image[finite], edges)
    ignore_counts = None if ignore_mask is None else population_counts(image[ignore_mask], edges)
    region_counts = {name: counts_of_finite(image[finite & mask], edges) for name, mask in (extra_regions or {}).items()}
    roi_counts = {
        name: None if mask is None else counts_of_finite(image[finite & mask], edges) for name, mask in (roi_masks or {}).items()
    }
    return RedrawCounts(
        total_pixels=total_pixels, in_domain=in_domain, all_counts=all_counts, ignore_counts=ignore_counts,
        region_counts=region_counts, roi_counts=roi_counts,
    )


def finite_min_max(image: np.ndarray) -> tuple[float, float] | None:
    """The smallest and largest finite pixel value of `image`, or `None` when it has none. `np.nanmin` / `np.nanmax`
    skip NaN without the copy that `image[np.isfinite(image)]` makes (0.2 vs 5.5 ms on a 1.2 MP frame); an infinite
    value (which those two would return) falls back to the copying form, so the answer is always the finite one."""
    if image.size == 0:
        return None
    with np.errstate(invalid="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # "All-NaN slice encountered": handled just below
        low, high = float(np.nanmin(image)), float(np.nanmax(image))
    if np.isnan(low):
        return None
    if np.isinf(low) or np.isinf(high):
        finite = image[np.isfinite(image)]
        return (float(finite.min()), float(finite.max())) if finite.size else None
    return low, high


def excluded_pixel_text(image: np.ndarray) -> str | None:
    """"12 345 px no data, 10.4%" for the pixels of `image` without a value
    (NaN), or `None` when there are none. Those pixels are left out of every
    count, percentage and normalisation in this panel."""
    return excluded_pixel_text_from_counts(int(image.size), int(np.count_nonzero(np.isfinite(image))))


def excluded_pixel_text_from_counts(total: int, finite: int) -> str | None:
    """`excluded_pixel_text` from counts the caller already has (`total` pixels, `finite` of them with a value)."""
    excluded = total - finite
    if excluded == 0 or total == 0:
        return None
    return f"{excluded:,} px no data, {excluded / total * 100.0:.1f}%".replace(",", " ")


def as_percent(counts: np.ndarray, total_pixel_count: int) -> np.ndarray:
    """`counts` as a percentage of `total_pixel_count` (the "All pixels"
    population's own total, shared by every curve so they stay comparable to
    each other) - the panel's %-of-total Y-axis mode."""
    if total_pixel_count <= 0:
        return np.zeros_like(counts)
    return counts / float(total_pixel_count) * 100.0


def peak_count(counts: np.ndarray) -> float:
    """Tallest bin of `counts`, or 0.0 for an empty array."""
    return float(np.max(counts)) if counts.size else 0.0


def as_normalized(counts: np.ndarray, reference_peak: float) -> np.ndarray:
    """`counts` divided by `reference_peak`, the tallest bin of the "All
    pixels" curve (maintainer's spec, 2026-09-30: "normalization would be
    towards highest value"; revised 2026-10-03: every curve is normalized
    towards the main plot - all pixels - not to its own peak). The All-pixels
    curve therefore peaks at exactly `1.0`, and every other population reads
    as a fraction of that, so relative population size stays visible (same
    as `as_percent`'s shared `total_pixel_count`). A sub-population can never
    exceed 1.0, since its counts are a subset of the all-pixels counts.
    A zero `reference_peak` (no finite pixels) returns zeros rather than
    dividing by zero."""
    if reference_peak <= 0.0:
        return np.zeros_like(counts)
    return counts / reference_peak


def scaled_to_peak(counts: np.ndarray, target_peak: float) -> np.ndarray:
    """`counts` rescaled so its own tallest bin equals `target_peak`. Used for
    the selected-ROI curves, whose raw counts are far below the whole-frame
    curves': this keeps their *shape* readable on the shared axis. An empty
    population (peak 0) returns zeros."""
    peak = peak_count(counts)
    if peak <= 0.0:
        return np.zeros_like(counts)
    return counts * (target_peak / peak)


def estimate_roi_intensity_range(
    values: np.ndarray,
    *,
    intensity_min: float = DEFAULT_INTENSITY_MIN,
    intensity_max: float = DEFAULT_INTENSITY_MAX,
    debris_ceiling_fraction: float = 0.23,
    bins: int = 512,
) -> tuple[float, float] | None:
    """Auto-locate the darker ("ROI") population's intensity band in a
    reference image's histogram, so the Highlight range - which
    semi-automatic ROI detection searches within - can be set automatically
    instead of the user dragging it by hand every time.

    Verbatim port of the stable app's `processing/roi_histogram.py` (same
    name, same algorithm, same docstring below) - this function is pure
    numpy/scipy with zero GUI coupling, so it needed no rework, only a new
    home. Assumes the same bimodal-histogram physics as
    `processing/reference_selection.spot_peak_separation` (the stable app's
    `bimodal_dip_contrast`, which this replaced 2026-12-16), plus specifics confirmed to hold for LSPRi
    reference images on a 16-bit sensor (0..65535):

    - Below roughly `debris_ceiling_fraction` of the full range (~15000 on a
      16-bit sensor) is debris/dust, not a real ROI - it can form its own
      histogram peak and must be excluded even when prominent.
    - Real ROIs never go fully black: the true ROI peak sits clearly above
      that debris band (typically ~20000-50000, though this is not hard-coded
      since it shifts with exposure - only the debris floor is).
    - The background peak is always the taller of the two real peaks, because
      the background covers more of the frame than the ROIs do - this (not
      absolute position) is what identifies which peak is background.
    - The ROI peak sits at or below the background peak's intensity: ROIs
      absorb light, so they are never brighter than background. This is why
      detection always runs on the reference image, which has the strongest
      such contrast.

    Returns (lower, upper) bounds - the histogram valleys flanking the ROI
    peak - or None if no separable ROI peak is found above the debris band
    (e.g. a near-uniform or unimodal image), so the caller can fall back to
    asking the user to set the range by hand rather than guessing.
    """
    finite = np.asarray(values, dtype=np.float64)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0 or intensity_max <= intensity_min:
        return None

    counts, edges = np.histogram(finite, bins=bins, range=(intensity_min, intensity_max))
    smoothed = gaussian_filter1d(counts.astype(np.float64), sigma=max(1.0, bins / 100.0))
    if smoothed.max() <= 0.0:
        return None
    centers = 0.5 * (edges[:-1] + edges[1:])

    # Zero-pad so a peak pinned to the very first/last bin can still register
    # (find_peaks requires both neighbors) - same trick as `spot_peak_separation`.
    padded = np.concatenate(([0.0], smoothed, [0.0]))
    peak_indices, _ = find_peaks(padded, prominence=smoothed.max() * 0.01)
    if peak_indices.size == 0:
        return None
    peak_indices = peak_indices - 1

    debris_ceiling = intensity_min + debris_ceiling_fraction * (intensity_max - intensity_min)
    candidates = [int(i) for i in peak_indices if centers[i] > debris_ceiling]
    if len(candidates) < 2:
        return None

    candidates.sort(key=lambda i: smoothed[i], reverse=True)
    background_index = candidates[0]
    roi_candidates = [i for i in candidates[1:] if centers[i] < centers[background_index]]
    if not roi_candidates:
        return None
    roi_index = max(roi_candidates, key=lambda i: smoothed[i])

    lower_start = int(np.searchsorted(centers, debris_ceiling))
    if lower_start < roi_index:
        lower_index = lower_start + int(np.argmin(smoothed[lower_start : roi_index + 1]))
    else:
        lower_index = roi_index
    upper_index = roi_index + int(np.argmin(smoothed[roi_index : background_index + 1]))

    lower_bound = float(centers[lower_index])
    upper_bound = float(centers[upper_index])
    if upper_bound <= lower_bound:
        return None
    return lower_bound, upper_bound
