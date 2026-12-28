# Spectra, template shift: the reference spectra from the reference cubes alone (2026-12-27)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## What the timed run showed

`logs/lspri-20261227-150045-10164.jsonl`: the first Spectra compute with the template shift took 22.2 s for 1,996 ROIs (`spectra.compute`), of which the fit in the
helper process was 7.4 s (`spectra.fit_run`). The rest ran on the `spectra-compute` thread.

## Cause

Measured offscreen on the session of 2026-12-23 (1,996 samples, 1,973 cubes, 26 wavelengths, reference cubes 0-50): `prepare_spectra` took 11.6 s the first
time and 0.25 s once every ROI's reference spectrum (template) was cached. Building one template took ~5.7 ms: `trace_input` and `formula_arrays` cut the ROI's
whole trace (all 1,973 cubes) out of `DisplayScan.mean` (`[cube, roi, wavelength, 2]`, ~1.6 GB), where one ROI's cubes lie ~830 KB apart, and computed the
formula values for every cube. The template is the mean of the reference cubes only (51 of 1,973 here); every other row was read and then left out.

## Change

- `trace_fit.reference_template` cuts its input to the rows in the reference range (`reference_rows`) before anything else.
- `scan_trace.trace_input(rows=)` reads only those rows from the stored scan; `scan_view.prepare_spectra` passes them.
- `trace_fit.template_fit_of_input` (the Sensorgram's traces, the diagnostics) takes its template from `reference_template` too, so both panels use one
  reference spectrum, bit for bit.

## Measured (same session, offscreen, nothing else running)

| | Before | After |
|---|---|---|
| `prepare_spectra`, templates not yet cached | 11.6 s | 3.2 s |
| `prepare_spectra`, templates cached | 0.25 s | 0.25 s |

The fit (7.1 s in this thread, 7.4 s in the helper process in the app) is unchanged.

## Numbers

Not bit-identical with the code before: numpy sums the reference rows in an order that depends on how many rows the array has (pairwise summation
along the cube axis), and the old array had 1,973 rows (the others set to 0). Measured on all 1,996 ROIs:

- template values: max difference 1.7e-16 (relative 4e-16); template peak: max 3.4e-10 nm; cubes used: identical; the formula spectra: identical.
- Sensorgram template-shift traces (every cube): every ROI differs, max 8.6e-9 nm; no gap appears or disappears.
- Spectra and Sensorgram templates: identical (1,996 of 1,996).

Rebuilding the old row count and memory layout would make them bit-identical, but would tie the result to numpy's summation internals; not done.
The Sensorgram's disk copy (`sensorgram_traces.npz`) is recomputed once, as `trace_fit.py` is in its source hash.

Pinned by `test_both_panels_use_one_reference_spectrum_read_from_the_reference_cubes_alone` (`tests/unit/test_lspri_analysis_template_shift.py`).
