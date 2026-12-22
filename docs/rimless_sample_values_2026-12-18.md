# Rim-less samples had no stored value (found and fixed 2026-12-18)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

**Symptom.** Stripe session (Stripes tool: 1,040 rim-less rectangle samples, 1,035 shared reference rectangles): after Update the Spectra
panel drew nothing; the log held "Mean of empty slice" / "All-NaN slice".

**Cause.** `frame_reduce` stored a sample's mean only when it also had valid *ring* pixels (`both = n_valid[SAMPLE] > 0 & (n_valid[REFERENCE] > 0
| is_ref)`, in both the general path and the mean fast path, since 2026-11-18). A sample with no ring takes its reference from a linked
reference ROI (`reference_pairing.py`, which replaces only the REFERENCE column), so its own SAMPLE column must exist. It was NaN in every cell
of `scan.h5` (counts and standard deviations were stored, only the mean was dropped). Every reader needs both sides finite, so every rim-less
sample had "No wavelength has a value for this ROI". The pairing tests built their stored numbers by hand and never ran a rim-less sample through
the real reduction, so nothing caught it. "Turn rim off" + "Rim to reference" sessions had the same problem.

**Fix.** One helper, `frame_reduce._stored_means`, used by both paths: a ROI's own mean is stored whenever it has valid pixels; the REFERENCE
column is the ring's mean and stays NaN without valid ring pixels. In the general path for the other methods (median, trimmed mean, plane fit) a
sample with no ring pixels is reduced as its region alone, like a reference ROI. `SCAN_ALGORITHM_VERSION` 1 -> 2: every cell of an older scan is
out of date and needs one Update (about 67 s for 2,075 ROIs x 317 cubes x 26 wavelengths on this machine).

**Before / after (numerics rule).**
* Golden circle set (`test_lspri_scan_circle_golden.py`, 1,152 values: 4 methods x 2 exclusion modes x affines x with / without mask): old vs
  new `reduce_frame`: counts and standard deviations identical; 8 sample-side values differ, all NaN -> finite, ROI 3 (no ring) and ROI 10
  (ring of zero thickness, no valid pixel in some cases). Pins `numbers` re-pinned; `test_lspri_scan_local_mask_keys` digest re-pinned (it moves
  only with the version: set back to 1 it gives the old digest).
* Real session `2026-12-18_134041` (OME-Zarr, session mask v4), cubes 100 and 250, all 26 wavelengths, new code run on the real frames
  against the numbers the app stored at 20:00: all 1,035 reference ROIs bit-identical (mean, count, std); all 1,040 samples identical in
  count and std; sample means NaN -> finite (0 % -> 100 %). ROI 656 (linked to 1696, 1697) gets a full absorbance spectrum (0.14 .. 0.30 over
  470..720 nm).
* Cube 0 differs for 37 reference ROIs only because the session's persistent mask (drawn on cube 0, wavelength 560) applies from its own frame
  onward; not related to this fix.

**Tests.** `tests/unit/test_lspri_rimless_sample_values.py` (11): both paths and every method; hand-computed mean; ring all ignored; nothing valid;
random frames with masks pinning that ring-ful samples store the old numbers bit for bit; whole chain reduction -> `pair_scan` ->
`prepare_spectra` (one and two linked references); no link = value but no spectrum and the reason; version 2 and the cell hash moves. Confirmed
to fail on the old code (12 failures), pass on the new.

**Tests that encoded the old rule, updated.** `test_lspri_rewrite_frame_reduce.py` re-implements the per-ROI rules as an oracle ("no ring pixels
= (NaN, NaN)"): the oracle now gives a sample with valid pixels its own value (mean, median, trimmed mean; plane fit = plain mean) and
the ROI-without-a-ring test says so. Whole LSPRi suite (`test_*lspri*.py`, 2026-12-18): this file was the only one that failed.

**Open.** A sample with no ring and no link has a value now but still no spectrum (nothing to divide by); the Spectra panel says why
(`reference_notes`). Unseen by eye in the app: run Update on the stripe session and open Spectra.
