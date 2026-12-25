# Measured area only: the reader hides an export's padding (2026-12-25)

> **Status: open.** Built 2026-12-25 (option B, decisions D1-D3 below), checked by tests and by a before / after scan of the LbL session;
> not yet seen in the app.

## Why

An OME-Zarr export made with "Grid aligned to the ROIs" pads the left and top of every plane with empty pixels so that the file's
chunk grid lines up with the ROIs (a ROI then touches fewer chunks, so the scan reads less). The LbL export
(`images_1144x865_1973x27_c88FZ_u16.ome.zarr`) stores 1144 x 865 pixels; the measured image is 1091 x 807, starting at column 53, row 58.

The export records this (`lspr.export_frame.valid_region`), but the app read every plane at the stored size. So the padding was part
of "the image": it showed as a no-data border, the cursor read (0, 0) in it, the background binning grid started in it, and every position
the session stores (ROIs, masks, chromatic landmarks and fits, calibration anchors) was counted from the padded corner.

Goal (maintainer): the padding is a storage detail of the file. The app sees only the measured image, with its (0, 0) at the first measured
pixel. No toggle.

## Decisions (maintainer, 2026-12-25)

- **D1.** Session schema **1.26**, additive (`pixel_grid` block). Older app versions are not a concern ("there will be no older app").
- **D2.** The move on load is **automatic**, with a copy of the file kept and a message.
- **D3.** Background binning blocks start at the **measured image's corner**; the background-on numbers change slightly (measured below).

## Part 1: the reader (`pixel_grid.py`, `plane_reader.py`, `dataset/io.py`)

`pixel_grid.PixelGrid` is a window of the stored planes (x, y, width, height of a plane_width x plane_height plane). `plane_reader.
ome_zarr_pixel_grid(root)` (cached) reads `valid_region`; no record, or one that cannot be used (logged), means the whole plane.
`dataset.io.dataset_pixel_grid` gives the grid of any dataset (a TIFF stack: its whole plane); `DatasetModule.pixel_grid()` exposes it.

| Reader | Change |
|---|---|
| whole plane, fast shard path (`_fast_read_zarr_plane`) and zarr fallback | the window is sliced out; metadata keeps `stored_*` (chunk layout) and `origin_*`, `image_*` is the window |
| region (`dataset_load_plane_roi`) | adds the window origin, clips to the window |
| partial reads (`ZarrPlaneGrid`, `partial_read_plan`, `read_plane_pixels`) | the grid carries the origin; a pixel (row, col) is fetched at (row + y, col + x). The chunks stay where they are |
| valid mask (`_ome_zarr_valid_mask_cached`) | cut to the window once |
| plane shape (`load_image_shape`) | the window's size |
| chunk grid overlay (`DatasetModule.source_chunk_origin`, `decoration_overlays`) | drawn from (-x, -y), so it stays on the real chunks |
| export (`_export_frame_attrs`) | writes `valid_region` with `pixel_grid.measured_region`, the same rule the session carry uses |

The stored bytes are never changed. The pixels a baked-in rotation leaves without a source (813 px of corner wedges here) are inside the
window and stay NaN: they are unmeasured, not padding.

## Part 2: the session follows the grid (`storage/session_grid.py`)

`session.json` 1.26 has `pixel_grid` (the six numbers); a file without it was made in the whole stored plane. The load task
(`storage/session_load_task._read`) compares it with the dataset's grid: if they differ it keeps a copy of the file
(`session_before_grid_move_<time>.json`; the mask PNGs need no copy, old versions are never deleted), then `move_session` re-expresses the
session once; `SessionRestore` applies it, saves it at once and `SessionPrompts.show_grid_moved` says so. A copy that cannot be made fails
the load. A session made on stored planes of another size fails the load (it belongs to another dataset), before anything is copied.

The raw image moves by a whole-pixel shift d (new window origin minus old). By the space each part lives in:

| Session part | Move |
|---|---|
| ROIs (centres, per-wavelength positions, timeline, pixel-map shapes), arrays, chromatic fits / landmarks / search area, position correction, measurement anchors (processed space) | `G = A_new T(-d) A_old^-1` (`A` = raw -> processed for the grid's raw size), through the session-parts import's helpers (`session_mapping.py`). With the image tools off `G` is the shift; with a rotation the canvas changes size with the image, so `G` is a translation with a fraction of a pixel. No case is refused |
| crop (rotated canvas) | shifted by the rounded canvas translation; cut to the canvas if it reached into the old padding (a note says so) |
| masks, mask pointers (raw space) | shifted by -d and cut to the window, exactly; every moved mask is a new PNG version (`mask_versions` emptied) |
| histogram / figure masks | dropped (made again from the settings) |
| everything else | unchanged (no positions) |

`MOVED_FIELDS` / `UNMOVED_FIELDS` list every `SessionState` field; `tests/unit/test_lspri_session_grid.py` fails on a field in neither.

Other writers stamp the grid too: autosave (`capture_session(..., pixel_grid=dataset.pixel_grid())`), a new session made from an import,
and the session carry (`session_carry.ExportTransform.grid`: the carried session is counted from the export's measured window,
`derived_from.json` 1.2 records `session_grid` and `affine_raw_to_session`). The session-parts import moves a source session of a known
dataset onto that dataset's grid first (`dataset/session_parts_source.read_source`); a package's state is taken as it is. The position
check reads as out of date when it was measured on images of another size (`PositionCheckModule.stale_reason`).

## Part 3: what happens to the numbers

Every scan cell goes out of date once (its hash holds the ROI positions and frame transforms, which all change); one Update recomputes
them. No `BACKGROUND_METHOD_VERSION` bump: the method is unchanged and every hash changes anyway.

**Before / after on the LbL session** (script, read-only: 20 cubes spread over the run x 26 wavelengths x 3,754 ROIs; before = whole
stored plane and the 1.25 session, after = the window and the moved session; scripts in the session's scratchpad, not kept):

- The move itself: every ROI moved by exactly (-53, -58); the mask equals the old mask cut to the window, pixel for pixel; 0.17 s.
- **Background off: not bit-identical, for two understood reasons.**
  - 23 ROIs near the top / left edge: their reference ring reached into the padding. Those pixels counted as "nominal, not measured";
    now they are outside the image. Nominal counts drop, measured counts and values are identical.
  - 2 ROIs (ids 367 and 3704), one wavelength each, every cube: the warped ignore mask differs by one pixel inside the ROI (700 nm at
    (226, 309), 560 nm at (1061, 163)). The nearest-neighbour warp (`cv2.warpAffine`) rounds a source position that lies almost exactly
    between two pixels, and which way it rounds depends on the absolute coordinates. The values changed by 48 ppm and 0.21 %.
  - The ignore mask's edge strip (`extend_edges`) now copies the real image edge, not the padding; this touched no ROI.
- **Background on**: per-ROI means change by a median 206 ppm (99th percentile 837 ppm); the sample / reference ratio (mean of the
  linked reference ROIs) by a median 52 ppm (99th percentile 521 ppm), 0.02 of the cube-to-cube noise. The change is the same in every
  cube (its scatter is under 0.01 of the noise): a fixed offset, not a trend. Above 1,000 ppm: 283 ROIs, all within 196 px of the
  **top or left** edge (none at the bottom or right) and only at the first four wavelengths; above 1 %: 15 ROIs within 36 px of the top
  edge, at the first wavelength (up to 1.9 %). That is the binning alignment: the first bins used to straddle 1 / 2 rows of padding
  (53 = 13 x 4 + 1, 58 = 14 x 4 + 2) and now start at the image edge, so the estimate no longer depends on how much padding the export
  happened to add.
