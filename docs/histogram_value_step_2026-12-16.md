# 12-bit data in 16-bit numbers: Histogram bins and the calculations (2026-12-16)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

The camera is 12-bit; its files hold the 12-bit number times 16, so every stored pixel value is a multiple of 16 (the
**camera value step**, already detected for the OME-Zarr export: `io/_zarr_export_worker.value_step`, maintainer decision
2026-10-20). The maintainer saw separated bars in the Histogram at small bin sizes and asked for the cause, a fix
(option 1 below, chosen) and a check of the calculations.

All numbers below are from simulated frames (values rounded onto 16, 490 DN of noise as measured on 04_Bulk in
`rotated_zarr_export_interpolation_2026-10-20.md`), not from a dataset. Scripts were throwaway.

## The Histogram (display)

Bins start at 0. A bin of width w holds w / 16 possible values:

| Bin width (DN) | Effect on a 12-bit frame |
|---|---|
| under 16 (1, 4, 8, 12) | **gaps**: 94 % / 75 % / 50 % / 25 % of the bins in the peak are empty |
| not a multiple of 16 (20, 24, 40, 100) | no gaps, a **regular ripple** (bins alternately hold one value more): worst bin 63 / 37 / 23 / 13 % off |
| multiple of 16 | smooth (a few %, the sampling noise) |

After rotation or chromatic correction (interpolated values) only width 1 still shows gaps; from 8 DN up it is smooth.

**Built (option 1):** `DatasetModule.value_step()` reads the stored integers of the dataset's middle image once (off the GUI
thread: the Histogram asks on its worker) and remembers the step. The Histogram keeps its bin width a multiple of it
(`compute.snap_bin_width`: nearest multiple, at least one step): a saved width is rounded when the dataset is known (that
first count is dropped, not drawn), a typed one when applied, and the arrows move in multiples. The settings dialog shows
"Camera step: 16 DN (12-bit camera)"; the field applies on Enter / focus out (a half-typed value would be rounded). A full
16-bit or float dataset has step 1: nothing changes. Tests: `CameraValueStepTest` in `test_lspri_rewrite_histogram_panel.py`.

## The calculations

Sweep over noise sigma in units of the step (400 pixels per ROI, 400 random true levels between two steps):

| sigma / step | mean: bias, extra noise | median: extra noise | 1.4826 x MAD (noise estimate) error |
|---|---|---|---|
| 0.5 | 0.01 DN, +18 % | +860 % | -78 % (often 0) |
| 1 | 0.01 DN, +5 % | +370 % | +48 % |
| 2 | 0.01 DN, +2 % | +150 % | -22 % |
| 4 | 0.01 DN, ~0 | +47 % | +8 % (worst -23 %) |
| 8 | 0.00 DN, ~0 | +12 % | -1 % (worst -10 %) |
| **30 (our data)** | **0.01 DN, ~0** | **+0.5 %** | **+0.2 % (worst -3 %)** |

- **Scan numbers are safe.** The reduction is the mean (`AreaRoiDetectionSettings.reduction_method = "mean"`, no control
  changes it); rounding onto the step adds no bias at any noise level and, at our noise, no measurable noise (4.6 DN RMS of
  rounding against 490 DN). Ratios, absorbance, fits and the Sensorgram inherit that. Median / trimmed mean exist in
  `analysis/reduction.py` but are not reachable from the app; at our noise they would also be fine.
- **Robust noise estimates (1.4826 x MAD)** are used for thresholds in the transient detection, feature map, ROI features,
  edge size, array finder, wand, position engine / tile: fine at our noise, **unreliable below ~8 steps (~130 DN)**, where
  the MAD can come out 0 or 20-80 % off. That would only happen on near-dark frames; none is known in practice. If dark or
  very low-light frames ever get these tools, measure their noise first.
- **Percentile thresholds** with `>`: the share above the threshold is off by 0.3 percentage points at our noise (pixels
  equal to the threshold value); harmless for the uses found.
- **Saturation**: a 12-bit camera's largest value is 4095 x 16 = **65520**, not 65535. Nothing in the code tests for 65535
  as saturation (only `background/apply.py` clips at 65535, harmless). A saturated pixel sits at 65520 on the Histogram.
- **Auto highlight range** (`compute.estimate_roi_intensity_range`): bins of ~128 DN over 0..65535 (a multiple of 16):
  same answer on 12-bit and continuous data.
- **Reference scoring ("Find reference", `processing/reference_selection.py`): the 12-bit step does not matter, but the
  score does not measure the spots.** Renamed 2026-12-16 from `bimodal_dip_contrast` to
  `background_to_darkest_peak_separation` (it never measured a dip; it measures how far the darkest peak lies below the
  background peak). Checked on 04_Bulk (raw TIFFs, cubes 0 / 78 / 156 / 235 / 313 x 26 wavelengths):
  - 12-bit: on real frames the bins are 195-253 DN wide; today's score minus a de-rounded one (values spread over their
    16 DN step) is -0.00004 on average, sd 0.0006. Step-aligned bins did not do better (sd 0.0012). The simulated
    2-3x scatter (narrow bins) does not occur here: no change needed for the step.
  - Every frame has three peaks: background (~47000-61000 DN), the particles (~23000-45000 DN, the middle peak) and a dark
    band along the bottom ~15 % of the rows (~700-3600 DN, 7-11 % of all pixels; 60-93 % of the bottom tenth of rows, ~0
    above). The function takes the **dark band** as the "darkest peak": the score is 0.94-0.99 at every wavelength and
    the winner wins by 0.0001-0.0009.
  - Scored against the middle peak instead (tallest peak below background and above the Auto range's debris ceiling,
    23 % of min..max), the score is the particles' extinction spectrum: 0.22 at 470 nm, ~0.53 at 580-590 nm, 0.21 at
    720 nm, picking 590 / 590 / 590 / 580 / 580 nm with margins 0.001-0.006. Today's picks: 600 / 600 / 590 / 570 / 570 nm
    (close by chance, for the wrong reason).
  - **Built (maintainer: "option 1", 2026-12-16): `spot_peak_separation`.** The spot peak is the tallest peak below the
    background and above `SPOT_FLOOR_FRACTION` (0.23) x the background level: the Auto range's debris ceiling, taken
    relative to the background so the score stays brightness-independent (the frame-relative ceiling used in the first
    measurement would drop the spots of a frame without a dark band, where the spots are the darkest pixels). Before /
    after on 9 cubes (0, 39, ..., 313) x 26 wavelengths: before 600 / 570 / 600 / 600 / 590 / 600 / 570 / 580 / 570 nm,
    scores 0.94-0.99 for every wavelength, margins 0.0000-0.0009; after 590 nm for cubes 0-196 and 580 nm for 235-313,
    scores 0.21-0.54, margins 0.0008-0.0064; every frame found a spot peak. Consequence: the frames that use the reference
    frame (chromatic correction, Find array, auto transforms) follow the new choice; a reference already set in a session
    is not changed. Spots darker than 23 % of the background would score 0 (none on 04_Bulk; darkest spot peak ~40 %).
    Not done: leaving out the Ignore-mask pixels (option 2), the 0 nm dark frame (option 3).
- **For the dark-current design** (`dark_frame_wavelength_zero_policy.md`): whether the camera rounds or truncates to 12
  bits is unknown. Truncation would add a constant -8 DN to every pixel (about 130 ppm on a 15000 / 20000 ratio); a dark
  frame taken with the same camera contains the same offset, so subtracting it would remove it too.
