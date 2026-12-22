# Gaussian solver: where the time goes, what was changed, and a compiled version (2026-12-01)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Real scan (bench copy), `gaussian_fit.solve_gaussian`; prototypes were scratch files (not in the repo).

## Where the time goes

- Batches of 2000 spectra are already at the optimum (0.0120 ms per spectrum; 250 -> 0.0167, 8000 -> 0.0194): cache blocking (which helped the template) does not help here.
- A batch of 2000 needs **6 passes in which every spectrum is active**, then 2 stragglers. A pass costs `_reduced_terms` 2.9 ms + the trial point 0.7 ms. `_reduced_terms` is ~80 % of the solver: ~56 ns per spectrum point, ~45 passes over the array and 12 `einsum` calls. The solver is bound by memory traffic over many small temporaries, not by call overhead or the number of passes.

## Built (maintainer's yes, 2026-12-01)

| change | effect |
|---|---|
| one `dx*dx` for the bell and the derivatives | same bits |
| the data centred once per solve instead of at every pass (`_linear_part(..., centred)`) | same bits |
| the three residual-curvature sums through moments of `rb` against `dx`, `dx^2`, `dx^3`, `dx^4` (5 `einsum`s instead of ~10 passes + 3 `einsum`s) | Newton curvature changes by <= 1e-12 relative; **17-21 % faster** on 63 720 real spectra (0.90 -> 0.75 s, 0.91 -> 0.72 s). 18 % of the spectra stop at another point within the solver's tolerance: centre <= 8e-8 nm, sigma <= 5.7e-7 nm (stop-point noise: any rounding change causes it) |
| `y` made C-contiguous once at the top of `solve_gaussian` | see below |

**Found on the way: a layout trap.** numpy sums a non-contiguous array (`y[:, order]`, which is what the Voigt first guess passes) in a different order than a contiguous one: the same numbers gave different last bits. The old solver was immune only because it copied `y[active]` into a contiguous array at every pass. Precomputing the centring on the caller's array broke "alone equals batched" (`test_batched_spectra_equal_one_at_a_time`, `test_a_spectrum_gives_the_same_result_alone_and_in_a_batch`); making `y` contiguous first fixes it for every caller (test `test_a_spectrum_gives_the_same_bits_alone_in_a_batch_and_from_a_non_contiguous_array`). Elementwise operations, `einsum`, `sum` and `mean` were checked and do not depend on row count or alignment.

**A behaviour note.** The ill-posed test input (an exact parabola over 9 points) used to make the solver give up (width over 100 spans, scipy takes over). It now stops first, at a bell 77 spans wide with the centre at 581.30000324 for a true vertex of 581.3. Same centre; the test now states that instead of which side of the threshold rounding lands on.

Rejected: reusing the accepted trial's terms (7 %, and unsafe with the layout trap), all inner products as moments with one batched `matmul` (slower: numpy's batched small matmul is slow; and less accurate: 4.4e-7 relative, raw moments cancel).

## The compiled version (numba): built, optional (maintainer's yes, same day)

`analysis/gaussian_compiled.py` is the Newton / Levenberg-Marquardt loop of the numpy solver ported to numba, spectrum by spectrum in plain loops (same algorithm, constants and stopping rules; no fastmath; point samples only). numba 0.68.1 has a native cp314 Windows wheel and runs with numpy 2.4.6 (it needs numpy < 2.6, llvmlite 0.50); declared in `pyproject.toml` as `numba>=0.68,<0.69` (pre-1.0: next minor).

**Where it runs.** Only in the Sensorgram's helper processes (`trace_pool._init_worker` -> `gaussian_fit.use_compiled_solver()`, switch `trace_pool.COMPILED_SOLVER_IN_HELPERS`). Never in the window's process: the first compile on a machine is ~5 s of Python-heavy work that would take the interpreter lock from the window; later starts load numba's on-disk cache (0.25 s) and importing numba costs 0.5-0.7 s per process, paid while the pool starts (pool ready 1.1 -> 1.6 s). Without numba, or if the kernel fails (WARNING, then numpy for the rest of the process), or for a spectrum with a filter band, the numpy solver runs. numpy stays the reference. `sensorgram.pool_ready` logs `compiled=True/False`. The trace cache fingerprint covers the new module (found, not imported, so numba is not loaded in the window's process).

**Measured** (real scan, 160 ROIs x 2655 cubes):

| | numpy | compiled |
|---|---|---|
| solver alone, 63 720 spectra, 1 thread | 0.78-0.89 s | 0.264 s (3.0x) |
| `traces_from_inputs`, 1 thread: Gaussian maximum / centroid | 4.63 / 4.58 s | 2.15 / 2.27 s |
| same, Voigt maximum / centroid | 8.20 / 12.92 s | 5.33 / 7.15 s |
| **real helper pool (4 workers), warm: Gaussian** | 4.95-5.85 s | 2.74-4.19 s (runs 3, 2, 1 -> 2.7 s steady) |
| **real helper pool, warm: Voigt** | 6.5-9.0 s | 4.3-4.7 s steady, 10.4 s for the first run after start |

Traces differ from the numpy solver's by <= 1.1e-7 nm (Gaussian) / 3.4e-8 nm (Voigt), the same spectra converge, gaps identical. The first Voigt run after start is slower because every extra helper process the run starts spends ~1 s more on numba before it can work (`_EXTRA_WORKER_PAYBACK_S` assumes 1-2 s of start-up; not retuned). Per spectrum the result does not depend on batching (sequential loops, nothing shared between rows).

Costs: ~150 MB on disk (numba + llvmlite), a numpy ceiling of 2.6, a second implementation of the algorithm (tests: `test_lspri_analysis_gaussian_compiled.py` keep it equal to the numpy one), a writable numba cache folder (it falls back to a per-user one). Not ported: Voigt's own iterations (~5 s of the Voigt fit).
