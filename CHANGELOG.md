# Changelog

This project follows a simple release log so format and workflow changes stay visible. It says what changed **for a user**; the reasons, design choices and measured numbers are in the dated records listed in `docs/README.md` (the per-feature record is `docs/rewrite_status_by_feature_2026-10-29.md`).

## Unreleased

Sessions are saved as schema **1.27** (1.21: persistent masks from their frame; 1.22: the position correction; 1.23: which app version wrote the file, when the session was created and when it was last saved; 1.24: ROIs left out of the numbers (Ignore); 1.25: the ROI table's Show filter; 1.26: the measured area of a padded export; 1.27: the LbL fit's options). Older sessions open unchanged (the same mask on every frame, no recalculation). The 0.5.0 build opens a 1.21 (or newer) session with a warning, applies a mask that starts inside a cube from the start of that cube, and will not save over it.

### Added

- **LbL fit per ROI** (layer-by-layer series): each sample ROI's step means are fitted with one saturating exponential, B + A (1 - exp(-n / tau)),
  and give **S0 = A / tau** with its uncertainty. The ROI table has an **S0** step column (a mark for flagged fits; hover the header for how
  many are flagged: not levelled off, at a limit, poor fit); the Signal map can show S0. A **Fitting** section in the LbL series window's
  ribbon sets the fit window, limits, weighting and flag thresholds (red = cannot be used, not applied; each change is one undo step) and
  draws the **fitted curves** dashed over the ROI lines. A group's S0 is the mean of its ROIs' fits, never a fit of the averaged curve. The
  options are saved in the session; Save data writes an `lbl_fits` table with them. Fits run in the background, only while the S0 column or
  the curves are shown.
- **Smaller scan files** (`scan.h5` schema **1.2**): about a third of the size (a 16 GB file would be ~5 GB). The pixel means and STDs are
  stored as float32 and compressed; a Sensorgram value moves by at most 0.02 pm, far below its noise. An existing scan file is converted once at
  the next Update (it keeps its results, nothing is scanned again). Reading a scan file outside the app now needs HDF5 1.10 or later (MATLAB
  R2021b or later). On a nearly full drive the space check before a scan is more careful than before ("adds up to"). The conversion shows
  its progress and can be stopped (the old file is kept).
- **Faster start-up with a large scan file, much less memory**: the app no longer holds the whole scan file in memory (twice: as read and as
  paired). It reads it in blocks and keeps only what the plots draw; the Spectra error bars are read for the cube shown. On the LbL session
  (1,973 cubes x 3,754 ROIs) that is ~2.3 GB instead of ~17 GB, and reading plus pairing goes from minutes (the machine was swapping) to
  under a minute; the out-of-date check runs while the view is built instead of after it, and the file is unpacked on several cores.
  Measured: start-up 5 min 38 s -> under 2 min. The numbers shown are the same bytes as before. The Sensorgram's saved traces (`sensorgram_traces.npz`) are made once
  more at the first start after the update. If a scan rewrites the cube that Spectra is showing, its error bars are left out until the
  rewrite has finished, with a note saying why.
- **Faster pairing with several linked references**: a session whose samples are each linked to several reference ROIs (stripes) spent
  minutes after start-up and after every scan combining them; now 3-5x faster. The numbers are the same (pooled standard deviations within
  5e-12, far below what the file stores).
- **Scan file in the Sensorgram's title row**: the scan file's path and size next to the panel title (hover the size for cubes saved, ROIs,
  wavelengths and format). Right-click the path to open its folder or copy it; the dataset path in the menu bar has the same right-click menu now.
- **Chromatic stability window, two more columns**: the worst point inside the area both cubes' landmarks cover (with that area's share of the
  image; outside it the fits extrapolate), and each cube's median difference to the other cubes; the headline names the cube most unlike the
  rest, which may be the reference itself. The verdict and the older numbers are unchanged.
- **Extend a persistent mask to the start of its cube**: a mask drawn from the reference wavelength on can be made to cover the cube's
  first wavelengths too (Mask row right-click on the marker, or right-click on the image in the Mask tab; Ctrl+Z undoes).
- **Position check density**: right-click the Position button to measure one frame in every N (default 5; 1 = every frame), spread evenly in
  recording time, every cube kept. Under the number: how many frames that is, the time between two measured frames, and about how long the run
  takes on this computer. Remembered between launches.
- **Position check, rebuilt** (it was called the image motion check; now in the **Corrections** tab, formerly Chromatic, beside the chromatic correction: chromatic changes with wavelength, position with time). One click measures every frame against the same wavelength of the reference cube (the reference frame's cube, the one the chromatic correction's Run uses too); right-click also opens the results. The position window shows the x and y position of every cube (**Per cube**, with the drift limit as two dashed lines) or the range and jitter of each experiment step (**Per step**, with their limits), in pixels or micrometers (double-click an axis label), with the Sensorgram's experiment-step bar. Its state (running, out of date, failed) is in the window title. Results are saved in the session (`analysis/position.h5`; an older `motion.h5` is not read: run the check again). Nothing is corrected yet, and no scan result changes. It replaces the old per-step phase-correlation report.
- **Range** (slider ribbon, between Dark background and Slideshow; also in the sliders' right-click menu): From - To for cubes and wavelengths. The sliders then show only that stretch and Play stays in it. The **Export** tab's new Range switch exports only that part (the dark frame is always kept; cube numbers stay). The scan reads everything unless **Follow the cube range** is ticked in the Update button's right-click menu: then Update and Complete scan read the cubes of the range only (always every wavelength); results of other cubes are kept.
- **Update and Complete scan cover the selected ROIs** (with their linked reference ROIs, and the neighbouring ROIs your edit of them put out of date); with no ROI selected, all of them. The button's tooltip and menu say when a scan is limited.
- **Right-click anywhere on the image while the Mask tab is open**: Mask > Convert to selection, Delete mask (this frame only / from this frame on, as the Scope buttons show; Ctrl+Z undoes) and Clear whole mask.

### Changed

- **Much faster with thousands of ROIs** (measured on the LbL session, 3,754 ROIs, 1,973 cubes):
  - start-up: reading and pairing the scan results ~27 s -> ~13 s (the next block is paired while the file is read), a 0.6 s pause at
    every start-up gone (the info bar's Time / Plan marks are icons now), the app settings file is written without holding up the window;
  - ROI table: no more 32-42 s freezes after start-up (step column decimals), selecting 1 ROI ~0.5 s -> instant, select all 12-18 s at
    start-up -> instant, opening the groups 3 s -> 0.6 s, scrolling draws only what comes into view, Ctrl+A no longer waits ~2 s;
  - Spectra with ~2,000 ROIs: first drawing 11.7 s -> 0.5 s, cursor steps 0.9 s -> 0.15 s; first preparation 11.6 s -> 3.2 s; SVG export
    of 500 ROIs 72 s -> 4 s;
  - Sensorgram with ~140 lines: redraw roughly halved; no stall for the out-of-date marks (they took up to 2 s per redraw);
  - Image: a click on the image 0.4-0.9 s -> instant; wavelength Play with reference ROIs shown redraws the overlay ~4x faster; ROI labels
    on / off 1.75 s -> about 0.2 s, and pan / zoom with labels on no longer redraws every label (0.5-0.8 s -> ~30 ms);
  - step columns with groups 18 s -> 2.5 s;
  - Spectra drawn dashed or dotted with ~2,000 ROIs: each redraw ~2.3 s -> ~0.3 s. Dashed and dotted lines are now 1 px wide with longer
    dashes and gaps; the former 1.5 px lines are an option in the View menu ("Thick dashed and dotted lines"), slow with many ROIs.
  - LbL series, S_bulk and column plot windows: lines start 1 px wide, as in the Sensorgram (zoom with 136 lines ~0.57 s -> ~0.12 s per
    wheel step); a wider line set in Points & lines is drawn faster than before (~0.35 s). The LbL window draws again ~35 % faster
    (136 lines: ~0.21 s -> ~0.13 s), after a look change or new Sensorgram numbers. The Sensorgram's points and marks and the Spectra
    points and markers no longer draw their marker shapes again at every redraw (Sensorgram with dots ~25 % faster, Spectra with 40 ROIs
    ~20 %), and no longer pile up copies of them in memory.
  - Opening the LbL series or S_bulk window, or switching the step table on, no longer computes the whole Sensorgram again: the
    numbers per step are worked out for the lines already drawn (136 lines: ~2.2 s -> ~0.1 s), the same to the last digit.
  - Image panel with thousands of ROIs: zooming with the wheel about twice as fast (3,754 ROIs with references shown: ~0.19 s ->
    ~0.08 s per notch), and panning faster on a scaled display (~0.29 s -> ~0.18 s per step at 200 %). While the view moves the ROI
    outlines are drawn 1 px thin; they are back at their width as soon as it holds still.

  Every number shown is the same as before, except where a line below says otherwise.
- **Template shift traces change in the last digits**: the reference spectrum is now made from the reference cubes alone (faster); its
  values move by at most 2e-16 and the Sensorgram's template shift by at most 9e-9 nm, far below its noise. The Sensorgram's saved traces
  are made once more at the first start after the update.
- **Group step values in the ROI table can differ in the 16th digit** (at most 9e-16, 411 of 9,235 on the LbL session): the groups' step
  values are now worked out in one batch, which adds in another order.
- **Spectra with more than 50 ROIs draws one item per colour**: where lines of different colours cross, they are stacked by colour, not by
  ROI. Up to 50 ROIs, and in an SVG export, every ROI is drawn on its own as before.
- **Clicking a group header in the ROI table also highlights its member rows.**
- **The LbL and S_bulk windows' Auto legend follows the Sensorgram's limit** on how many lines it names (Show still names every line).
- **ROI labels at a display scaling of 125-175 %**: the dark outline around the label text is drawn at whole screen pixels, up to half a
  screen pixel thinner or thicker than before; at 100 % and 200 % labels look exactly as before.
- **An OME-Zarr export shows only the measured image, not its padding.** An export with "Grid aligned to the ROIs" stores empty pixels
  before the image so its chunks line up with the ROIs; they no longer appear as a no-data border, and the image's (0, 0) is its first
  measured pixel. A session made before (schema 1.25 or older) is moved onto the measured image once when it opens: ROIs, masks,
  chromatic and position corrections, the crop and the measurement anchors keep their place on the sample. The file as it was is kept
  (`session_before_grid_move_<time>.json`), a message says so, and the scan needs one Update. Sessions are saved as schema **1.26**.
  With background removal on, the numbers of ROIs near the top / left edge change slightly (the binning now starts at the image edge;
  LbL session: median 52 ppm in the sample / reference ratio, up to 1.9 % at the first wavelength within 36 px of the top edge).
- **Background removal leaves out the image border that not every wavelength sees.** A short wavelength images a slightly smaller area,
  so a long-wavelength frame has a border (all four sides, up to ~10 px at 720 nm) that the ignore mask cannot cover. With the chromatic
  correction on and "Exclude mask" on, the background estimate now leaves that border out (2 px to spare); the image, the ROIs and the mask
  are untouched. No switch: it follows the chromatic correction, shown by a λ icon in the Background tab (hover for what it does). Near-edge
  ROIs change (up to 5.6 % at 720 nm on the LbL session, interior ROIs unchanged), so cells computed with "Exclude mask" on read as out of date
  once. An export padded to the ROI grid counts its border from the first measured pixel, not from its no-data padding.
- **The Image cursor follows the pointer outside the frame**: with the pointer beside the image (still over the panel) the crosshair stays on
  the nearest edge pixel and reads it, instead of stopping a few pixels inside the edge.
- **The background view no longer draws over the no-data border** of a padded export (it looked larger than the frame); the no-data checker
  stays visible in that view and no longer stays hidden after leaving it.
- **"Out of date" is shown per ROI.** Spectra dims and names only the affected ROIs, each Sensorgram line has its own grey diamonds, and the Update button answers for the selected ROIs (its tooltip says if others need scanning too).
- **Adding, deleting or reordering ROIs keeps the results of the other ROIs** (before: everything was scanned again). Not possible when background removal leaves the ROIs out of its estimate: then every number depends on every ROI.
- **A persistent mask starts at the frame you draw it on** (before: at the start of that cube), in recording order (image time stamps, otherwise ascending wavelength). A cube can hold several.
- **The Scope buttons (Mask and ROIs) show what the frame / cube on screen has**; clicking the other button converts it (one undo step). Where there is nothing of its own, they show your choice for the next edit. Converting an individual mask to persistent replaces a persistent mask starting at that frame.
- The wavelength Mask row also marks where persistent masks start; its right-click menu converts both ways.

### Fixed

- **A dataset whose list of sessions (`sessions/index.json`) could not be read opened with the previous dataset's ROIs, masks and settings still in place, and changes were saved into the previous dataset.** It now opens with no session, says why, and saves nothing until the file is repaired.
- **File > Import metadata no longer reopens the session** (which cleared Undo and stopped a running scan).
- **Parts of a session that cannot be read are no longer lost without a word.** A ROI, mask or other part the app cannot read is still left out so the rest opens, but a message lists them, and the file as it was read is kept beside it (`session/session_as_read_<time>.json`) before the next save writes the session without them.
- **Editing is paused while a session loads** (the panels and the Edit, Import and Export menus are greyed for those seconds): anything done meanwhile used to vanish when the load finished.
- **Two copies of the app on the same session no longer overwrite each other.** The second one is told who has the session open and offered a new session, or the session read-only (for a copy on another computer, which cannot be checked: also taking it over).
- **A session that is not being saved now says so for as long as that is true** (a red "Session not saved" on the status bar, the reason in its tooltip): a session open elsewhere, one that could not be read, one saved by a newer version (now opened read-only).
- **Closing the window when the session could not be saved now asks** (Retry / Close without saving / Cancel) instead of showing the failure on a closing window.
- Session files, mask images, the list of sessions and settings are now flushed to the disk before they replace the old ones, so a power cut cannot leave them empty.
- A list of sessions written by a newer version is no longer rewritten (and cut down) by this one; a list that marks no session as open opens the newest one instead of none.

- **Export > Skip excl.** did nothing. It now leaves the cubes and wavelengths marked Ignore out of the export (a shorter stack that keeps its own cube numbers). If you had switched it on before, your exports get shorter now.
- A session of an exported dataset whose cube numbers do not start at 0 opened on a cube that is not there.
- A Persistent edit on a frame with an individual mask was not visible there and carried the individual mask's pixels on to other frames.
- **Position check** (then called the image motion check) (Analysis tab) gave wrong numbers at common image sizes (for example 1440 x 1080): the first image of each step was faded towards its centre a little more with every cube, which raised the reported jitter. Run the check again where you rely on it. Scan results are not affected.

## 0.5.0 (2026-12-04): first version for testers

New features and a much faster scan since 0.4.0. Sessions are saved as schema **1.20**. A 0.4.0 build opens a 1.18+ session without its chromatic correction and will not save over it, so **everyone testing should use the same build** (see `TESTING.md`).

### Added

- **Raw camera frame runs**: a folder of `RawImage_<N>.raw` files with `EvaluationResults.csv` opens with Open Dataset like a TIFF stack and converts with the ordinary OME-Zarr export. Incomplete cubes and files of the wrong size are skipped and reported; a jumping frame counter or a missing CSV refuses the run (`docs/raw_camera_frames_2026-12-03.md`).
- **Plot selected columns** of the ROI / Groups table: a chart button opens a window that follows the column and ROI selection; points / lines or histogram; Selected, All or Groups; colour by group or column; click a point to select its ROIs; Axes, Guides and export in one control row.
- **File -> Session -> Recent Sessions** (the last ten, over all folders) and **Find Sessions...** (searches a folder tree and lists each session with its dataset, sizes, ROIs, groups and plan length; read-only).
- **Plan steps from the plot**: "Add experimental step: start to here" / "here to end" in the Sensorgram plot menu, "add up to cursor" in the ribbon. A dataset without image timestamps counts steps in cubes.
- **Chromatic stability check** (optional tick in the Chromatic gear): Run also fits cubes at 0 / 25 / 50 / 75 / 100 % of the run and reports how far each differs from the reference cube, in pixels (the 0.3 px limit is a reading of earlier lab data, not a measured limit).
- `GLOSSARY.md`: one meaning per project word.

### Changed

- **One Update button instead of Scan, Fast scan and Mode** (Analysis tab). A click reads again only what is out of date (on a new session: everything). The button is amber while something is out of date, dim ("Up to date") when every stored number is current, and red Stop while a scan runs. Right-click it for **Complete scan** (every cube again). The scan's worker processes are now always kept ready between scans (the former Performance mode) and are closed after 10 minutes without a scan; they start again as soon as something becomes out of date. A saved Normal / Performance choice is ignored.
- **Faster scan**: read-ahead per worker, exact sums for raw counts, reused mask look-ups, chunk reads straight into tiles, task size by measured time (a 1-ROI Fast scan of 2,655 cubes: about 120 s -> 65 s). Each step was checked byte-identical on 40-80-cube slices of the real LbL export; `SCAN_ALGORITHM_VERSION` unchanged.
- **Faster fits**: template shift, Gaussian (optional numba-compiled solver in the helper processes, about 2x) and Voigt (about 1.5x); traces within 1e-7 nm of before.
- Session files much smaller (chromatic models stored as runs of cubes: 47 MB -> 0.3 MB on a large session; schema 1.18, older files are converted on the next save); memory of the decoded-image cache limited to 10 % of RAM.
- No more 3-5 s freeze after a ROI edit (out-of-date check in its own process); the ROI table repaints only changed rows.
- Worker processes end by themselves when the app is killed (scan, Sensorgram, feature map, export).

### Fixed

- A plan step added near the end of the data ran far past the plot.
- A warm worker pool sometimes started only part of its workers on a busy machine.

### Removed

- The unused `weighted_median` reduction and the unused `StoredScan.spectral_key()` (no feature used them; no number changes).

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
