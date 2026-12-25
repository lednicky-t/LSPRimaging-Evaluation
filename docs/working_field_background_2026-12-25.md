# Working field: the background estimate leaves out the border not every wavelength sees (2026-12-25)

> **Status: reference.** Built 2026-12-25: calculation, wiring (scan, reference implementation, Image panel), recipe, Background tab indicator, tests, real-data before / after. Not yet seen by eye in the app.

## Why

The LCTF frames of one cube do not image the same area: a shorter wavelength sees a slightly smaller field. The chromatic correction maps each
wavelength onto the reference wavelength, so a frame at a long wavelength holds a border, on all four sides, that the short-wavelength frames
never saw. With "Exclude mask" on, the background estimate leaves out the ignore mask's pixels and uses the rest; features in that border are not
in the mask (it is drawn on one frame, where the border is not visible), so they pull the estimate at some wavelengths and not at others: a
wavelength-dependent bias near the image edge.

## Decisions (maintainer, 2026-12-25)

- **Background estimate only.** Not part of the ignore mask: that would make a different mask for every wavelength even with one persistent mask,
  and the border only matters for the estimate, which is made from the whole frame. The ROIs' own pixels, the image and the ignore mask are untouched.
- **Only with "Exclude mask" on.** Without it the estimate uses every pixel at every wavelength anyway, border features included.
- **Follows the chromatic correction, no switch.** In use whenever the correction is on and fitted; with it off every frame has the same transform
  and there is no border. Shown by a λ indicator in the Background tab's Exclude group (red = in use, grey = not; the tooltip says why).
- **A frame-like border on all four sides**, per wavelength; the same in every cube when the correction is fitted once (with the position correction
  on, the cube's matrices include it and the border follows the cube; it is the frames of one cube that are compared).
- **Margin fixed at 2 px** (the chromatic fit is good to ~1 px). **Nothing saved**: it follows from the corrections.
- Not a crop: frames of one cube keep one shape and the raw data stays untouched.

## How it works

- `image_tools/corrections/field_of_view.py`: `outside_common_view(shape, frame_matrix, cube_matrices, margin_px)` gives the pixels **not seen by
  every spectral frame of the cube**. Exact per pixel centre (each other frame's edge is a half-plane in this frame's pixels, solved row by row), no
  resampling. The margin is kept only from edges of other frames that cut into this frame's image, so a frame's own border is never trimmed and frames
  that all see one field are never trimmed. **A frame's edges are those of its measured pixels** (`data_box_of`: the bounding box of the finite
  pixels, ~1 ms per frame): this export is padded to the ROI chunk grid (`export_frame/origin` -53, -58: 53 columns left and 58 rows on top with no
  source pixel, NaN after loading), so its data starts at x = 53, y = 58; the array's own edge would trim only inside that no-data border.
  `WorkingField.of(frame_matrix, cube_matrices)` is None when there is nothing to leave out;
  `WorkingField.outside(shape)` is cached (32 entries, shared read-only arrays; ~1-2 ms to compute one).
- The background view (`estimate_background_image`) shows no value where the frame has none: the estimate is defined over the no-data border,
  and showing it drew a picture larger than the measured frame (maintainer's screenshots, 2026-12-25). The no-data checker now stays on in that
  view; it also came back hidden after leaving it (or after a render error) when the next frame had the same no-data pattern.
- `image_tools/background/estimate.py`: `outside_field` is added to the exclusion **after** the dilatation, not grown by it (it is an exact border
  with its own margin; growing it by "Excl. dilatation" would trim more than needed).
- `image_tools/preprocess.py`: `apply_preprocessing`, `apply_preprocessing_at`, `estimate_background_image` take `working_field` and pass its
  `outside` only with "Exclude mask" on (not with `skip_crop`: its matrices are in the cropped image's space).
- Callers, all with the frame's `CorrectionsModule.affine_for` and those of the cube's spectral frames: the scan worker (`analysis/scan.py`, the
  job's frames), the reference implementation (`analysis/tasks.compute_cell`, its wavelength inputs), the Image panel (`panels/image/working_field.py`,
  into `RenderRequest.working_field`; not in the uncropped preview of the crop tool).
- Cell hash: `scan_fingerprint.background_recipe` records `working_field_version` (`FIELD_OF_VIEW_VERSION`) only with removal and "Exclude mask"
  both on. The frames' matrices are in the cube digest already. Cells computed with "Exclude mask" on read as out of date once, also in a session
  with the correction off (the recipe cannot see the correction), where a Fast scan gives the same numbers back.

## Real data (LbL zarr session `2026-12-23_163051`, 865 x 1144 px, 26 wavelengths, reference 540 nm; sigma 32 px, bin 4, Exclude mask on)

The chromatic fit: 470 nm scale 1.0065 (smallest field), 720 nm scale 0.9946 (widest). Pixels outside the working field and the widest border
at mid-height / mid-width (computed from the array's edges, before the data-edge change; the left / top strips now start at the data edge):

| Wavelength | Margin 0 | Margin 2 px | Border L / R / T / B (margin 2) |
|---|---|---|---|
| 470 nm | 0 | 0 | 0 / 0 / 0 / 0 |
| 540 nm (reference) | 1.28 % | 2.09 % | 6 / 5 / 5 / 5 px |
| 720 nm | 2.33 % | 3.11 % | 10 / 7 / 8 / 7 px |

**Scan vs reference implementation** (`tools/scan_golden_check.py`, every frame with an ignore mask): MATCH. Cubes 0 and 1972, 8 ROIs each: 832 of
832 pixel counts identical, largest relative difference of the mean 1.65e-7 (float32 vs float64); again after the data-edge change, cube 0: 416 of 416,
1.62e-7.

**Before / after, cube 0, all 3,754 ROIs x 26 wavelengths** (scan with and without the working field; region mean of each ROI; distance of the
ROI centre from the **data** edge, x >= 53, y >= 58). A per-frame global factor of at most 1.2e-3 (the estimate is re-centred on its median, which
moves a little when the border leaves it; the same factor for every ROI of a frame, so it cancels in sample / reference ratios) is taken out first:

| ROI centre from the data edge | ROIs | Change, median | p95 | max | ROIs > 0.1 % | ROIs > 1 % |
|---|---|---|---|---|---|---|
| 0-15 px | 100 | 1.7e-3 | 1.0e-2 | 4.4e-2 | 100 | 14 |
| 15-30 px | 214 | 1.7e-3 | 2.1e-2 | 5.6e-2 | 195 | 61 |
| 30-60 px | 390 | 8.7e-4 | 2.6e-2 | 5.4e-2 | 287 | 112 |
| 60-120 px | 930 | 4.4e-5 | 3.2e-3 | 1.4e-2 | 213 | 39 |
| > 120 px | 2,120 | 1.8e-9 | 2.6e-7 | 7.6e-6 | 0 | 0 |

The largest change per frame grows with wavelength (0 at 470 nm, 0.8 % at 480 nm, 2.4 % at 540 nm, 5.6 % at 720 nm), as the border does: what was
removed is the wavelength-dependent part. Pixel counts are identical (the ROIs' pixels are untouched). Scan time unchanged (26 s with, 28 s
without, one cube, the app running alongside). Which of the two near-edge results is closer to the truth is not tested here: the "after" uses the
same sample area at every wavelength, the "before" did not. (A first measurement that took the array's edges as the frame's found 65 ROIs over 1 %:
it missed the left and top, which lie behind the no-data border.)

Tests: `tests/unit/test_lspri_field_of_view.py` (calculation, `WorkingField`, the three preprocessing functions, the recipe),
`tests/unit/test_lspri_background_tab_audit_fixes.py` `TestWorkingFieldIndicator`.
