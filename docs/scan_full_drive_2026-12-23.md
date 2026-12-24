> **Status: reference.** Built 2026-12-23. Why a scan checks the drive first, and how a full drive is reported.

# A scan on a full drive

## What happened

LbL OME-Zarr session (`sessions/2026-12-23_163051`, 1,973 cubes x 3,754 ROIs x 26 wavelengths), Update after 30:34:

> Analysis scan: FAILED after 30:34 - Unexpected error: Can't decrement id ref count (unable to extend file properly)

The log (`logs/lspri-20261223-173345-29832.jsonl`) held the real cause in a separate "unraisable exception" line from the writer thread:
`errno = 28, 'No space left on device'` while writing one cube chunk (1,561,664 bytes) at offset 10.64 GB of `scan.h5`. Drive E: had 0 bytes
free. 1,931 of 1,973 cubes were done; the whole file would have been ~10.9 GB.

The file was then **unreadable** (h5py: "truncated file: eof = 10640053496, stored_eof = 10643957864"). The crash-safe write order of
`scan_store` protects against a cube being half written, not against HDF5 being unable to finish the file itself, so all 30 minutes were
lost. The damaged file was deleted with the maintainer's approval.

## What the app does now (`analysis/scan_disk_space.py`)

1. **Before the first cube**: `ScanStore.bytes_to_add(run_plan)` counts the chunks of the run's cubes that the file does not hold yet,
   from HDF5's chunk index (~35 ms for 9 arrays x 1,973 chunks). This was exact while the file was uncompressed. Since schema 1.2
   (2026-12-24, `scan_file_compression_2026-12-23.md`) the per-cube arrays are compressed and a rewritten chunk can move, so every compressed
   chunk the run writes counts at its largest compressed size: an upper bound (`growth_bound_bytes`). The run is refused when the drive has
   less than that plus `SPARE_BYTES` (256 MiB, for HDF5 bookkeeping, autosave and the Sensorgram trace cache): "Not enough space on E:\ for
   the scan file: this run adds up to 10.9 GB, ... Nothing was scanned." Pinned by
   `test_bytes_to_add_bounds_the_growth_compressed_chunks_always_plain_ones_until_on_disk`, which counts by hand and checks the real growth.
2. **After a failure**: `ScanTask` runs the whole task through `_naming_a_full_drive`. An error raised while the drive has less than
   `SPARE_BYTES` free, or whose chain says `ENOSPC` / "No space left", becomes `ScanDiskFull` (an `OSError`): "Drive E:\ is full (0 MB
   free), so the scan file could not be written and may be damaged. Free some space, then click Update again." The original error stays
   attached (`raise ... from`), so the log keeps HDF5's text. This also covers making the file (`prepare`: carry-over, conversion).

## Not done (possible later)

- Something else can still fill the drive during a long run. Only preallocating the file (HDF5 `ALLOC_TIME_EARLY`) would rule that out;
  it writes the whole file (fill values) when it is made, ~1 min for 11 GB on a USB SSD. Not built.
- A file left unreadable by a full drive is still moved to `scan.previous.h5` at the next Update (the one-backup rule), where it holds its
  space although it cannot be read.
