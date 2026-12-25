> **Status: reference.** Design (2026-12-23), decided and built 2026-12-25 (option A, all phases at once; see "Step 2" at the end). Q4 (a derived display file) is parked.

# Scan results without holding the whole scan in memory: design

## Why

On 2026-12-23 the LbL TIFF session (3,754 ROIs, 2,921 cubes x 26 wavelengths) brought the machine to 73 of 76 GB of committed memory; the LSPRi
process alone had 24.5 GB committed, 7 GB of it in RAM, the rest in the page file. One scan failed with `Unable to allocate 1.38 GiB`.

Every number of a scan cell costs 28 bytes in memory (`mean` and `std` float64, `n_valid`, `n_nominal`, `n_masked` uint32), times
cubes x ROIs x wavelengths x 2 sides:

| Session | Cells | One full copy |
|---|---|---|
| LbL zarr, 1,944 ROIs x 2,921 cubes | 295 M | 8.3 GB (the scan.h5 size) |
| LbL TIFF, 3,754 ROIs x 2,921 cubes | 570 M | 16 GB |

The app held up to **three** such copies:

1. the scan's own whole-run arrays (`scan_arrays.new_arrays`) - **removed by step 1**;
2. `ScanResultsModule._stored`: the whole `scan.h5` read into memory (`scan_store.read_scan`, every array with `[()]`), kept for the
   staleness check and as the input of the pairing;
3. `ScanResultsModule._paired`: the paired copy the displays read (`reference_pairing.pair_scan` copies every array, one row per sample ROI;
   the session has no reference ROIs only when the file's own object is used).

With 2 and 3 the TIFF session needs ~16 + ~9 GB once its scan is complete. That does not fit next to the rest of the app on a 32 GB machine,
and grows with every ROI added.

## What reads what (2026-12-23)

- **Staleness check** (`scan_check_process`): only `cell_hash` and the axes (`StoredHashes`). 8 bytes per cube x ROI: 88 MB for the TIFF session.
- **Pairing** (`reference_pairing`): every array, once, to build the display view (pooled reference: `n_valid`, `mean`, `std`, `n_nominal`,
  `n_masked` of the reference rows).
- **Sensorgram, step table, signal map, step diagnostics** (`scan_trace`, `step_diagnostics`, `step_stats`): `mean` (sample and reference),
  `n_valid > 0` and `cell_hash != 0`, for many ROIs over **all** cubes.
- **Spectra** (`scan_view`): one cube at a time; `mean`, `std` and `n_valid` for the error bars.
- **Mask marks** (`scan_mask_marks`): `n_masked > 0` only.
- **Trace disk cache** (`trace_disk_cache`, `scan_trace` fingerprint): hashes `mean`, `n_valid`, `cell_hash`.
- Others to check one by one before building: `position_effect`, `position_summary`, `spectral_passband`, `selection/step_table_module`,
  `panels/roi_table/column_plot_data`, `panels/sensorgram/*`, `panels/image/selection_stats`, `panels/dataset_manager/refractive_indices`.

**File layout matters**: `scan.h5` stores the big arrays in one chunk per cube (`[1, roi, wavelength, side]`). Reading one cube is one chunk
(cheap); reading one ROI over all cubes reads every chunk, i.e. the whole file. So "read each ROI from the file when it is shown" would read the
whole file for every Sensorgram ROI: not an option with this layout.

## Options

**A. A compact display view, built by streaming the file (recommended).**
- Do not keep the raw file in memory. Keep only `cell_hash` + axes (the check needs nothing else).
- Build the paired view by reading the file **one cube chunk at a time** (never the whole array) and keep only what the all-cube readers need:
  `mean` of sample and effective reference for each sample ROI (float64, unchanged numbers), plus two flags per cell: usable (`n_valid > 0` on both
  sides) and mask-touched (`n_masked > 0`).
- Read `std` and the counts **on demand, one cube at a time** from the file (Spectra error bars; one chunk, ~5 ms).
- Memory for the TIFF session: 2,921 x ~1,900 samples x 26 x 2 x 8 B ~ 2.3 GB + flags ~0.3 GB, against ~25 GB. Proportional to sample ROIs, not ROIs.
- Load time stays what it is now (one read of the file); the pairing runs per chunk inside that read, so no second pass.
- The numbers the displays get are the same bytes as now (pinned by a test that compares old and new view on a real scan).
- Cost: `StoredScan` splits into two types (the display view and an on-demand reader); every reader listed above moves to the new
  query methods. A few days of work, mostly careful moving and tests.

**B. Memory-map the file (`np.memmap`).** Zero copies; Windows pages in what is touched, and file-backed pages do not count against the
commit limit (the failure seen today). But h5py chunks cannot be memory-mapped as one array: it needs a contiguous layout, i.e. a scan.h5
**format change** with a migration (`docs/schemas/`, the existing gzip -> plain conversion is the model), and the paired view still has to be
built somewhere. The all-cube readers would still touch the whole file on every redraw.

**C. Keep everything in memory but narrower** (e.g. drop `n_nominal`, flags instead of counts). Easy, but saves ~30 %: the TIFF session would still
need ~17 GB. Does not scale.

## Recommendation

Option A. It removes the raw copy and the full-width paired copy, keeps every number bit-identical, changes no file format, and its memory
grows with sample ROIs x cubes only.

## Questions for the maintainer

- **Q1.** Is reading `std` and the counts per cube on demand acceptable for Spectra (a few ms per cube shown), or do you want error bars over
  many cubes at once somewhere (then those would need to stay in memory)?
- **Q2.** Should the trace disk cache key on the file (its `cell_hash` + recipe) instead of hashing the arrays? Equivalent meaning, much cheaper.
- **Q3.** Phase it? (a) raw file not kept (only hashes) + pairing streamed; (b) the readers moved to the new view; (c) remove `StoredScan`'s
  whole arrays. Each step leaves the app working.
- **Q4.** Longer term: a small derived "display" file next to scan.h5 (the compact view on disk) would make opening a session fast too
  (today 28 s for 8.3 GB). Worth a separate item?

## Step 1 (built 2026-12-23)

The scan hands each finished cube's numbers (`scan_arrays.CubeNumbers`, ~5.5 MB for 3,754 ROIs) to `scan_store.ScanWriter`, which drops them once
written; at most `ScanWriter.MAX_QUEUED` (32) cubes wait. Whole-run `ScanArrays` exist only for a run without a file (tests, tools). Same bytes in
the file (the store tests and the scan task tests compare them).

## Decisions (maintainer, 2026-12-25)

- **Q1: yes.** Spectra reads `std` and the counts of the one cube it shows, on demand.
- **Q2: key on the file, not on the arrays.** The trace disk cache and the view's identity use `display_scan.content_key`: the file's schema version,
  axes and cell hashes, the reduction method, and the pairing (each ROI's id, reference role and links, plus the ids whose identity changed).
  Same meaning as hashing the arrays (equal cell hashes mean equal numbers), without reading them.
- **Q3: all phases at once.**
- **Q4: not now.** The focus is opening `scan.h5` at start-up.

## Step 2 (built 2026-12-25)

**Why it was needed now.** The 2026-12-25 start-up of the LbL zarr session (1,973 cubes x 3,754 ROIs, `scan.h5` 1.5 GB on disk) took 5 min 38 s:
reading the file 82 s, pairing 197 s, staleness check 43 s, Sensorgram 24 s. The same pairing took 3.5 s for 200 cubes in a script (~35 s for the
whole file). The difference was memory: the raw scan as float64 (10.9 GB) plus the paired copy (5.8 GB) made 17 GB committed on a 32 GB
machine, so the pairing ran against the page file. Log: `logs/lspri-20261225-101702-9444.jsonl`.

**What changed.**
- `ScanResultsModule` keeps only the file's header (`scan_store.ScanHeader`: axes, cell hashes, recipes, layouts) for the staleness check.
- The display's view is `analysis/display_scan.DisplayScan`, built on a thread by `build_display_scan`. It reads the file in blocks of cubes
  (`BLOCK_CELLS`, ~8 M cells), reading only `mean`, `n_valid` and `n_masked` (`read_scan_cubes(spread=False)`), and pairs each block with the
  unchanged `reference_pairing.pair_scan`. It keeps `mean` (float64, same bytes as before), `has_pixels`, `sample_pixels` (data check 8),
  `mask_touched` (mask marks) and `cell_hash`. That is ~2.3 GB for this session instead of ~17 GB, and it grows with sample ROIs, not all ROIs.
- `std` and `n_valid` for error bars come from `DisplayScan.cube_detail(row)`: one cube read and paired again, with the newest 32 kept. If a scan
  has since rewritten that cube (its cell hashes differ from the view's), it raises `ScanFileChanged`, and Spectra draws without error bars and
  says why, rather than mixing new spreads with old means.
- **One opening of `scan.h5` at a time** (`scan_store.scan_file_access`, a re-entrant lock per path): HDF5 refuses to open a file for writing
  while the same process has it open for reading ("already open for read-only"). That can happen now, because the view reads the file while a
  scan writes it.
- `display_scan_of(stored, rois)` builds the same view from a scan held in memory (tests, tools).

**Checked.**
- On the real file (cubes 0-99, 900-999, 1873-1972), the new view was bit-identical to the old pairing: `mean`, flags, pixel counts, cell hashes
  and per-cube `std` / `n_valid`.
- Time per 100 cubes: 1.4 s against 3.0 s (read ~0.9 s, pair ~0.5 s), so about 28 s for the whole file. One cube detail takes 45-69 ms.
- `tests/unit/test_lspri_display_scan.py` checks that reading block by block equals reading all at once (with and without a link), the refusal of
  a rewritten cube, progress and cancel, and that a writer waits for a reader.
- **In the app** (2026-12-25 13:35, log `logs/lspri-20261225-133554-14548.jsonl`): start-up 338 s -> **112 s**; header 5 s (was 82 s),
  view 45 s (read 22 s, pair 23 s; the pairing was 197 s), `view_mb` 2,284. The Sensorgram's saved traces missed once (new key), as expected.

## Step 3 (built 2026-12-25): the check alongside the view, faster chunk reads

The 13:35 start-up showed what came next: the staleness check (48 s) started only after the view (45 s), one after the other.

- **The check starts from the header** (`ScanResultsModule._on_loaded`): it needs only the axes and cell hashes, which the header has. Its answer
  for a new file is held until the view is shown (`_pending_check`), so out-of-date marks never describe numbers not yet on screen (after an
  Update the old view stays until the new one is built). When the view's cell hashes are not the header's (a scan wrote between the two reads),
  the answer is thrown away and the check runs again on the view's hashes. Tests: `tests/integration/test_lspri_scan_check_hold.py`.
- **Faster chunk reads** (`analysis/scan_chunks.py`): each cube's compressed chunk is taken from the file as stored and unpacked (zlib, then the
  shuffle undone) on up to 4 threads (`pool_threads(4)`); anything not stored exactly so is read by h5py. On the real file (3 x 200 cubes, all four
  arrays) the bytes are identical to h5py's and the reads are 1.3-2.8x faster (mostly ~2x), not the ~3x a first estimate gave. Tests:
  `tests/unit/test_lspri_scan_chunks.py`.
- Expected next start-up (not measured yet): the view ~35 s with the check beside it, the saved traces read again.
