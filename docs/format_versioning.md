# Files the app writes, and how their versions work

> **Status: reference.** Kept up to date: the standing description of this topic. If it disagrees with the code, the code wins and this file is corrected.

Current reference (rewritten 2026-12-04; the earlier text described the original app's `roi_table.json` and processing profile, which no longer exist). The detailed field history of each format is in the code next to its version constant, and that code is authoritative; this page says what exists and the rules. Where the files sit: [`DATA.md`](../DATA.md).

## The rules (as practised)

- Every file carries a **schema name** and a **schema version** `MAJOR.MINOR` (HDF5: as attributes; JSON: top-level keys), plus the app name / version that wrote it and a UTC time where the format has room (`docs/schemas/hdf_standard.md` of the Suite for HDF5).
- **Minor** = additive: a new optional key or block, and the older reader simply ignores it. **Major** = breaking: older readers refuse the file.
- A reader **rejects** an unknown schema name or another major version with a clear message, and never guesses from the shape.
- **A file of a newer minor version is opened but never saved over** (sessions: `refuse_to_overwrite_newer_session`), so nothing the newer build stored is lost.
- A migration reads the old form and the next save writes the new one. Each step is described in a comment next to the version constant and covered by a test.
- **Every file the app writes goes through `atomic_files.py`** (temporary file, flushed to the disk, then renamed over the old one), so a crash or power cut leaves the old file or the complete new one (2026-12-17).
- **Raw images are never written.** A file the app cannot use any more (a scan that no longer fits the ROIs) is moved to a backup name, not deleted.
- The app version (`version.py` `APP_VERSION`, semantic versioning) is separate from every schema version. A release bumps the app version and records schema changes in `CHANGELOG.md`.

## The files

| File | Schema name / version | Owner (history in the comment beside the constant) | Notes |
|---|---|---|---|
| `sessions/<id>/session/session.json` (+ `masks/*.png`) | `lspri_rewrite_session` **1.25** | `storage/session.py` `SESSION_SCHEMA_VERSION` | one block per module (ROIs, groups, masks, geometry, chromatic, background, plan, RI, spectral correction, plot settings, position correction (1.22: optional, the applied per-cube shifts; none = off)); 1.23: `app_name`, `app_version`, `created_at_utc`, `saved_at_utc` at the top; 1.24 (2026-12-19): a ROI entry may hold `"ignored": true` (absent = not ignored; the ROI is left out of every calculation and display of numbers, `roi_ignore_design_2026-12-19.md`).; 1.25 (2026-12-19): `selection.hidden_types`, the ROI types switched off in the ROI table's Show filter (absent = every ROI shown; `roi_view_filter_2026-12-19.md`) Masks are PNGs in raw pixel space, versioned by file name. A load that leaves parts out keeps `session_as_read_<time>.json` beside it |
| `sessions/<id>/.session.lock` | none (JSON: pid, process start time, computer, app version, since) | `storage/session_lock.py` | not data: which running copy of the app has the session open; a stale one (process gone) is taken over; never packed |
| `sessions/index.json` | `lspri_rewrite_session_index` 1.0 | `storage/session_index.py` | which sessions exist and which is active |
| `sessions/<id>/analysis/scan.h5` | `lspri_scan` **1.1** (HDF5) | `analysis/scan_store.py` (layout in its docstring) | per cube x ROI x wavelength x side: mean, std, `n_valid`, `n_nominal`, `n_masked`; plus `cell_hash`, readable recipes and ROI layouts. A file that does not fit the ROIs / wavelengths / cubes is moved to `scan.previous.h5` and rebuilt. **`SCAN_ALGORITHM_VERSION`** (`analysis/scan_fingerprint.py`, now 1) is part of every cell hash: bump it when a change can alter a stored number, and every cell becomes out of date |
| `sessions/<id>/analysis/position.h5` | `lspri_position` **1.0** (HDF5) | `analysis/position_store.py` | the position check: groups `quick` and `full`, the last of each kept (since 2026-12-06 only `full` is written and shown; a `quick` group of an older file stays in it, unread by the window). Per measured frame (cube, wavelength): shift at the image centre, angle, reference -> frame 2x3 matrix, patches used, spread, match, sharpness, flags (bits, names in `flag_names`; only append), shift of each patch; per group the reference cube, patches, image size, geometry and engine parameters. Nothing reads it to change a number. A file that cannot be read is moved to `motion.previous.h5`. A result of another `ALGORITHM_VERSION` (`image_tools/position/engine.py`) or geometry is shown as out of date |
| `sessions/<id>/analysis/sensorgram_traces.npz` | `lspri_sensorgram_traces`, `CACHE_VERSION` 2 | `analysis/trace_disk_cache.py` | a cache, not a result: used only when the scan and the fit setup are identical (fit modules' source is hashed); safe to delete |
| `sessions/<id>/spectral_correction/spectral_correction.h5` | `lspri_spectral_correction` 1.0 (HDF5) | `analysis/passband_store.py` | the imported LCTF passband sweep |
| `sessions/<id>/derived_from.json` (exported datasets only) | `lspri_session_origin` 1.1 (1.1, 2026-12-17: `carried.position_correction_cubes`) | `storage/session_carry.py` | where a carried session came from |
| `analysis/acquisition_metadata.json` (dataset level) | `lspri_acquisition_metadata`, version 2 | `storage/workspace.py`, `format_versions.ACQUISITION_METADATA_VERSION` | camera, illumination, cube times, plan |
| Plot export: `<name>.csv` + `<name>.json` | `lspri_plot_export` **0.1, provisional** | `analysis/export_tables.py`, `storage/plot_export.py` | the data of a plot as drawn; full precision, units in column names, empty = no value. The JSON records app version, settings (formula, metric, statistics), spectral correction, out-of-date cubes. The format will change when the results export is designed |
| Session package `<dataset>_session_<id>_<time>/package.json` | `lspri_session_package` 1.0 | `storage/session_package.py` | one session folder copied byte for byte (caches left out) + the dataset's metadata and its source files; every file with size and SHA-256. Imported back as a new session (`docs/packages_2026-12-15.md`) |
| `sessions/<id>/imported_from.json` (imported sessions only) | `lspri_session_import` 1.0 | `storage/session_package.py` | which package, which source session and dataset, whether the dataset matched and whether results were taken |
| Dataset package `<dataset>_package_<time>/package.json` | `lspri_dataset_package` 1.0 | `dataset/packages.py` | the dataset's own files byte for byte (images, metadata sources, `analysis/`, all sessions) at their paths relative to a common base; `open_folder` says what to open; every file with size and SHA-256 |
| OME-Zarr export `*.ome.zarr` | OME-NGFF + `lspr` attributes | `dataset/io.py` | a converted copy of the images (sharded zarr v3), with ROIs, masks, chromatic correction and a citation note carried |
| App settings `%LOCALAPPDATA%\lspr-suite\lspri_eva_rewrite_settings.json` | `lspri_rewrite_app_settings` 1.1 | `storage/app_settings.py` | last dataset, theme, layout, remembered controls (`ui_state`) |

Not written any more: the original app's `measurement_backup.h5`, `roi_table.json` and `processing_profile.json`. They are described for old files only (`imaging_measurement_export_format.md`, marked historical); no importer exists, deliberately.

## Before changing a format

Check in with the maintainer first (root `CLAUDE.md`). Then: bump the version (minor or major as above), write the history comment beside the constant, add a load test for the previous version, and add a line to `CHANGELOG.md`. A change that can alter a number in `scan.h5` bumps `SCAN_ALGORITHM_VERSION` instead of (or as well as) the schema.
