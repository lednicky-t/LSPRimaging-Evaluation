# Ignore mask at the image border under chromatic correction (built 2026-12-25)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

**Symptom.** A persistent ignore mask drawn at 540 nm (the chromatic reference wavelength) and touching the image border left an unmasked
strip between the mask and the border at longer wavelengths. A longer wavelength sees a slightly wider field, so the chromatic warp brings in
pixels the drawn mask never had, and `warp_boolean_mask_affine` filled them with 0 (not masked).

**Fix.** `warp_boolean_mask_affine(extend_edges=True)` (OpenCV `BORDER_REPLICATE` = scipy `mode="nearest"`): an uncovered pixel copies the
nearest edge pixel of the mask. Masked where the mask reached the border, unmasked where it did not. Used on the ignore-mask paths only:
`preprocess.resolve_external_mask` (scan and display), `CorrectionsModule.warp_mask` / `warp_mask_between` (mask editing, scope change),
Session Parts import. The backward warps of Find*, Stripes and ROI creation keep "outside = not set". `SCAN_ALGORITHM_VERSION` 3: every
cell is out of date once.

**Before / after on real data** (LbL OME-Zarr session 2026-12-23_163051: 3,754 ROIs, background removal on with Exclude mask; cubes 0 and
1972; `tools/scan_golden_check.py --save-scan`, the old behaviour patched in memory; both runs MATCH `compute_cell`):

- Pixel counts identical. Wavelengths up to 540 nm bit-identical (no strip opens on the masked side).
- Above 540 nm every ROI's value changes, through the whole-frame background estimate (the strip is now excluded from it): median
  100-1,200 ppm. 195 ROIs next to the masked edge change by more than 1 %, up to 25 %.
- Sensorgram-like check (cube 1972 / cube 0 per wavelength): the 195 near-edge ROIs moved towards the other 3,557 ROIs (same film), mean
  deviation 7,631 -> 5,192 ppm, the gain growing with wavelength (6,713 -> 3,568 ppm at the longest). The old numbers carried the strip in
  their background estimate; about 5,000 ppm of near-edge deviation remains from other causes.
- Not checked on real data: a rotated session where the mask reaches a rotation corner (the copied edge is then the rotated mask's border).
