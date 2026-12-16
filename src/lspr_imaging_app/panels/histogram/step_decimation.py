"""What the Histogram plot *draws* when a curve has far more bins than the plot has pixels (2026-12-16).

At bin width 1 a curve has 65 535 bins; six curves made one repaint of the plot take ~420 ms (offscreen, 700 px wide),
and the plot repaints on every cursor move over the image (the value tick). Thousands of bins inside one screen pixel
draw nothing but a vertical line from their lowest to their highest value, so the curve is drawn from blocks of bins
instead: each block becomes two steps, its lowest and its highest bin, in the order they come. Display only - the
plot keeps the exact counts for its export and cursor readout (`HistogramPlot`), and nothing here is saved.

Pure numpy (no Qt), so it is tested by itself (`tests/unit/test_lspri_histogram_step_decimation.py`).

- Inside the visible X range a block is at most one screen pixel wide, so every pixel column still spans the same
  lowest .. highest value as the full curve there (where the bins' steps cross *inside* a pixel may differ by under a
  pixel). Outside it the blocks are coarse (nothing there is seen). Measured offscreen, 6 curves, 645 px: bin width 1
  421 -> ~21 ms per repaint, bin width 8 41 -> ~11 ms; bin widths of 64 and up are not thinned.
- Every block keeps its lowest and highest bin, so the curve's overall bounds (X: first and last edge; Y: lowest and
  highest bin) are exactly the full curve's: the Y fit (`refit_y`, the "A" button) is unchanged.
- Below `MIN_BINS_PER_PIXEL` bins per pixel the arrays are returned untouched (the usual bin widths: no change at all).
"""

from __future__ import annotations

import math

import numpy as np

MIN_BINS_PER_PIXEL = 4
"""Below this many bins per screen pixel (over the whole curve) the curve is drawn as it is."""

_OUTSIDE_BLOCKS = 64
"""Most blocks on each side of the visible range (only their bounds matter there)."""


def _blocks(edges: np.ndarray, values: np.ndarray, size: int) -> tuple[np.ndarray, np.ndarray]:
    """`values` (with `edges`, one longer) grouped `size` bins at a time; each block becomes two steps, its lowest and
    its highest value in the order they come, split at a real bin edge. Returns the left edges (no closing edge) and
    the values. `size` 1 returns the bins as they are."""
    n = values.size
    if n == 0:
        return edges[:0], values[:0]
    if size <= 1:
        return edges[:-1], values
    starts = np.arange(0, n, size)
    pad = starts.size * size - n
    padded = np.concatenate([values, np.repeat(values[-1:], pad)]) if pad else values  # repeating the last value changes no min / max
    grid = padded.reshape(starts.size, size)
    low_at, high_at = grid.argmin(axis=1), grid.argmax(axis=1)
    rows = np.arange(starts.size)
    low, high = grid[rows, low_at], grid[rows, high_at]
    low_first = low_at <= high_at
    first, second = np.where(low_first, low, high), np.where(low_first, high, low)
    ends = np.minimum(starts + size, n)
    mids = np.minimum(starts + size // 2, ends)
    left = np.empty(2 * starts.size, dtype=edges.dtype)
    left[0::2], left[1::2] = edges[starts], edges[mids]
    out = np.empty(2 * starts.size, dtype=values.dtype)
    out[0::2], out[1::2] = first, second
    return left, out


def decimate_steps(
    edges: np.ndarray, values: np.ndarray, x_range: tuple[float, float], width_px: float
) -> tuple[np.ndarray, np.ndarray]:
    """What to draw for the step curve (`edges`, `values`; `len(edges) == len(values) + 1`) in a plot `width_px` screen
    pixels wide showing `x_range`. Returns the arrays themselves when there are fewer than `MIN_BINS_PER_PIXEL` bins per
    pixel; otherwise a shorter step curve with the same first and last edge and the same lowest and highest value."""
    n = values.size
    width_px = max(1.0, float(width_px))
    if n < MIN_BINS_PER_PIXEL * width_px or edges.size != n + 1:
        return edges, values
    lo, hi = sorted((float(x_range[0]), float(x_range[1])))
    first = int(np.clip(np.searchsorted(edges, lo, side="right") - 1, 0, n))
    last = int(np.clip(np.searchsorted(edges, hi, side="left"), first, n))
    visible = max(1, last - first)
    inside = max(1, math.floor(visible / width_px))  # at most one pixel per block: its column still spans low .. high
    parts = []
    for start, stop, size in (
        (0, first, max(1, math.ceil(first / _OUTSIDE_BLOCKS))),
        (first, last, inside),
        (last, n, max(1, math.ceil((n - last) / _OUTSIDE_BLOCKS))),
    ):
        if stop > start:
            parts.append(_blocks(edges[start : stop + 1], values[start:stop], size))
    left = np.concatenate([p[0] for p in parts] + [edges[-1:]])
    return left, np.concatenate([p[1] for p in parts])
