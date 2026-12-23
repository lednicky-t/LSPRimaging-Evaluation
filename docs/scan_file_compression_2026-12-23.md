> **Status: open.** Measured 2026-12-23, nothing built. Making `scan.h5` ~3x smaller without changing a number; awaiting approval (it changes how the file is stored).

# Smaller scan files: measurements

## What the file holds now

`lspri_scan` 1.1, uncompressed, one chunk per cube: per cube x ROI x wavelength x side, `mean` and `std` (float64) and `n_valid`,
`n_nominal`, `n_masked` (uint32): 28 bytes per slot. LbL TIFF session (2,921 cubes x 3,754 ROIs x 26 wl): **~16 GB** when fully scanned.

Measured on that session's file (60 cubes sampled, read-only):

- **Every ROI's reference side is NaN** (stripe layout: reference ROIs are scanned as their own region, the sample ROIs have no ring): half
  the file. In a ring session only the reference ROIs' reference sides are empty.
- `n_valid == n_nominal` in 99.94 % of slots, `n_masked == 0` in 96.5 %, `n_nominal` identical in every sampled cube; largest count 207.
- float32 would change a mean by <= 6e-8 of its value; its SEM is 4.5e-4 to 1e-3 of it (rounding < 1e-4 of the noise).
- zlib level 1 on one real cube: mean 48 %, std 53 %, counts 1-5 % of raw.

## Prototype (synthetic cubes with those statistics, `ScanStore`-like writes)

Quiet machine, 32 cubes of 3,754 x 26 x 2:

| Storage | Size | Write / cube | Load / cube | Growth per one-ROI refresh of every cube |
|---|---|---|---|---|
| plain (now) | 100 % | 13 ms | 4 ms | 0 |
| gzip 1 | 29 % | - | - | +15 MB **every time** (the reason compression was removed) |
| gzip 1 + persisted free space (`fs_strategy="fsm", fs_persist=True`, `libver=("v110", "latest")`) | **29 %** | 78 ms | 14 ms | 5.5 MB once, then 0 |
| shuffle + gzip 1 / gzip 4 | 32 % | slower | slower | as above |

- With persisted free-space tracking HDF5 reuses the space of a rewritten chunk across openings: the file stops growing.
- Write 78 ms per cube on the writer thread, against ~480 ms per arriving cube (LbL zarr scan): no effect on scan time expected.
- Load: ~14 ms per cube (~40 s for 2,921 cubes, single thread) vs 4 ms plain from cache; from a USB drive, reading 3x fewer bytes offsets most
  of it. To be re-measured on the real drive.
- Shuffle does not help here; float32 (lossy, a science change needing a before/after comparison) would add little after compression: not proposed.

## Proposal (if approved)

New files are made with gzip 1 + persisted free space; the arrays and the schema stay as they are (`lspri_scan` 1.1, readers unchanged:
h5py decompresses by itself). `prepare` stops converting compressed files to plain (`_convert_to_uncompressed`), and converts plain files to
compressed instead, once, with the same copy-compare-swap. Existing tests of "constant file size on refresh" are kept, with the one-time slack
allowed. Open: readers need HDF5 >= 1.10 (MATLAB about R2021b or later) because of the free-space setting.
