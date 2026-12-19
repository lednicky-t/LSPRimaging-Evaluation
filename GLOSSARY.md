# Glossary: LSPRimaging Evaluation

What the words of this project mean. One meaning per word: use these terms in code, docs, UI text and conversation, and
when a word has several meanings (table at the end), say which one ("reference ROI", not "reference").
This file defines concepts only; where they live in the code is in `CLAUDE.md` and the topic rules.
Status: **draft, 2026-12-01**; items marked **(?)** wait for the maintainer.

## Data

- **Dataset**: the raw frames of one measurement and their metadata. Raw data, never changed.
- **Session**: one reproducible working copy of everything derived from a dataset (ROIs, masks, settings, plan edits,
  scan results). New sessions start blank.
- **Cube** (spectral cube): one sweep over all wavelengths at one time point. A dataset is a series of cubes over time.
- **Frame**: one 2-D camera picture at one (cube, wavelength). The only word for it; older code also says *plane* or *image*.
- **Wavelength (wl)**: the illumination wavelength setting of a frame, in nm.
- **Dark frame**: the frame taken with the light off (wavelength 0 nm); gives the camera's dark offset. Never a point of a spectrum.
- **Frame roles**: the jobs a frame can have: dark, ignored (a wavelength or a whole cube left out), reference frame.
- **Ignored ROI**: a sample ROI the user left out of every calculation and display of numbers (greyed; its geometry stays on the image and in the table; its scan numbers are kept). Not the ignore mask, not an ignored cube or wavelength.
- **Acquisition metadata**: timing and experimental-plan notes recorded with the dataset, and the refractive indices of the
  solutions. Step labels are free text (e.g. F = flushing, P = preflow); the app does not interpret them.

## Image corrections (before analysis)

- **Image tools**: rotate, flip, crop. They resample the pixels, so they change the numbers (deliberately: better ROI finding).
- **Raw pixel space**: the camera's own pixel grid. Masks are drawn and kept here.
- **Processed image space**: the pixel grid after rotate / flip / crop. ROI positions are given here.
- **Pixel index vs view position**: a pixel's index names the pixel; on screen the pixel covers a 1 px square, so its centre
  sits half a pixel further. Always say which one a position is.
- **Chromatic correction (CC)**: geometric (spatial) correction that makes the frames of all wavelengths line up, because the
  image shifts and scales slightly with wavelength. Built from **landmarks**: features found at every wavelength.
- **Position check / position correction**: where each frame sits on the sensor against a reference cube, as a shift and a small
  rotation. Changes with **time** (cube), caused by the mechanics (settling, thermal creep, a bump), where CC changes with
  wavelength. Reported as **drift** (slow trend), **jitter** (cube-to-cube noise) and **jump** (sudden step). The check only
  measures (`position.h5`); the correction (not built, plan: `docs/position_correction_plan_2026-12-05.md`) would apply the
  measured shifts. Formerly "motion" (nothing moves during a recording).
- **Spectral correction**: corrects the spectral information of the measured wavelengths based on the illumination spectra
  (the illumination is not monochromatic). Not CC: it never moves a pixel.
- **Background removal**: dividing each frame by a smooth estimate of its uneven illumination. Not dark-frame subtraction,
  not the absorbance baseline.

## ROIs

- **ROI** (region of interest): an area of the image analysed as one unit.
- **Sample ROI**: a ROI whose signal is measured. All results are per sample ROI.
- **Reference ROI**: a ROI whose light is the reference intensity for one or more sample ROIs (sample pixels excluded).
- **ROI-link**: the connection "this sample ROI uses that reference ROI".
- **Rim**: a band around a sample ROI used as its local reference when it has no linked reference ROI. Set by an offset from
  the ROI edge (negative = inside) and a thickness.
- **Shape**: circle, rectangle, or **pixel mask** (a ROI that *is* a set of pixels). Not the ignore mask.
- **Blob**: one connected bright or dark spot in the image.
- **Group**: a user-made set of ROIs whose results are averaged (average of each ROI's fitted values, never of raw spectra).
- **Array**: a regular lattice of ROIs (rectangular, triangular, oblique, or one row). **Find\*** finds an array from the image;
  **manual Array** places one from a typed pitch and count.
- **Stripes** (tool): a 2D array of sample and reference rectangles on a striped sample. A **stripe** is a band of the sample kind (film, darker by default),
  a **gap** the band between two stripes (bare substrate: the reference ROIs); **band** means either. A **column** is one piece along the stripes; every
  (stripe, column) is one sample ROI, every used (gap, column) one reference ROI shared by the stripes on both sides.
- **Ghosts**: preview outlines of ROIs a tool would create, before Apply.
- **Area selection**: a temporary set of selected pixels on the image. Becomes a mask or a ROI only through an explicit Add.

## Masks

- **Ignore mask**: pixels left out of every calculation (dust, hair, defects). **Persistent** = holds from its frame on
  (in recording order) until the next persistent mask; **individual** = an exception for one frame (cube, wavelength),
  read there instead of the persistent one.
- **Transient**: something that passes through the field of view for a while (particle, bubble, hair). The transient scan
  only points at them; masking them is a separate, visible, undoable act.
- **Feature map**: a tool that finds kinds of image features and turns them into an area selection (not a mask).
- **Mask scope**: Persistent or Individual. The Scope buttons show what the frame on screen has of its own, otherwise your
  choice for the next edit; clicking the other button converts it.
- **Grain**: a group of selected or masked pixels connected to each other. Which neighbours count as connected (sides only,
  or corners too) is set by the tool that uses it.

## Analysis (from pixels to one number)

- **Scan**: the explicit action that reduces each ROI's pixels to mean, standard deviation and pixel count per (cube, ROI,
  wavelength, side) and stores them. Never runs by itself. **Update** (the Analysis tab's button) redoes only stale cells; **Complete
  scan** (its right-click menu) redoes every cell. Until 2026-12-04 the two were the "Fast scan" and "Scan" buttons.
- **Cell**: one (ROI, cube) unit of the scan. **Stale** = its inputs changed since it was stored; shown as out of date,
  ROI by ROI (a display judges only the ROIs it shows), never silently recomputed.
- **Side**: sample or reference, within one cell.
- **Formula**: turns the mean sample intensity `Is` and mean reference intensity `Ir` into a spectrum: Absorbance
  `log10(Ir/Is)`, Sample/reference `Is/Ir`, Relative change `(Ir − Is)/Ir`.
- **Spectrum**: formula value against wavelength, for one ROI and one cube.
- **Fit window**: which points of a spectrum the fit uses.
- **Fit method**: No fit, Polynomial, Gaussian, or **Template shift** (the shift of the whole spectrum against the ROI's
  own reference spectrum).
- **Metric**: the one wavelength per (ROI, cube) read from the fit: **maximum** or **centroid**. The peak position.
- **Trace**: the metric of one ROI over all cubes; drawn as a **Sensorgram line**.
- **Sensorgram**: metric against time, with spike rejection, smoothing, drift baseline and averages.
- **Spectra panel**: spectra and their fits for the cube shown.
- **Signal map**: the image with each ROI coloured by its response.

## Experimental plan and evaluation

- **Experimental plan**: the sequence of **plan steps**, time intervals with a label (e.g. one solution pumped).
  A step can start in the middle of a cube. "Range" means a plan step; there is no separate range concept.
- **Evaluation pair**: a **baseline step** `B` and a **signal step** `S` (pair 1: `B1`, `S1`; pair 2: `B2`, `S2`).
- **Shift**: `μ_S − μ_B`, mean of the signal step minus mean of the baseline step (nm).
- **S/N**: shift divided by the noise of the baseline step.
- **Step table**: each step's mean, SD and SEM per ROI and group.
- **Subtract**: show Sensorgram lines relative to the baseline step (shift instead of position).
- **Drift baseline**: slow drift fitted and removed from a Sensorgram line.
- **S_bulk** (bulk sensitivity): slope of step means against the refractive index (RI) of each step's solution, in nm/RIU.
- **LbL series** (layer-by-layer): every n-th plan step from a start step, one per bilayer cycle; gives accumulated and
  per-cycle shifts (surface sensitivity).
- **Noise**: the random part of a measurement. Model `y_i = s_i + ε_i` (signal + noise); `σ_noise = sqrt(Var(ε))`.
  From N measurements of a constant signal: `s_noise = sqrt( Σ (y_i − ȳ)² / (N − 1) )`.
  When the signal drifts, a feature estimates the same `σ_noise` after removing the slow part, and must say how
  (e.g. SD about a straight line through the step, or std of successive differences / √2).

## Words with several meanings: always qualify

| Word | Meanings |
|---|---|
| reference | reference ROI; reference frame (frame role); reference cube (the reference frame's cube: the chromatic correction and the position check measure against the same one) / reference wavelength (chromatic correction); reference spectrum (template shift); reference implementation (code the scan is checked against) |
| baseline | baseline step; drift baseline; absorbance baseline of a spectrum |
| scan | analysis scan (Update / Complete scan); transient scan; spot-size scan |
| step | plan step; analysis stage; wavelength step (e.g. 10 nm) |
| mask | ignore mask; pixel-mask ROI shape |
| run | chromatic correction Run; a fit run; a test run |
| legacy, stable app | the original app before the rewrite |

## Older code names for the same thing

| Word here | In code / saved files |
|---|---|
| frame | plane, image |
| rim | border (and ring, inside the scan) |
| ROI-link | link |

## Open questions for the maintainer (?)

1. Missing terms you use daily that should be here?
