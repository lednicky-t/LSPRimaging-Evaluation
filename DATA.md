# Data: what the app opens and where it writes

Keep datasets outside this repository; they can live in any folder. There is no default data folder and no environment variable. Open a dataset with **File -> Open Dataset...**. The app reopens the last dataset at start (Edit -> Preferences can turn this off), and File -> Session -> Recent Sessions / Find Sessions... reach earlier ones.

## What it opens

| Kind | What the folder holds | Notes |
|---|---|---|
| TIFF stack | one image per wavelength and spectral cube, named like `WL500Frame0.tif` (`WL<wavelength nm>Frame<cube>`; decimals allowed, case ignored) | `io/image_naming.py`; `WL0` is the dark frame (LED off): shown, never part of a spectrum |
| OME-Zarr | a `*.ome.zarr` folder, usually made by this app's export (Image panel -> Export) | much faster to load and scan than TIFF |
| Raw camera frames | `RawImage_<N>.raw` (20-byte header + uint16 pixels) with `EvaluationResults.csv` in the folder or the one above | wavelengths, cube times and pump notes from the CSV; incomplete cubes are skipped and reported (`docs/raw_camera_frames_2026-12-03.md`) |

Acquisition metadata (camera, illumination, cube times) is picked up by itself when present: `analysis/acquisition_metadata.json`, an `Experimental_data/` folder, `EvaluationResults.csv`, a native HDF5 measurement file or the older `measureing_times.csv` / `metaData.txt` pair nearby (`dataset/io.py` `_load_acquisition_metadata_sources`). It can also be imported by hand. The experimental plan (CSV) and the solutions' refractive indices (`RIs.txt`) are imported from the File menu.

## Where it writes

The images are **never written**. Everything derived goes into a `sessions` folder inside the dataset folder, so that folder must be writable:

```text
<dataset>/
  sessions/index.json                          which sessions exist, which one is active
  sessions/<YYYY-MM-DD_HHMMSS>/session/session.json   ROIs, groups, masks list, image corrections, plan edits, plot settings
  sessions/<id>/session/masks/*.png            the mask pixels
  sessions/<id>/session/session_as_read_<time>.json   only after a load that left parts out: the file as it was read (never deleted)
  sessions/<id>/.session.lock                  which running copy of the app has the session open (removed at quit; never packed)
  sessions/<id>/analysis/scan.h5               the scan: per cube, ROI, wavelength and side the pixel mean, STD and counts
  sessions/<id>/analysis/scan.previous.h5      the one backup kept when a scan no longer fits the ROIs
  sessions/<id>/analysis/sensorgram_traces.npz the fitted Sensorgram traces (a start-up speed-up only; safe to delete)
  analysis/                                    dataset-level sidecars (acquisition metadata, mask exports)
```

What each file holds and how its version is handled: [`docs/format_versioning.md`](docs/format_versioning.md).

Outside the dataset:

- App settings, window layout and remembered controls: `%LOCALAPPDATA%\lspr-suite\` (Windows), shared with the other Suite apps, one file per app.
- Logs: `logs/` in this app's folder (Help -> Open Log Folder). The newest sessions are kept.
- Plot exports and OME-Zarr exports: wherever you choose in the Save dialog.
