# `ImageAnalysisGUI_V24.m` compared with LSPRi Evaluation (2026-12-03)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Source: `C:\Users\Admin\Desktop\Data_PyTest\Images_Tomas\Matlab\ImageAnalysisGUI_V24.m` (outside the repository). No app code changed.

## Same or already covered

| Script | Here |
|---|---|
| `A = log10(Iref / Iarea)`, disc + ring (1.25 R to 1.55 R) | same formula; ROI with rim |
| Polynomial maximum, centroid over the whole curve | `query.metric_from_fit` |
| Range 2 - Range 1, `sqrt(var1+var2)`, `sqrt(var1/N1+var2/N2)` | `step_table.compare_values`, same formulas |
| Drift: line through two range means | `baseline_drift.py` anchors (`linear` fits every anchor cube; `pchip` with two anchors is the line through the means, flat outside) |
| moving / sgolay / rlowess ... | moving average, Savitzky-Golay, Hampel, running median (no LOWESS) |
| Identify All (Hough circles, 9 rows, 135 areas hard-coded) | Find* array finder |

## Test on the example run's spectra

`EvaluationResults.csv` of the same folder: 1161 cubes x 165 ROI pairs x 15 wavelengths (the other software's ROIs). Two events: cubes 20-75 -> 100-185 (up) and
480-600 -> 680-1000 (down). Noise per ROI: SD of `t_i - (t_{i-1}+t_{i+1})/2` times `sqrt(2/3)`, pooled over both stretches. Median over ROIs. The script's fits were
re-implemented in numpy (its poly5 maximum agrees with ours to 0.030 nm, its 4601-point grid).

| Method | up: shift nm / SNR | down: shift nm / SNR |
|---|---|---|
| template shift | 2.00 / 38.9 | -1.68 / 27.3 |
| default: poly3, centroid of top 20 % | 2.10 / 37.9 | -1.58 / 26.3 |
| script: poly5 centroid, whole curve | 1.59 / 39.8 | -1.09 / 24.4 |
| script: poly5 maximum (its default) | 2.04 / 30.0 | -1.79 / 21.6 |
| script: poly5 left inflection | 0.95 / 18.8 | -0.90 / 14.7 |

Left inflection by degree 4 / 5 / 6: step-up shift 1.02 / 0.95 / 1.58 nm, median position 497 / 493 / 513 nm, SNR 14.5 / 18.8 / 14.3. **Not adopted.**

## Image motion in the example frames

`image_motion.frame_shifts` on the raw frames present (cubes 0-32, about 105 s), LEDs 5, 6, 9: steady drift of 0.5-0.65 px (mostly y), jitter 0.014-0.028 px.
The app's flag is 0.1 px per step. Quadrants of LED 6 end at different shifts (y 0.42 to 0.94 px), so it may not be purely rigid. The effect on absorbance was **not**
measured, and the rest of the run is not in the folder.

The script follows spots by template matching per spot, wavelength and cube, in whole pixels. If motion following is wanted here, a sub-pixel shift per cube from the
existing phase correlation is the better design; it changes stored numbers, so it needs approval and a before/after comparison.

## Candidates (none built)

1. Histogram of the per-ROI step differences: not wanted as a dedicated plot (maintainer, 2026-12-03); instead a general column plot, `roi_table_column_plot_proposal_2026-12-03.md`.
2. Motion following, after the image-motion check on the whole run.
3. LED wavelengths: the script holds two more lists (active and commented "CENTROID", about 11 nm apart; the active one differs from the CSV by up to 21 nm). If measured
   LED spectra exist, they could go in through the spectral correction import. The CSV stays the source (decision 2026-12-03).

## Weak points of the script

- *Compensate Drift* then *Calc Params* on the same two ranges gives zero difference by construction.
- Dust mask: the darkest 1.5 % of each patch is always removed, dust or not; in a dark spot these are mostly spot pixels. Adaptive mode picks them anew every image. (Reasoning from the code, not measured.)
- Sum of sines: pchip-interpolates to about ten times the points first; `sin5` has 15 parameters for 16 measured points, `sin8` 24.
- Time axis 3.2 s per cube is hard-coded, used for centroid / inflection only.
- The SE of a difference treats cubes as independent (ours too, said in `compare_values`).
