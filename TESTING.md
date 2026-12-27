# Testing LSPRimaging Evaluation

Thank you for testing. This page says how to install the app, what to try, what is known not to work yet, and how to report a problem so it can be fixed.

Version under test: **0.5.0** (Help -> About shows it). Please make sure every tester uses the same build. Sessions written by this version cannot be fully read by older versions.

## 1. Install

1. Download `LSPR-Suite-Portable-<version>.zip` from the Releases page of [LSPR Suite](https://github.com/lednicky-t/LSPR-Suite/releases), or use the copy you were given.
2. Unzip it anywhere you can write to, such as Documents or an external drive. Avoid `C:\Program Files`.
3. Start `LSPR Suite Launcher.exe` and press **Launch** on the **LSPRimaging evaluation** card.

The "Installation Guide.md" inside the folder explains the Windows SmartScreen warning, updates and uninstalling. You do not need to install Python.

## 2. Your data is safe, but the dataset folder must be writable

- The app **never changes your images**. Everything you make goes into a `sessions` folder that it creates inside the dataset folder. That covers ROIs, masks, settings and the scan results (`scan.h5`).
- If the dataset is on a read-only drive, copy it somewhere writable first.
- It is safest to test on a **copy** of a dataset, not on the only copy of an important measurement.

## 3. What to try

Use a dataset you know well, so you can tell whether the numbers make sense. Help -> Getting started walks through every step. Each panel's **?** button explains what that panel is for.

1. **Open** a TIFF stack (`WL500Frame0.tif`, ...), an OME-Zarr dataset or a raw camera run (`RawImage_N.raw` + `EvaluationResults.csv`) with File -> Open Dataset. Import the experimental plan and `RIs.txt` if you have them.
2. **Correct the image**: rotate, crop, chromatic correction (Run), background removal.
3. **Mask** dirt or defects: wand, brush, Auto mask, Feature map.
4. **Make ROIs**: draw circles or rectangles, use Find\* or Array\*, use rims or linked reference ROIs, make groups.
5. **Update** (Analysis tab: it scans what is out of date; right-click for a complete scan), then look at **Spectra** and the **Sensorgram**. Try the different fit methods and metrics, and compare them on the same steps.
6. **Plan steps and statistics**: step means in the ROI table, the drift baseline, S_bulk, LbL series, and the column plot.
7. **Export** a plot (CSV + JSON beside it, or SVG) and open the CSV in your usual software.
8. **Close and reopen** the app. The same session should come back, and File -> Session -> Recent Sessions should list it.

Things we especially want to hear about:

- A number that looks wrong, or that differs from what you get another way.
- Anything slow. Please say how slow, what you were doing and how big the dataset is.
- A control that does something other than what its label says.
- Wording in the help or the menus that you had to guess at.

## 4. Known limits in this version

- **No results file yet.** Get numbers out through the plot exports (CSV) and by copying cells from the ROI table. A full results export is planned.
- **No dark-current subtraction.** Absorbance is `log10(I_reference / I_sample)` from the raw means. The 0 nm dark frame is left out of the spectra, but it is not subtracted.
- **The shift in nm depends on the method.** Different fit methods and metrics scale the same real shift differently (for example, a cubic polynomial maximum can report about 2 nm for a 1 nm shift). Always state the fit method, window and metric with a number.
- There is no command line, and no separate step-manager window: steps are edited on the Sensorgram's plan bar (Experimental plan tab) and the solutions' refractive indices in File -> Dataset Manager.
- **Screen readers** (such as Narrator) are not told which rows of the ROI table are selected. The table keeps its own selection, so that large sessions stay fast.
- Rarely, the app may show a crash message when it closes. Your session is saved before this happens. Please report it anyway.

## 5. How to report a problem

Open an issue at [LSPR Suite -> Issues](https://github.com/lednicky-t/LSPR-Suite/issues) using the **Bug report** form. If you don't use GitHub, send the same information to the person who gave you the build. Include:

1. **Version**: Help -> About.
2. **What you did, what you expected, what happened.** A screenshot helps.
3. **The log file**: Help -> Open Log Folder opens it. Attach the newest `lspri-*.jsonl` file, and the `lspri-*.fault.log` file with the same name if there is one. Logs contain file paths and timings, never image data.
4. **The dataset**: its kind (TIFF, OME-Zarr or raw frames), its size (cubes x wavelengths, image size) and roughly how many ROIs you had. Do not attach the data itself unless we ask.
5. If a number looks wrong: the ROI, the cubes, the fit method / metric / window you used, and the value you expected.

Help -> Log Console (Ctrl+Shift+L) shows warnings and errors while you work. Copy them into the report if they appear.
