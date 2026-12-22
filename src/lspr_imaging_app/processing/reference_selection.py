"""How well the spots stand out from the background in one frame: the score "Find reference" uses to pick the reference
wavelength (`spot_peak_separation`; the choice itself is in `selection/reference_scoring.py`). Pure numpy / scipy.
"""

from __future__ import annotations

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.signal import find_peaks


# Peaks darker than this share of the background peak's level are not spots but unlit pixels or debris (a dark band, dust,
# camera offset): the Auto highlight range's debris ceiling (`panels/histogram/compute.estimate_roi_intensity_range`,
# 23 % of full scale), taken here relative to the background so the score stays independent of how bright a wavelength is.
SPOT_FLOOR_FRACTION = 0.23


def spot_peak_separation(image: np.ndarray, *, bins: int = 256, spot_floor_fraction: float = SPOT_FLOOR_FRACTION) -> float:
    """How far the spot peak lies below the background peak, as a fraction of the background level (0..1): the spots'
    contrast, independent of how bright the wavelength is overall. "Find reference" picks the wavelength where it is
    largest (`selection/reference_scoring.py`).

    Smoothed histogram, 256 bins over the frame's own min..max. The background peak is the tallest peak; the spot peak is
    the tallest other peak below it and above ``spot_floor_fraction`` x the background level (a darker population is
    unlit pixels or debris, not spots). Returns 0.0 when there is no such peak (a blank or one-population frame).

    History (2026-12-16, maintainer's choice; `docs/histogram_value_step_2026-12-16.md`): until then this was the stable
    app's `bimodal_dip_contrast` (briefly renamed `background_to_darkest_peak_separation`), which took the **darkest** peak
    of any kind. On 04_Bulk (5 cubes x 26 wavelengths) that was a dark band along the bottom ~15 % of the rows
    (~700-3600 DN against ~47000-61000), not the particles: the score was ~0.97 at every wavelength and the winner won by
    0.0001-0.0009. Scored on the spot peak it is the particles' extinction spectrum (0.22 at 470 nm, ~0.53 at 580-590 nm,
    0.21 at 720 nm).
    """
    finite = image[np.isfinite(image)]
    if finite.size == 0:
        return 0.0
    lo, hi = float(finite.min()), float(finite.max())
    if hi <= lo:
        return 0.0
    histogram, edges = np.histogram(finite, bins=bins, range=(lo, hi))
    smoothed = gaussian_filter1d(histogram.astype(np.float64), sigma=max(1.0, bins / 100.0))
    # find_peaks requires both neighbors, so a population pinned to the very
    # first/last bin (e.g. sensor-clipped spot values) would never register as
    # a peak; pad with a zero count on each side so edge bins can still win.
    padded = np.concatenate(([0.0], smoothed, [0.0]))
    peak_indices, _ = find_peaks(padded, prominence=smoothed.max() * 0.01)
    if peak_indices.size == 0:
        return 0.0
    peak_indices = peak_indices - 1
    centers = 0.5 * (edges[:-1] + edges[1:])
    background_index = int(peak_indices[np.argmax(smoothed[peak_indices])])
    background_value = float(centers[background_index])
    if background_value <= 0:
        return 0.0
    floor = spot_floor_fraction * background_value
    spots = [int(i) for i in peak_indices if floor < centers[i] < background_value]
    if not spots:
        return 0.0
    spot_value = float(centers[max(spots, key=lambda i: smoothed[i])])
    return (background_value - spot_value) / background_value
