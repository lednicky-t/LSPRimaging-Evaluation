# Wavelength 0.0 nm ("dark frame") policy

> **Status: reference.** Kept up to date: the standing description of this topic. If it disagrees with the code, the code wins and this file is corrected.

One-page reference for anyone touching wavelength data in the rewrite -
written so this doesn't have to be re-derived each time (root `CLAUDE.md`'s
"write a short reference doc after non-trivial exploration" convention).

## The domain fact

`0.0` nm, when present in a dataset, is the dark/background frame: the LED
was off, no illumination, and the frame exists to estimate the sensor's own
dark-current offset. It is:

- **Real, ordinarily-acquired data** - gets a genuine `ImageRecord`, is a
  real, selectable index everywhere a per-cube wavelength list feeds a UI
  control.
- **Not a spectral sample point** - it must never be treated as "one more
  wavelength" by anything that fits, averages, or plots a spectrum.

Confirmed, not assumed: the stable app's `gui/analysis_worker_mixin.py` has
a real, working consumer of exactly this convention
(`dark_frame_pixel_impact()`, `dark_mask = wavelengths == 0.0`), and
`docs/row_banding_artifact_analysis_2026-09.md` independently calls the same
thing "`WL0`, LED off".

## The rule

**Any code that treats "all wavelengths for a cube" as spectral data (a fit,
a spectrum plot, a metric, an average across wavelength) must exclude
`0.0` explicitly first**, via `dataset.model.is_dark_frame_wavelength()` (or
the `DARK_FRAME_WAVELENGTH_NM` constant next to it). Nothing in
`DatasetModule.wavelengths_for_cube()` - the canonical per-cube wavelength
query - filters it out automatically, and it should not: that method's job
is "every real frame this cube has," dark frame included.

## Where this is enforced today (updated 2026-12-04)

The text that stood here described `analysis/engine.py`, removed in the 2026-10-29 cut-over. Today:

- **The dark frame is a frame role** (`selection/frame_roles_module.py`, 2026-10-13): one wavelength, so every cube has its own
  dark frame. It is set to 0 nm automatically when the dataset has it, and the user can pick another wavelength or none.
  `FrameRolesModule.is_spectral(cube, wavelength)` ("may this frame be a point in a spectrum?") is False for it.
- **The scan** asks `is_spectral` for every frame (`analysis/scan_jobs.py`, the `spectral` table of the plan and the
  out-of-date check), so a dark frame never reaches `scan.h5`, and therefore never reaches `formula_spectrum` / the fits
  (`query.py`), which have no filter of their own.
- Image-side tools that loop over a cube's wavelengths skip it with `is_dark_frame_wavelength`: Chromatic Run
  (`panels/image/chromatic_tab.py`), Find\* and Auto rotate (`array_find.py`, `auto_transforms.py`), the position check
  (`selection/position_check_module.py`) and the reference-frame scoring (`selection/reference_scoring.py`).

## Where the dark frame stays *included*, on purpose

- **`DatasetModule.wavelengths_for_cube()`/`wavelengths()`** - the raw
  per-cube/global query. Filtering here would make it impossible for any UI
  to ever show or select the dark frame at all.
- **The Image panel's wavelength slider** (`panels/image/panel.py`,
  `DataAxisSlider`) - the dark frame is a normal, selectable tick, with a
  visual scale-break glyph marking the (usually large) gap between it and
  the first real spectral wavelength. This is deliberate: the maintainer
  can preview the dark frame like any other frame, it is simply excluded
  from *automatic* spectral routines, not hidden from view.
- **The OME-Zarr export** (Image panel -> Export, `dataset/io.py`) - raw data is
  sacred (root `CLAUDE.md`); the dark frame exports like any other frame.

## What this does *not* yet cover: dark-current subtraction

There is no dark-current **subtraction** anywhere yet: absorbance is `log10(Ir / Is)` from the raw means. The maintainer
decided on 2026-12-04 that it **will be implemented**, after a scientific discussion of how. Questions for that
discussion (collected, not answered):

- **Exposure time.** The dark frame and the spectral frames may have different exposure times; the frame-role docstring
  says "unscaled (exposure scaling is not decided yet)". Where does each frame's exposure come from (acquisition metadata,
  `EvaluationResults.csv`, the raw-frame header), and is the dark offset scaled by `t_frame / t_dark`, or is a dark frame
  needed per exposure?
- **Offset vs. dark current.** A camera has a fixed bias (independent of exposure) plus a dark current (growing with
  exposure); scaling only makes sense for the second part.
- **Per ROI or per pixel.** Subtract the dark frame's mean over each ROI's own pixels (cheap; can be done from stored
  numbers if the scan also reduces the dark frame) or pixel by pixel before the reduction (changes every stored mean).
- **Which dark frame.** The one of the same cube, or an average over cubes (less noise, assumes a stable sensor).
- **Where it lives.** At the formula step (`query.formula_values`, recomputed live like the formula itself) or in the
  scan (then `SCAN_ALGORITHM_VERSION` / the cell hash change and every stored cell goes out of date).
- **Before / after on real data** (`.claude/rules/numerics.md`): the peak position and the shift per step, with and without
  subtraction, on a dataset that has a 0 nm frame.
