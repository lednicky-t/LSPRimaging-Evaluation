> **Status: reference.** Built 2026-12-24 (work-list item 18): `scan.h5` schema `lspri_scan` **1.2**, float32 `mean` / `std`, shuffle + gzip 1,
> persisted free space; about 31 % of the 1.1 size. Readers need **HDF5 1.10 or later** (MATLAB R2021b or later).

# Smaller scan files

## What 1.2 stores, and what a reader needs

- `/processed/scan/value/<method>` and `/processed/scan/std`: **float32** (were float64). `n_valid`, `n_nominal`, `n_masked` stay uint32;
  axes, state and metadata unchanged. Layout and names are the same as 1.1; only the type of the two float arrays and the filters differ.
- Every per-cube array (the five above and `axes/acquired_at_unix_ms`) is stored **shuffle + gzip 1**, one chunk per cube. h5py, xarray,
  pandas, MATLAB and HDFView decompress by themselves: nothing to do in a reader.
- The file is made with `fs_strategy="fsm", fs_persist=True, libver=("v110", "latest")`: HDF5 keeps its list of free space in the file, so
  the space of a chunk that was rewritten (and, being compressed, came out another size and moved) is used again later. **Because of this
  setting a reader needs HDF5 1.10 or later**: h5py 2.8+, MATLAB R2021b or later, HDFView 3.x. An older HDF5 refuses to open the file.
- The app reads the floats back as **float64** (`scan_store.read_scan`), so everything after the file (formula, fits, metrics, Sensorgram)
  computes in float64 exactly as before; only the stored inputs are rounded.

## Old files

`ScanStore.prepare` (the start of every Update / Complete scan) converts a file of an older layout (1.1 plain float64, or the gzip files of
before 2026-10-28) **once**, with the same copy-compare-swap as before: a new file is written next to it, compared array for array (floats
against their float32 rounding, everything else exactly), and only then swapped in; on any problem the old file stays and the run goes on with
it. The file records `converted_from_schema_version` and `converted_at_utc`; the log has `scan.file_converted` with both sizes. Cell hashes are
kept and `SCAN_ALGORITHM_VERSION` was not bumped: a new scan of the same inputs stores the same float32 numbers as the conversion, so "same
hash => same numbers" still holds and nothing needs to be scanned again. (Maintainer 2026-12-24: current results need no special care.)

A file is converted only when a scan runs; opening a session only reads it (1.1 files are still read as they are). The conversion reports
progress on the task's bar ("Converting the scan file to the smaller format (once) N%"), and Stop works during it: the copy is removed,
the old file stays, the run ends as stopped (added 2026-12-24).

## Where the file is shown (2026-12-24)

The **Sensorgram's title row**, between the title and the help / undock / close buttons (`panels/sensorgram/scan_file_header.py`, put
there by `PanelContainer.set_title_widget`): only the path (cut at the left, so the session and file name stay; right-click: Open folder,
Copy path) and the size. The size's tooltip has the rest (cubes saved, ROIs, wavelengths, format, and that the next Update converts a 1.1
file). The maintainer asked for path and size only, in the title row like the ROI / Groups counts (a first version was a full line under the
ribbon). Read off the GUI thread by the same read as the Analysis tab's line (`ScanFileLine`, `on_facts`), again after every scan. The
dataset path in the menu bar has the same right-click menu (`panels/path_label.PathLabel`, shared).

## The room check before a run

`scan_disk_space.growth_bound_bytes` (was `unwritten_chunk_bytes`): a plain chunk still counts until it is on disk (exact); a **compressed**
chunk counts every time a run writes it, at zlib's largest output for it (`compressBound`), because a rewritten compressed chunk can move. This
is an upper bound: a run usually adds about a third of it, and a refresh of cubes already on disk mostly reuses their old space. A run is
refused only when the drive has less than the bound + 256 MiB, so on a nearly full drive a run can be refused that would just have fit; the
message says "adds up to". Accepted: a full drive damages the whole file (`scan_full_drive_2026-12-23.md`).

## Measurements on real files (2026-12-24, read-only; copies in a scratch folder)

LbL zarr session (`05_LbL_pumpplan...`, 2,655 cubes x 160 ROIs x 26 wl, 597 MB; first 800 / 400 cubes) and the Bulk session
(`04_Bulk_sensitivity...`, 314 cubes x 161 ROIs, 71 MB):

| Storage | Bulk | LbL | Write per cube | Numbers |
|---|---|---|---|---|
| plain float64 (1.1) | 100 % | 100 % | 1.1 ms | |
| gzip 1 + persisted free space | 59 % | 66 % | 7-8 ms | same |
| shuffle + gzip 1, float64 | | 56 % | 4.4 ms | same |
| **shuffle + gzip 1, float32 (built)** | | **31 %** | **2.6 ms** | rounded, below |
| shuffle + gzip 4, float32 | | 31 % | 3.1 ms | rounded |
| lzf / shuffle + lzf, float32 | | 48 % / 34 % | 1.8-2.0 ms | rounded |
| + no empty reference sides (C) | 59 % | 65 % | | same |
| + no `n_nominal` (D) | 55 % | 61 % | | same |

- **The built code on a copy of the whole LbL file** (2,655 cubes): converted in 9.4 s on a quiet machine (copy 6.9 s, compare 2.5 s; 29 s
  while the test suite ran), 626 MB -> 201 MB (32 %); hashes and counts identical, every mean equal to its float32 rounding. Whole-file `read_scan` 1.26 s (1.1) -> 2.97 s (1.2), best of 3: decompression, single
  thread (h5py has one lock). Reading float32 with `astype(float64)` inside h5py is faster than reading float32 and converting in numpy
  (0.54 vs 0.89 s for `mean`). Scaled to the 3,754-ROI stripe session: roughly 30 s -> 70 s, on the scan-results thread, not the GUI thread.
  A faster filter (lzf: 34 % instead of 31 %, reads ~1.5x faster) is the knob if this matters; reading only the ROIs shown is the step-2
  design in `scan_results_memory_design_2026-12-23.md`.
- One-ROI refresh of every cube, repeated: the file grew 1-4 MB once, then not at all (with persisted free space).
- The synthetic prototype of 2026-12-23 gave 29 % for gzip alone: its numbers were too regular. Real means compress to ~60 % as float64;
  float32 is what halves them again.
- **Not built (maintainer 2026-12-24): C** (store the reference side only where it is used; 0-1 % here, these are ring sessions, and gzip
  already squeezes all-NaN sides) and **D** (drop `n_nominal`, 4-5 %): both change the layout and every reader for little.

## float32: before / after on real data

`n_valid == n_nominal` etc. are untouched; only `mean` and `std` round. On both files:

- A stored value changes by at most 6.0e-8 of itself (median 2e-8); at most 1.6e-4 of its SEM (1/6,000 of the noise of the value).
- Absorbance (-log10 of the sample / reference pair): at most 4.6e-8 absolute, on values 0.04-0.43.
- **Sensorgram metric** (the app's `scan_trace.metric_trace`, absorbance, LbL session, all 2,655 cubes, every metric value compared):

| Fit / metric | ROIs | Largest change | Median change | Cube-to-cube noise (median ROI) | Largest / noise |
|---|---|---|---|---|---|
| polynomial / centroid | 160 | 0.008 pm | 0.001 pm | 120 pm | 7e-5 |
| polynomial / maximum | 160 | 0.015 pm | 0.002 pm | 197 pm | 8e-5 |
| Gaussian / maximum | 40 | 0.008 pm | 0.001 pm | 107 pm | 8e-5 |
| Voigt / maximum | 10 | 0.007 pm | 0.001 pm | 100 pm | 7e-5 |
| template / centroid | 40 | 0.018 pm | 0.004 pm | 102 pm | 2e-4 |

No trace gained or lost a gap (same NaN pattern). The rounding is four orders of magnitude below the noise of any trace.

## Tests

`tests/unit/test_lspri_analysis_scan_store.py` `FileLayoutTests` (new layout; float32 in, float64 out within half an ulp; refresh growth stops,
and fails without the persisted free space; both old layouts converted once with floats rounded and everything else kept; no second
conversion; a difference or a held file keeps the original). Room bound: `test_lspri_scan_local_staleness.py`
`test_bytes_to_add_bounds_the_growth_compressed_chunks_always_plain_ones_until_on_disk`. Comparisons of file content with a fresh scan now
compare with the float32 rounding of the fresh numbers (`as_stored` in `tests/integration/test_lspri_analysis_scan_task.py`), still bit for bit.
