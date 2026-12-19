# LSPRimaging Evaluation

Desktop app for evaluating LSPR (localized surface plasmon resonance) imaging datasets: a stack of wavelength-scan images captured across one or more spectral cubes (time points). Load a dataset, define ROIs, run a scan, and get per-ROI absorbance spectra with peak fits and sensorgrams (a fitted quantity over time, with the steps of the experiment plan).

Current version: see [`CHANGELOG.md`](CHANGELOG.md) (what changed for a user, release by release).

## What it does

- **Dataset**: loads a TIFF image stack (files named like `WL500Frame0.tif`, one per wavelength x spectral cube) or an OME-Zarr dataset. A TIFF stack can be exported to a sharded OME-Zarr dataset for much faster loading; an experimental plan and the refractive indices of the solutions can be imported.
- **Image tools**: rotate (Lanczos interpolation), flip, crop and pixel-size calibration; chromatic correction by registering every wavelength against a reference image; background removal (divide-only).
- **Selection and masks**: magic wand, select-by-value, brush, selection lock, Auto mask from a transient scan, Feature map (dirt, missing / extra nanostructure); masks exclude pixels from the analysis. Masks are stored in raw pixel space.
- **ROIs**: circle, rectangle and pixel-map ROIs, each with a rim or a linked reference ROI; circle arrays are found automatically (Find\*) or built by hand (Array\*); groups and a ROI table with per-step statistics.
- **Analysis**: a **scan** turns pixels into numbers per ROI, cube and wavelength (stored in `scan.h5` next to the session). It runs only when you press Update (Analysis tab; right-click for a complete scan); nothing recomputes by itself, and out-of-date numbers are marked. Spectra show polynomial, Gaussian, Voigt and template fits (optionally with the spectral correction of the tunable filter); Sensorgram shows the fitted quantity over time with plan-step statistics, drift baseline and bulk sensitivity.
- **Sessions**: your work is saved automatically per dataset and restored when you open it again. Raw data is never overwritten.

- **Getting numbers out**: every plot exports its data as CSV with a JSON record of the settings beside it (and figures as SVG); ROI table cells copy to the clipboard.

Not built yet: one results file for a whole analysis (the format is deliberately deferred; the plot exports above are the way out for now), dark-current subtraction, a command line. (Steps of the experiment plan are edited on the Sensorgram's plan bar.)

**Testing this app?** Start with [`TESTING.md`](TESTING.md): install, what to try, known limits, how to report a problem.

## Running

From the `LSPR-Suite` repo root (see the top-level README for the one-time install):

```powershell
lspri-evaluation      # this app directly
lspr-suite            # suite launcher (recommended entry point)
```

For VS Code "Run Python File", use [`run.py`](run.py) in this directory. In the app, **Help -> Getting started** walks through a first analysis, and every panel has a **?** button.

## Data layout

See [`DATA.md`](DATA.md) for the dataset kinds the app opens and where it writes its sessions, scan results and logs.

## For developers

- Rules for working on the code, architecture and invariants: [`CLAUDE.md`](CLAUDE.md); every design record and measurement is indexed in [`docs/README.md`](docs/README.md). Contribution rules: [`CONTRIBUTING.md`](CONTRIBUTING.md).
- File formats (every file the app writes, its schema version and the versioning rules): [`docs/format_versioning.md`](docs/format_versioning.md); words: [`GLOSSARY.md`](GLOSSARY.md); coordinate spaces (read before touching ROI code): [`docs/image_tools_coordinate_spaces.md`](docs/image_tools_coordinate_spaces.md).
- The app was rebuilt from scratch in 2026-09 to 2026-10 and replaced the original app on 2026-10-29; the original is kept as the git tag `legacy-final`.

### Tests

The tests of this app live in the umbrella repo's `tests/` folder, not here. Run them one file per process (all files in one process stalls):

```powershell
python tools/run_tests_per_file.py --pattern "test_*lspri*.py" --quiet
```

## License, citation and disclaimer

MIT License, Copyright (c) 2026 Tomáš Lednický — see [`LICENSE`](LICENSE). Free to use, also commercially. If you use this app to produce results in a publication, thesis or report, please cite it and name it in the acknowledgements. It is provided "as is" and is not validated for diagnostic or clinical use; the full disclaimer and the third-party licences are in the Suite's [`NOTICE.md`](https://github.com/lednicky-t/LSPR-Suite/blob/main/NOTICE.md).

This app is part of [LSPR Suite](https://github.com/lednicky-t/LSPR-Suite) — see that repo's `CITATION.cff` for how to cite it.
