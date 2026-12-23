# Why the LbL OME-Zarr scan took 23.5 min, and a faster background flatten (2026-12-23)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## The question

The analysis scan of `LbL/Ome-zar/images_1300x769_2921x27_c88FZ_u16.ome.zarr` (session `2026-12-18_220537`) took long. Was it the rotation?

## What the log says (scan of 2026-12-19 00:16, `lspri-20261219-001347-23708.jsonl`)

- 1,944 ROIs x 2,921 cubes x 26 wavelengths = 75,946 frames in 1,407 s (54 frames/s), 4 workers (manual), every cube stale (ROIs had changed).
- **No rotation**: 0 deg in the session and in the export (`derived_from.json`: crop only, lossless). Session settings: flip H + V on, chromatic correction on, background flatten on (divide, sigma 48, bin 8).
- Per cube (`analysis.scan_cube`, medians): prepare 0.88 s, reduce 0.76 s, read 0.66 s (read-ahead hides almost all of it: read_wait 0.05 s). Speed flat over the whole run (no slowdown, no memory pressure).
- `partial_frames=0` for every cube: chunk reads are off whenever background flatten is on or any rotation / flip / crop is set (`analysis/scan.py`, `_chunk_reads`), so every frame is read and prepared whole.
- Chromatic correction moves the ROIs (affine), not the pixels: no resampling cost.

So the time is **background flatten (prepare, ~11 min wall)** plus **the ROI means of 1,944 ROIs (reduce, ~9.5 min)**. Flips alone cost 0.4 ms per frame.

## Profile of `flatten_background_at` (one 769 x 1300 frame)

No single hotspot, ~20 ms (synthetic) / ~10 ms (real frame) on one process, ~26-29 ms each with 4 processes at once (memory bandwidth; matches the scan's 34 ms per frame). Steps: float32 copy 2.5, exclusion with `isfinite` 1.3, `np.where` masked copy 3.0, INTER_AREA downsample 3.8, blur 0.3, upsample to the full frame 2.4, apply at 30 % of pixels 6.1 (ms, synthetic).

## What was changed (bit-identical)

`image_tools/background/estimate.py`, `apply.py`:

- `_combined_exclusion_mask` skips the "no value" (`isfinite`) check for an integer image (no NaN possible) and returns the ROI part itself when there is nothing per frame to add.
- `flatten_background_at`: for a non-float32 frame its float32 copy is its own, so the ROI pixels are picked out first and then the excluded pixels are zeroed in place: that copy is the estimate's masked image (no second whole-frame copy). A float32 frame (rotation output) is the caller's and takes the old route. With no valid pixel at all the old route is taken too (the median fallback reads the real values).
- `apply_background_values`: the one formula behind `apply_background` / `apply_background_at`; clip in place.

Checks: 928 outputs (8 real LbL frames x plain / flips / rotation 1.3 deg / crop x dilation 0 / 3 x ignore mask on / off x every entry point) bit-identical before and after; `tests/unit/test_lspri_background_flatten_at_identity.py` pins the routes. No stored number changes, so no `BACKGROUND_METHOD_VERSION` bump and no rescan.

Measured (interleaved old / new, real frame, flipped view): 12.3 -> 10.9 ms on one process (11 %), 28.8 -> 24.5 ms each with 4 processes (15 %). On the 75,946-frame scan: about 1.4 min of 23.5.

## Not done (would change numbers)

One background estimate per wavelength reused across cubes would remove most of the prepare stage and, with flips / crop baked into the export, allow chunk reads again. It assumes the illumination does not drift during the run: a science decision, needs a before/after comparison on the LbL data first.
