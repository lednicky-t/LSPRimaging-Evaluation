# How much does image movement change ROI signals? (2026-12-06)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Question: are the motion-check limits (`analysis/motion_summary.py:20-22`: jitter 0.05 px, drift 0.1 px, jump 0.2 px) justified by their effect on
the signals? Until this measurement they had no measured basis. **No limit has been changed yet.**

## Method

- Data: the bulk sensitivity run with the LbL pump plan (`04_Bulk_sensitivity_pumpplan_0-70percent_to_LbL_with_water_v1_LED_V2`), raw TIFF frames, read only.
- Movement emulated by shifting the image content (cubic spline) under fixed masks, in +x, -x, +y, -y.
- 125 spots, diameter about 41 px; sample circle 36 px, reference ring 51-63 px.
- Chromatic correction: one affine per wavelength fitted from the spot centres (correction up to 6.0 px, 0.12 px rms left over). Not the session's own fit.
- Masks, mean reduction, absorbance and peak metric (polynomial order 3, centroid of the top 20 %): the app's functions with default settings.
- Noise: successive cube differences / sqrt(2) in two water windows (cubes 12-33 and 283-306).
- Script (session scratch folder, not kept in the repo): `shift_sensitivity_cc.py`.

## Result (median over ROIs and directions, signal cubes 18 and 30)

| Shift | rms absorbance change | peak change | peak change, 41 px sample circle (one cube) |
|---|---|---|---|
| 0.05 px | 2.6e-5 | 4 pm | 5 pm |
| 0.1 px | 5.1e-5 | 8 pm | 10 pm |
| 0.2 px | 1.05e-4 | 18 pm | 20 pm |
| 0.5 px | 3.1e-4 | 49 pm | 66 pm |
| 1 px | 8.9e-4 | 142 pm | 218 pm |
| 2 px | 3.6e-3 | 383 pm | 646 pm |
| 5 px | 2.5e-2 | 348 pm | 936 pm |
| 10 px | 8.6e-2 | 512 pm | 1106 pm |

- Noise: absorbance 3.2e-4 to 5.8e-4; peak 35-57 pm. Water -> 10 % ethylene glycol: peak +1175 pm.
- Error reaches a third of the noise at 0.14-0.22 px (peak) and 0.21-0.34 px (absorbance); the whole noise at 0.37-0.55 px and 0.52-0.75 px.
- **Without chromatic correction** (fixed masks at every wavelength) 0.1 px already changes the peak by 48 pm: spots then sit up to about 6 px apart
  between wavelengths, so many circles cross a spot edge.
- The sample circle size hardly matters below 0.3 px; above 0.5 px the circle without margin is 1.5-2.5 times more sensitive in peak position.

## Decision (applied 2026-12-06, maintainer approved)

Drift 0.2 px (was 0.1), jitter 0.1 px (was 0.05), jump unchanged at 0.2 px. In `analysis/motion_summary.py`. Recordings without a chromatic
correction are ~6x more sensitive, so 0.2 px is not safe for them. The 41 px-circle column (5 / 10 / 20 pm at 0.05 / 0.1 / 0.2 px) shows a ROI
filling its spot reaches the same 20 pm at 0.2 px.

## Limits of this result

- Shifting the whole image also shifts illumination and dust; real stage movement may differ slightly.
- Linear instead of cubic interpolation gave 20-70 % larger changes at 0.1-0.5 px: read the pixel thresholds as good to a factor of about 1.5.
- One run, one geometry, one noise level. Rotation and focus changes were not tested.

## Follow-up: signal against ROI position, -10..+10 px (same day)

Question: is there a best position that could align a ROI? Script (session scratch folder): `position_landscape.py`. Whole-pixel offsets, same 125
spots and chromatic correction, ring 51-63 px. Read with `roi_tuning_objective_vs_blob_2026-11-30.md`, which reached the same conclusion on the LbL session.

* **Peak height** (top of the order-3 polynomial): one maximum near the spot centre, falling in every direction (median). Relative to the centre at
  1 / 2 / 4 / 10 px: 41 px circle (= spot) 0.99 / 0.96 / 0.89 / 0.57; 36 px 0.995 / 0.98 / 0.92 / 0.59; 30 px 0.999 / 0.99 / 0.98 / 0.67.
* **Peak position**: not monotone (0-2 % of ROIs go one way from -4 to +4 px). Median change with the 36 px circle about -0.5 nm at +-2..3 px, back
  near 0 at +-10 px; large differences between ROIs. Not an alignment signal.
* **Centre estimates**, repeatability (cube 18 vs 30 / vs 295, rms about the common drift) and scatter from an edge fit of the image:

| Estimator | repeatability, px | scatter from edge fit, px |
|---|---|---|
| height maximum, 41 px circle | 0.008 / 0.019 | 0.09 |
| height maximum, 36 px circle | 0.021 / 0.042 | 0.37 (common offset -0.4, -0.3) |
| height maximum, 30 px circle | 0.18 / 0.21 | 1.1 (flat top: unusable) |
| midway between 90 % flanks, 36 px | 0.010 / 0.017 | 0.23 |
| edge fit of the image, 560-610 nm | 0.010 / 0.022 | (itself) |

Reading: align from the image's edges; the height maximum adds nothing and works only with a circle close to the spot's size. Nothing built.

## Follow-up: placement methods and circle size compared on signals (same day)

Script (session scratch folder): `compare_placement.py`. Same run; 124 spots every method found; chromatic correction as above; ring 51-63 px;
metric defaults. FWHM: `fit_window.half_max_width` on the 3-point-smoothed mean water spectrum. S: unweighted line through water + 10..70 % ethylene
glycol step means (12 cubes each). Noise: successive differences in two water windows. "Edge fit", "height maximum" and "flank midpoint" are
prototypes, not in the app. No method in the app adjusts ROI position or size from peak properties.

| Placement (36 px circle unless said) | time, all spots | distance from edge fit, median / 90 % | S nm/RIU | noise pm | 3 sigma/S RIU |
|---|---|---|---|---|---|
| edge fit (prototype) | 0.67 s | 0 | 101.9 | 47.9 | 1.43e-3 |
| height maximum (prototype) | 8.5 s | 0.64 / 1.20 px | 101.0 | 47.5 | 1.44e-3 |
| 90 % flank midpoint (prototype) | 8.5 s | 0.34 / 0.71 | 101.2 | 47.2 | 1.43e-3 |
| Find*, 36 px seed (three different seeds) | 0.3 s | 1.0-1.16 / 1.2-1.33 | 100.8-101.3 | 47.9-48.1 | 1.44e-3 |
| Find*, 41 px seed | 0.3 s | 0.57 / 0.77 | 100.7 | 47.6 | 1.43e-3 |
| Find*, no seed (sizes 33.7 uniform / 30-37 individual) | 1.7 s | 0.26 / 0.53 | 102.8 / 101.4 | 49.6 / 46.9 | 1.47e-3 / 1.43e-3 |

| Circle at edge-fit centres | height A | peak nm | FWHM nm | noise pm | FOM 1/RIU | 3 sigma/S RIU |
|---|---|---|---|---|---|---|
| 24 px | 0.278 | 594.6 | 108.2 | 58 | 0.98 | 1.73e-3 |
| 28 | 0.277 | 594.6 | 108.2 | 55 | 0.97 | 1.56e-3 |
| 32 | 0.274 | 594.6 | 108.4 | 52 | 0.96 | 1.51e-3 |
| 36 | 0.270 | 594.1 | 108.8 | 48 | 0.94 | 1.43e-3 |
| 38 | 0.263 | 593.2 | 108.9 | 47 | 0.95 | 1.40e-3 |
| 40 | 0.250 | 592.6 | 109.5 | 48 | 0.98 | 1.37e-3 |
| 42 | 0.229 | 593.3 | 110.5 | 51 | 0.94 | 1.48e-3 |
| 44 | 0.206 | 594.2 | 111.6 | 54 | 0.93 | 1.59e-3 |
| 48 | 0.167 | 594.6 | 112.8 | 62 | 0.94 | 1.78e-3 |

Displacing the edge-fit centres by 1 / 2 / 4 px: height -0.8 / -2.5 / -9 %; 3 sigma/S -1.5 / -1 / +10 % (paired medians).

Reading: a static placement error of about 1 px changes S, noise, FOM and the detection limit by about 3 % or less (S and FOM +2.9 %, noise +1.3 %); circle size matters more
(best 36-40 px for a 41 px spot). Maximising peak height would choose the smallest circle, which is the noisiest. The retired signal-based position
tuning was not rerun (see `roi_tuning_objective_vs_blob_2026-11-30.md`). Find*'s offset with a seed smaller than the spot matches that record; here it
has no measurable cost in the signals. Motion during a run is a different matter (first sections): it changes the values between steps.
