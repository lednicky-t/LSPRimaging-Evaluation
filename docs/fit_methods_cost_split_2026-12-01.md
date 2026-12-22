# Every Sensorgram fit method, timed and split into stages (2026-12-01)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Real scan: bench copy of the LbL session (`bench_copy/05_LbL_.../sessions/2026-11-20_174644/analysis/scan.h5`, read-only), 160 ROIs x 2655 cubes x 26 wavelengths, absorbance, app default metric settings (centroid, top-fraction 0.2 range, no fit window). **One process**, `traces_from_inputs` (the helper's work without the pool), cProfile on. Script: session scratchpad `bench_all_fits.py` (not in the repo). Template already with the blocked grid search (`scan_check_and_fit_speed_2026-11-26.md` section 5).

| method | total s | own solver | Gaussian solver (shared) | curve sampling + centroid (shared) | data prep (shared) |
|---|---|---|---|---|---|
| none / centroid | 0.6 | 0.1 | - | - | 0.4 |
| polynomial 3 / centroid | 1.6 | 0.6 | - | 0.6 | 0.3 |
| polynomial 8 / centroid | 1.9 | 0.9 | - | 0.6 | 0.3 |
| polynomial 3 / maximum | 0.9 | 0.6 | - | - | 0.3 |
| Gaussian / centroid | 8.4 | - | 5.3 | 2.5 | 0.3 |
| Gaussian / maximum | 5.9 | - | 5.3 | - | 0.3 |
| Voigt / centroid | 15.6 | 4.8 + 0.4 (1 cube per-cube fallback) | 5.1 (first guess) | 4.7 | 0.3 |
| Voigt / maximum | 10.9 | 4.8 + 0.4 | 5.1 | - | 0.3 |
| template | 5.2 | 3.5 (grid search + spline) | - | - | 0.5 |
| response | 1.2 | 1.2 (all ROIs at once) | - | - | (inside) |

The app runs these in 4 helper processes: wall time about a third to a half of the column "total", plus ~1 s of pool transport per run (`scan_check_and_fit_speed_2026-11-26.md`, "Time outside the fits").

## What is shared

1. **The Gaussian solver** (`gaussian_fit.solve_gaussian`, Newton on centre + width): all of Gaussian, and Voigt's first guess. Inside: `_reduced_terms` 3.0 s, `_linear_part` 1.5 s, `_bell_at` 0.9 s, einsum 0.7 s. Known exact gain: the accepted trial's bell and linear part are computed again at the next iteration (~15 %).
2. **Curve sampling for the ranged centroid** (400-point curve, then `metric_range.range_centroid`): 0.6 s polynomial, 2.5 s Gaussian, 4.7 s Voigt. Only the samples above the top-fraction level count; the rest get weight 0.
3. **Pool transport**: each run pickles and sends ~192 MB of scan arrays to the helpers again, whatever the method (~0.5-1 s per run).
4. **Data prep** (formula values, sorting, grouping by usable wavelengths): ~0.3 s, not worth work.

## Finding: the Gaussian centroid is the Gaussian centre

Gaussian centroid minus Gaussian maximum on this scan: median 0.0000 nm, 99th percentile of |diff| 0.0004 nm, max 2.0 nm (rare cubes where the fit window cuts the peak), trace noise 0.13 nm. A Gaussian is symmetric, so the centroid of any slice above a level is its centre; the sampled version differs only by the 400-point trapezoid error. The 2.5 s of sampling therefore buys nothing for the Gaussian except in the clipped cubes. (Voigt: centroid - maximum = 6.7 nm, polynomial: -10.2 nm: asymmetric in nm, the sampling matters there.)

## Not shared

- **Voigt's own iterations** (`voigt_fit._terms` 3.7 s: the `wofz` gradient): Dawson function for gamma = 0 rows (rounding-level change).
- **Template grid search** (3.2 s): a coarse-then-fine search would cut most of it but can pick another minimum when SSE has two; needs a decision.
- Polynomial, none, response: under 2 s, nothing to gain.

## What was built the same day, and what was measured (maintainer: "do all of those")

Real scan, one process, saved baseline vs final (`bench_all_fits.py`; run-to-run noise on this laptop is about +-20 %: the unchanged polynomial fit read 1.55 s and 1.86 s). Differences are of the saved traces, all 160 ROIs x 2655 cubes, gaps identical everywhere.

| item | built | result |
|---|---|---|
| S1 reuse the accepted step's terms in the Gaussian solver | **reverted** | 7 % faster, but not bit-identical to the one-at-a-time fit (`einsum` sums depend on array alignment), which `test_batched_spectra_equal_one_at_a_time` pins. Not worth it. |
| S2a sampling and centroid in cache-sized blocks (`trace_fit._blocked_range_centroid`) | yes | same numbers (pinned by a test); Voigt centroid sampling 4.7 s -> ~2 s |
| S2b Gaussian ranged centroid = fitted centre where the bell is well inside the curve (`metric_range.gaussian_centre_applies`, shared by the batch and the one-spectrum routes) | yes, `metric_range.GAUSSIAN_CENTRE_SHORTCUT` switches it off | Gaussian centroid 8.4 s -> 5.3-5.6 s; values move by max 4.4e-4 nm (p99 3.7e-4) of 0.13 nm noise. Cut bells are still sampled. |
| V1 real arithmetic for Voigt rows with gamma = 0 (`voigt_fit._derivatives_zero_gamma`) | yes, `_REAL_ARITHMETIC_AT_ZERO_GAMMA` | 2.4x faster per call, but only ~0-12 % of a whole Voigt run (maximum 10.9 -> 9.6-11 s); values move by max 6.5e-8 nm |
| V2 looser Gaussian first guess for Voigt | **not built** | tolerance sweep on 40 ROIs: 2.61 s -> 2.4 s at best (noise), results move up to 5e-6 nm. The first guess is cheap already. |
| T1 template grid search coarse (2 nm) then fine (`template_shift._grid_minimum`) | yes, `_COARSE_TO_FINE` | 24.8 -> 16 ms per ROI; 160 ROIs 5.2 s -> 3.4-4.5 s; shifts equal the full grid on all 424 800 cubes (max 4e-11 nm). Shifts of 45 nm or more (flat valley) may pick the other end of it. |
| S3 ROI inputs in shared memory (`trace_pool.SharedInputs`) | yes | real pool, 160 ROIs: run with almost no work 1.2 s -> 0.55 s; polynomial 2.4-2.7 s -> 1.7-1.9 s. Copies ~190 MB once per scan (first run +0.2 s), later runs send descriptors only; released on a new scan, after 2 min idle, at shutdown; over 1 GB or on an OS error it pickles as before. Log fields: `shared`, `shared_mb`, `shared_held_mb`, `shared_ms`. |
| S4 one BLAS thread per helper | **not built** | 4 concurrent processes: Voigt 4.7 -> 3.2 s, template 0.68 -> 0.63 s, but Gaussian 1.40 -> 1.55 s and polynomial 0.35 -> 0.43 s. The helpers are shared by all methods, so a global setting trades one for the others. |

Not touched: the Gaussian solver itself (5 s of every Gaussian and Voigt fit is still `_reduced_terms` / `_linear_part` / `_bell_at`, bound by numpy call overhead), Voigt's gradient (`wofz` for the 0.4 % Lorentzian rows). `trace_disk_cache` invalidates old trace copies by itself (every changed fit module is in `_FIT_MODULES`). Tests: 6212 LSPRi tests pass; new ones in the metric_range, voigt_fit, trace_fit, template_shift and trace_pool test files.
