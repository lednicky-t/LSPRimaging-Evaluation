# LbL fit: can it be faster? (2026-12-31)

> **Status: open.** C built 2026-12-31 (maintainer's choice; unseen in the app); B and A not built. All open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## What it costs now

- In the app (logs `lbl_fit.run` / `lbl_fit.done`): 8.6 - 10.4 s for 1,710 - 1,996 ROIs; once 74 s (the helper process was busy or the CPU contended).
- Bench, the 12-24 LbL export (`Desktop\Peter\template_shift\LbL_roi_table_steps_2026-12-24_145216.csv`, water step after PSS per cycle, default
  options): 9.0 - 11.3 s for the 1,710 ROIs that reach the solver, **~5.3 ms per fitted ROI** (the earlier "2.6 ms per ROI" counted the reference rows
  too, which return at once). Windows: median 18 points, max 26.
- Where: `curve_fit` -> `least_squares(trf)` overhead, ~6.7 iterations per ROI; a third of it is the numeric Jacobian (`approx_derivative`). The model
  itself costs nothing. The batches run one after the other in the one helper process (`TracePool.run_batches`): one core.

## Options (measured, scratchpad scripts `lbl_bench_*.py`)

| | change | time, 1,710 ROIs | numbers vs now |
|---|---|---|---|
| now | | 9.0 - 11.3 s | |
| **B** | `curve_fit(..., jac=analytic)`; one argument | 7.3 s (1.5x) | max relative 1.2e-7 (S0_u), chi2 1e-12: the solver's tolerance |
| **C** | variable projection, all ROIs at once in numpy | 0.6 s (grid 60) - 1.3 s (grid 200), 9 - 19x | the same minimum in every ROI (chi2 within 4e-10, never higher or lower); S0, S0_u, A, tau max relative 1e-5, median 2e-8 |
| A | the batches in several processes | not measured; ~3x at best on 4 cores | identical |

**C, how.** For a fixed tau the model `B + A (1 - exp(-n / tau))` is linear in B and A: weighted linear least squares gives them in closed form (A clamped to
its limits, B then optimal for that A). So only tau is searched: chi2(tau) on a log grid over `tau_min .. tau_max` for every ROI at once, the best grid
point refined by golden-section search (60 steps), the two limits tried too. The covariance comes from the analytic Jacobian at the minimum, by the same
SVD recipe `curve_fit` uses (it uses a numeric Jacobian, hence the 1e-7 differences of B). A global search over tau, so a second minimum cannot trap it
(trf is local; on this data both agree everywhere). The 1e-5 differences are where chi2 is flat; they are 1,000x below S0's own uncertainty (a few %).

**What C changes besides speed:** a new solver (~80 lines) instead of scipy's; "the fit did not converge" would no longer occur (the search always ends);
a numeric change, so it needs the maintainer's yes, a test pinning it to `curve_fit` on real-shaped data, and this comparison kept. With ~1 s per run,
changing a Fitting option in the LbL window would refit every ROI in about a second instead of ten.

## Built: C (2026-12-31)

`analysis/lbl_fit.py`: `fit_many` solves the ROIs together (`_points` -> `_solve` -> `_finish`, chunks of 256), `fit_lbl` is `fit_many` of one ROI: one
solver path. Grid 64, 48 golden steps. Each ROI is padded to its own series length, so a ROI's numbers are bit-for-bit the same alone, in any batch of
the app's 250, or all together (checked on the 3,754 real rows and pinned by `test_the_same_bits_whatever_the_batches`). `tau_max` must now be finite
(`LblFitOptions.problem`). scipy is no longer used by the fit.

Before / after on the 12-24 session, all 1,710 fitted ROIs, the old `curve_fit` code from git as reference (scratchpad `lbl_compare_new_old.py`):

| options | time new / old | fitted, window, flags | S0 max relative (median) | chi2 |
|---|---|---|---|---|
| defaults | 1.2 / 14.0 s (11x) | all the same | 9.6e-6 (1.5e-8) | the same (4e-10) |
| end rule "all" | 2.1 / 17.9 s (8x) | all the same | 2.6e-4 (6.8e-6) | lower in 231 ROIs, never higher |
| unweighted | 1.3 / 12.5 s (10x) | all the same | 7.9e-6 (1.4e-8) | (none) |
| tau max 3 | 1.2 / 12.3 s (10x) | all the same | 4.0e-6 (1.2e-9) | the same |

With "all", curve_fit stopped early on long, flat windows (its chi2 higher by at most 1.8e-8 relative); there the largest changes are S0 by 0.00045 of its
own uncertainty and B by 0.00016 nm (0.4 % of that ROI's SEM; B ~1.7 nm, hence the 2.6 % relative). Every other number within 2.6e-4 relative.
Test against `curve_fit` on seven synthetic shapes (`test_agrees_with_curve_fit_and_never_has_a_higher_chi2`, rel 5e-4, chi2 never higher).
