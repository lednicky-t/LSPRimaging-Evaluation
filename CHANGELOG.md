# Changelog

This project follows a simple release log so format and workflow changes stay visible. It says what changed **for a user**; the reasons, design choices and measured numbers are in the dated records listed in `docs/README.md` (the per-feature record is `docs/rewrite_status_by_feature_2026-10-29.md`).

## 0.4.0 (2026-12-01): first stable release

The first release meant for everyone, after a month of work on top of 0.3.0 (167 commits). Sessions are saved as schema 1.17; sessions of older minor versions are read, and the app refuses to save over a session written by a *newer* version (it says so in the status bar). Results export is still not built (see "Not in this release").

### Added

- **Help**: Help -> Getting started (twelve short pages from opening a dataset to a result, each saying where to find the thing with the real keys); a **?** button in every panel header says what the panel is for and what its controls do (words in `panels/help_content.py`). Help -> Keyboard shortcuts: one table both binds every shortcut and builds the list, so the list cannot drift from the keys that work (matching is now exact: a few unusual modifier combinations that used to trigger a command no longer do; `docs/keyboard_shortcut_registry_design_2026-10-30.md`, section 8). Help -> About: the version, how to cite the software (copy button) and the license; OME-Zarr exports record how to cite the software in their `lspr` attributes (`NOTICE.md` of the Suite).
- **Spectral correction**: import the measured passbands of the tunable filter (File -> Import -> Spectral Correction...) and pick None, Centroid or Full profile in the Spectra ribbon (Full profile for the polynomial, Gaussian and Voigt fits); File -> Import -> Camera Response... weights the bands by the camera's spectral sensitivity. Nothing changes until you pick a mode; the scan and the images are never touched (`docs/spectral_correction_2026-11-20.md`).
- **ROI shapes, rims and links**: circle, rectangle and pixel-map ROIs; each has a *rim* (gap + thickness) or a linked *reference* ROI; "Rim as large as ROI", "Turn rim into linked reference", pixel-map ROIs can be moved; ROI > Circle / Rectangle fitted to the one selected blob. ROI copy / paste, Delete, Ctrl+D, Ctrl+A. The ROI table gained W / H / angle, Area, Type and rim columns, a Geometry / Simple toggle, wheel editing and cell copy / paste.
- **Arrays**: **Array\*** builds a manual array from the selected ROI(s) with a live preview; **Find\*** finds a circle array guided by ROIs (live preview); Auto rotate uses the same finder. The old Array group is gone.
- **Selection and masks**: a selection toolbar with a magic wand, select-by-value, brush, Modify selection, a selection lock and undoable selections; Threshold is live with Brighter / Darker; the **Feature map** (dirt, faint dirt, missing / extra nanostructure) makes a selection instead of mask pixels; image layers (Image / ROI / Ignore mask) with an active layer; mask commands in the image right-click menu.
- **Sensorgram and experimental plan**: drift baseline (Anchor points, or a Range with anchor steps), step statistics (mean, SD, SEM) in the ROI table with comparison columns, **Batch edit** of plan steps (shrink, offset, merge, split), Move step, "Select same label", plan-bar "Use as" menu; axis ticks, ranges, grid, x breaks, x zero and reference **guides** for the plots; legend order and draw order; plot export to CSV and layered SVG.
- **Bulk sensitivity and refractive indices**: the solutions' refractive indices are read from `RIs.txt` (editable table) and the measured S_bulk is compared with the prediction in a floating plot; **LbL series** plot (start step, steps per cycle, accumulated or per-cycle).
- **Signal map** on the Image panel (shift of an evaluation pair, S/N or one step's mean); **Motion check** and data-quality checks with a report window; Voigt fit; Spectra can show nm or eV.
- **Look and feel**: bright theme with legible icons, menus and tabs; one look for every pop-up menu; icons in every menu; side rails of the Image panel can be docked and rolled; the ROI resize cursor follows the Windows style.

### Changed

- **Faster**: Play at 4K from about 14 to about 30 frames per second; the Sensorgram, scan check and fits use batched smoothing and fit workers (a 21 s series now takes about 1 s); the ROI table paints quickly with hundreds of step columns; scan reading uses a bit-identical mean-only fast path; the Sensorgram's fitted traces have a disk copy so a relaunch does not fit again; start-up and quit are quicker (the app is usable in about 17 s on a large dataset and quits in well under a second); heavy jobs share the cores through Preferences -> Performance. Measurements: the dated records in `docs/README.md`.
- The Workflow panel was retired: File menu + Dataset Manager.
- ROI **position tuning** (lattice / compass search ranked by S/N) was built and then **removed**: on a real session its picks were not reproducible (`docs/roi_tuning_objective_vs_blob_2026-11-30.md`).

### Fixed

- Edit -> Undo/Redo no longer tries to refresh itself after its window has been closed; undo of a plan drag runs once, not once per mouse move.
- No more freeze after a mask edit; a blank ROI table after sorting while scrolled sideways; the chromatic landmark marks sit on the pixels they mark; ROI shapes drawn half a pixel off.
- The LbL and S_bulk windows no longer leave an empty frame on screen after the app has quit.
- A dataset whose images folder hung at opening opens again; the session autosave waits for running tasks instead of saving over their results.

### Not in this release

- Results export (the format is deliberately deferred until all functions are in); editable step manager; cube / ROI scope for Run and the background toggle; command line; pump-plan overlay.
- Temperature handling of the spectral correction.

## 0.3.0 (2026-10-29): the rewrite replaces the original app

LSPRi Evaluation was rebuilt from scratch (September to October 2026) and replaced the original app. It starts the same way (`lspri-evaluation`, or the Suite launcher). The original app is kept as git tag `legacy-final`; nothing else used it.

### What the app does now

- **Dataset**: TIFF stacks and OME-Zarr datasets; a TIFF stack can be exported to a sharded OME-Zarr (the export carries ROIs, masks, chromatic correction and mask pointers into the new coordinates); an experimental plan can be imported from a CSV file.
- **Docked panels**: Image, Histogram, ROI table, Spectra, Sensorgram, Workflow and Log; the layout and every control you change are remembered between runs; Edit -> Undo/Redo; Edit -> Preferences (including how many CPU cores heavy jobs may use).
- **Image tools**: crop, rotate (Lanczos interpolation), flip and pixel-size calibration; chromatic correction with automatic landmarks; background removal (divide-only); mask editing (threshold, local contrast, morphology, eraser, ROI-feature detection, transient scan with Auto mask) with a preview of the pixels a tool would change.
- **ROIs**: circle arrays are detected automatically (spot-size scan, lattice fit), grouped and edited in a ROI table; Auto crop to the ROI lattice.
- **Analysis**: a scan turns the pixels into numbers per ROI, cube and wavelength (stored in `scan.h5`); Spectra shows them with polynomial peak fits (several fit-window modes) and Sensorgram shows them over time with plan-step statistics, a baseline band and mask marks.
- **Sessions**: your work is saved automatically per dataset and restored when you open it again.

### Removed or not carried over

- The original app's results file (schema 7, "measurement file") is retired; a new export format is deliberately deferred until all functions are in.
- The original app's UI-scale setting, workflow notes and shortcuts dialog (the shortcuts list now exists again as Help -> Keyboard shortcuts, see above).
- The old analysis engine (it was never started by any button).

## 0.2.0 and earlier: the original app (git tag `legacy-final`)

The entries below describe the original app and are kept as written. Their old "Planned" list (ROI-pair model, versioned ROI JSON schema) was never built that way.

## 0.2.0

### Added

- Fully automatic circle-array ROI detection: infers diameter, rows, columns,
  and spacing directly from the image (`processing/roi_array_geometry.py`,
  scale-space blob detection + lattice recovery), and sizes the reference
  ring automatically to match the sample circle's area. Denoises before
  detection so it holds up under realistic sensor noise, not just clean
  synthetic images. Refuses and explains why (via new per-stage diagnostics)
  rather than guessing when no confident periodic array is found.
- One-click histogram highlight-range auto-detection ("wand" tool in the
  ROI tools row): finds the darker ROI population in the reference image's
  bimodal histogram and sets the highlight range automatically
  (`processing/roi_histogram.py`).
- Editable "Highlight [min, max]" readout under the histogram - the
  intensity range can now be typed directly, not only dragged.
- Reorder-by-column tool alongside the existing reorder-by-row: numbers ROIs
  top-to-bottom within each column, left column to right column.

### Changed

- Circles/Rectangles/Freehand in the ROI editor are now vertical accordion
  sections (matching the Image tools/Analysis panel style) instead of
  horizontal tabs.
- Renamed the grid-based ROI detector "Semi-automatic" throughout its
  tooltips/help text, to distinguish it from the new fully automatic finder.

### Fixed

- Semi-automatic detection silently finding 0 ROIs when the histogram
  highlight range didn't cover the sample intensities - the wand tool and
  clearer status messaging address the underlying cause.

### Added (carried over from Unreleased)

- ROI editor branch plan documented in `docs/roi_editor_branch_plan.md`
- Versioning and repo practice guidelines in `docs/versioning_and_repo_practices.md`
- CONTRIBUTING guide and pull request template scaffolding

## 0.1.0

- Initial documented application series
- Circular spot workflow with per-spot ROI evaluation
- Spot table import/export and processing profile persistence
