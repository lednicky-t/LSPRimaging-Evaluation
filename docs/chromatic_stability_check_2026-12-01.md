# Chromatic stability check (2026-12-01)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Is the one chromatic correction the app applies good for every cube of the run? Not a separate function: a **tick in the Chromatic gear popover** ("Check stability across the run", off by default, remembered) that makes **Run** search further.

## What Run does with the tick on
1. The normal Run on the reference cube: landmarks, tracking, fit, correction installed (unchanged; its result is the same with and without the tick, pinned by a test).
2. Then, on cubes at 0 / 25 / 50 / 75 / 100 % of the spectral cubes (by position in the sorted list; `probe_cubes`; the reference cube skipped), the same landmark search with the same settings and **that cube's own reference-wavelength image**, so a stage shift between cubes cancels (as in the lab study). Same fit call as `ChromaticModule.refit` (`fit_wavelength_transforms`).
3. Each cube's per-wavelength correction is compared with the reference cube's fit from step 1 (the baseline; not repeated): both are applied to a 9 x 6 grid of points over the whole image (corners included), every wavelength except the reference one, and the distance between the two results is the number. Per cube: **worst point (px)**, **rms (px)**, the wavelength of the worst point, the cube's own leave-one-out fit error. Also the size of the correction itself (largest move of any grid point), for scale.
4. A window (`panels/image/chromatic_stability_dialog.py`) shows the verdict and a table; the status-bar message of the finished task has the one-line version.

Nothing is changed by step 2-4: no extra landmarks, models, switch state or undo step (one undo step, "Automatic chromatic correction", as before). Cancelling at any point installs nothing, as a Run always did. Cost: about (1 + number of other cubes) times a normal Run, i.e. up to 6x; the progress bar gives every cube an equal share.

## Where
- Maths (pure, no Qt; in the pure-science list of `.importlinter`): `image_tools/chromatic/stability.py`. `run_stability_check` takes the reference cube's `AutoLandmarkResult` as the baseline.
- Thread: `image_tools/chromatic_auto_task.py` (`ChromaticAutoDetect.start(check_cubes=..., spectral_cubes=...)`; the result is `AutoDetectSummary.stability`). Same thread, task indicator entry and Cancel as Run.
- Tick and window: `panels/image/chromatic_tab.py` (`ChromaticUiValues.check_stability`; saved with the other popover values when a run succeeds: `CHROMATIC_CHECK_STABILITY` in `storage/ui_state_keys.py`).
- Tests: `tests/unit/test_lspri_chromatic_stability.py` (synthetic cubes with a known scale-per-nm difference: the px result is checked against the true value; the baseline's images are not read again), `tests/integration/test_lspri_rewrite_chromatic_tab.py` (tick, window, same correction with and without, cancel, one-cube dataset).

## The verdict threshold
`STABLE_MAX_PX = 0.3` (worst point). A reading of the lab table (`chromatic_landmark_lab_findings_2026-10-04.md`), not a measured limit: two landmark sets on the *same* cube differ by 0.07 px rms / 0.24 px worst, the cubes that agreed were at 0.10-0.18 px, the liquid-exchange cube at 0.67 px. Change the constant for a stricter or looser limit. A cube whose landmarks cannot be followed is listed with the reason and makes the verdict "not stable". On a one-cube dataset the status line says nothing was compared.

## Two diagnostics (2026-12-22)
The first real-data run said "Not stable": every cube 1.1-2.2 px from cube 0 at the worst point, always at 720 nm (the wavelength farthest from the reference, where the correction is largest), no trend with time (1.15 / 1.57 / 2.15 / 1.12 px at 25 / 50 / 75 / 100 %), and the worst cube had the fewest landmarks (12 vs 19 on the reference) with the lowest own fit error. The maintainer asked whether the landmark count explains it. The table could not tell a real change of the optics from a weak measurement, so two columns were added (the verdict and every old number are unchanged):

- **Worst inside landmarks** + **Landmark area**: the worst point over the overlap of the two cubes' landmark hulls at the reference wavelength (`landmark_area`, `intersect_convex`). Outside that area the fits extrapolate; whole-image large + inside small = landmarks too few or bunched, not drift. Exact from the overlap's corners (`worst_inside_px`: the difference of two affine maps is affine, its length convex, so the maximum over a convex area is at a corner; a test checks it against a dense grid).
- **Vs other cubes, median**: every two measured cubes compared (`StabilityResult.pairs`, 10 comparisons for 5 cubes, no extra landmark search), per cube the median worst point to the others; the headline names the most unlike cube when at least three were measured (`odd_one_out`). If it is the reference, every row of the table inherits the reference's error.

Tests: the synthetic changed cube is the odd one and its inside number is below the whole-image one; a changed *reference* cube is named as the odd one while the others agree within the limit.

## Not done
- Not measured on real data (synthetic cubes only): the time on a real OME-Zarr dataset and whether the threshold is right are open.
- It only reports. Per-cube correction is not built (the model store is keyed by `(cube, wavelength)`, so it could be added; `refit` still applies one fit to every cube).
