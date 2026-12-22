# Raw camera frames as a dataset (2026-12-03)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

A run saved as one `RawImage_<N>.raw` per frame plus `EvaluationResults.csv` opens with **File > Open Dataset** like a TIFF
stack, and converts with the ordinary OME-Zarr export. Nothing in the source folder is changed except that sessions go
into its `analysis/`, as for a TIFF stack.

## Format

- `.raw`: 20-byte little-endian header (width u32, height u32, bytes/pixel u16, bit depth u16, camera frame counter
  u64), then width x height u16 pixels, row by row. Example run: 1440 x 1080, 10-bit.
- n LEDs (16 in the example): cube = (N-1) // n, LED = (N-1) % n.
- `EvaluationResults.csv`: one row per (cube, ROI pair). Used: `BlockIndex` (= cube), `Wavelengths` (one per LED, capture
  order), `ElapsedSeconds`, the first `Timestamp`, `PumpStepId` / `PumpStepComment`. The other software's results
  (`EvalValue`, `Absorbance`) are not imported.

The maintainer's MATLAB scripts are not the reference for wavelengths: `ImageAnalysisGUI_V24.m` hard-codes a list that
differs from the CSV by up to 21 nm. Decision (2026-12-03): the CSV is used, and is required.

## Code

| What | Where |
|---|---|
| Header and pixels (numpy only, used by viewer, scan and export processes) | `raw_frame.py` |
| Folder to `ImageDataset`: cube / wavelength, skipped and refused | `dataset/raw_stack.py` |
| Wavelengths, times, pump notes | `io/evaluation_results_csv.py` |

Metadata search order: sidecar, `Experimental_data/`, `EvaluationResults.csv` (folder or its parent), then the native `.h5`
and legacy searches. The export copies the CSV into `Experimental_data/`. Manual **Import metadata** recognises it by its
header row.

## Skipped or refused

- Cube without all n images: skipped, cube numbers kept (maintainer, 2026-12-03). Said in the log and the load message.
  Reason beyond "no full spectrum": the OME-Zarr loader makes a record for every (cube, wavelength), so an image that was
  never written reads back as zeros. **That also applies to a TIFF stack with missing files and is not fixed here.**
- File of the wrong size: ignored, so its cube is incomplete.
- Camera frame counter minus N not constant: run refused, first offending file named. Only the end files are read (plus a
  halving search on a mismatch); this assumes the counter rises by at least 1 per file number. A counter that wraps
  (16-bit GigE block IDs wrap at 65535, i.e. after 4096 cubes of 16) would also be refused; not seen yet.
- No `EvaluationResults.csv`: refused.

## Times

Measured on the example run (1161 cubes, 72 min):

| | `ElapsedSeconds` | `Timestamp` |
|---|---|---|
| step between cubes | 3.1999 s, SD 0.3 ms | median 3.73 s, 2.98 to 7.71 s |
| behind `ElapsedSeconds` at cube 32 / 500 / 1160 | - | -0.2 / 99 / 625 s |

The raw files' modification times agree with both for the 33 cubes that are in the example folder. `ElapsedSeconds` starts at
2.9999 s = 15/16 of a cube step, so it is read at a cube's last LED. **The app uses `ElapsedSeconds`**; `Timestamp` of the
first cube only places the run on the calendar (start = Timestamp - ElapsedSeconds). That `ElapsedSeconds` is a camera clock
and `Timestamp` a processing time is an inference from these numbers, not from the acquisition software's source.

Every image of a cube gets the cube's one time, so a cube's time in the app is its last LED's (3.0 s later than its first).
Possible later: per-image times 0.2 s apart (assumes even spacing).

## Checked on the example folder

- Absorbance recomputed from the raw files (cubes 0 and 10, approximate ROIs) matches the CSV's 15 values, median best-match
  RMS 0.0006; they correspond to LEDs 0..14, the CSV has no value for the 16th. All 16 are loaded.
- All 512 loaded planes are identical to the MATLAB converter's reading; so are the planes after OME-Zarr export (uint16),
  with the same times.
- Load 2.6 s (CSV 133 MB, 2.2 s of it); export of 32 cubes 11.6 s, 818 MB of images from 1593 MB of raw.
- Not checked: the full 18,576-file run, pump notes from a real file (empty in the example), the GUI by eye.

## Known limits

- **Import metadata** with this CSV parses it on the GUI thread (~2 s), like the other manual imports.
- Opening the folder reads the CSV every time (no sidecar is written automatically).
