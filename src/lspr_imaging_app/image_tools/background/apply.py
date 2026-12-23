"""Pure background-model application (cheap formula/lookup; the "apply" half
of the estimate/apply split discussed in sketch §7 "Background").

``estimate.py``'s ``flatten_background`` used to do
estimate *and* apply (subtract-then-recenter-then-clip) inline, in one call,
exactly as ported from the old app. This file now holds that "apply" half as
its own pure function, and ``flatten_background`` composes
``estimate_background_profile()``/``_background_baseline()`` (the estimate
half) with ``apply_background()`` (here) instead of inlining the arithmetic
itself. Verified byte-for-byte identical output before/after against the
inline version on synthetic data (plain, region-scoped, and binned+region
cases).

**Not a "fitted model" object, deliberately** — checked
``BackgroundModule``'s own docstring (`image_tools/background/module.py`)
first: unlike Chromatic's per-(cube, wavelength) affine models,
``flatten_background`` is invoked live, inline, per rendered frame, straight
from ``BackgroundSettings`` — there is no persisted background model
anywhere in the app for this stage to cache and reapply later. Building a
``BackgroundModel`` dataclass here would be speculative machinery for a
caller that doesn't exist yet, not something this split calls for. This
function instead takes an already-computed background array (whatever the
caller just got from ``estimate_background_profile``) and applies it — the
"model" is just that array plus the scalar baseline, passed straight
through, not stored.

No Qt import allowed in this file (CLAUDE.md testing rule).
"""

from __future__ import annotations

import numpy as np


def apply_background(image: np.ndarray, background: np.ndarray, baseline: float) -> np.ndarray:
    """Divide `image` by `background` and re-scale to the scalar `baseline`
    (the "typical white" level), clipping to the valid 16-bit range:
    ``image / background * baseline``.

    Illumination inhomogeneity is a *gain* (it multiplies the signal), so
    dividing recovers what a homogeneous illumination would have shown - for
    a dark sample as well as for the white substrate - which is what an
    absorbance (sample / reference) needs. Where the background is not
    positive there is no valid white level, so the result is NaN (never an
    invented number). The earlier ``image - background + baseline`` was
    removed: it is only right for an additive offset (that is the
    dark frame's job) and measured worse than no removal for a reference near
    the sample (`docs/background_method_study_2026-10-06.md`).

    `image` and `background` must already be the same shape — the caller is responsible for aligning
    them (e.g. estimate.py's region-scoped callers slice both to the same
    ROI region before calling this, to avoid ever materializing a full-image
    background array they don't need). All the expensive per-pixel work
    (the Gaussian-blur-based background estimate) happens before this is
    ever called; this is deliberately just the cheap formula.
    """
    return apply_background_values(image, background, baseline)


def apply_background_at(image: np.ndarray, background: np.ndarray, baseline: float, flat_index: np.ndarray) -> np.ndarray:
    """`apply_background` evaluated only at the pixels ``flat_index`` (row-major indices into ``image``): returns
    ``apply_background(image, background, baseline).reshape(-1)[flat_index]`` without computing the other pixels.
    The same formula (`apply_background_values`) on the picked pixels, so the values are bit-identical (pinned by a test).
    For analysis runs, which read only the ~30 % of a frame that lies inside ROIs."""
    return apply_background_values(image.reshape(-1)[flat_index], background.reshape(-1)[flat_index], baseline)


def apply_background_values(image: np.ndarray, background: np.ndarray, baseline: float) -> np.ndarray:
    """The one formula behind `apply_background` and `apply_background_at`, on arrays of the same shape (whole images, or
    the same pixels picked out of each): ``image / background * baseline`` in float32, NaN where the background is not
    positive, clipped to 0..65535. Every elementwise step is float32 in this order, whatever the arrays' layout."""
    image_f32 = image.astype(np.float32, copy=False)
    background_f32 = background.astype(np.float32, copy=False)
    flattened = np.full(image_f32.shape, np.nan, dtype=np.float32)
    np.divide(image_f32, background_f32, out=flattened, where=background_f32 > 0.0)
    flattened *= np.float32(baseline)
    return np.clip(flattened, 0.0, 65535.0, out=flattened)
