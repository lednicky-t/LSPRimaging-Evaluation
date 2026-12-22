# Position check and position correction (formerly "motion check" and "motion following"): findings and plan (2026-12-05)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

**Renamed 2026-12-06** (maintainer: nothing moves during a recording, the frame's *position* on the sensor changes): motion -> position everywhere (code,
UI, `analysis/position.h5`, schema `lspri_position`). Older text below, and the dated docs, keep the old word. Same day, decisions:

- The check lives in the **Corrections** tab (was "Chromatic") beside the chromatic correction: chromatic = change by wavelength, position = change by time (cube).
  Both are lateral (x, y) warps of the frame; colour is not a third axis.
- **One reference cube for both**: the reference frame's cube (the frame the chromatic Run already reads). The position check no longer looks at the cube a
  correction was fitted on (it never used the correction; only the cube choice did); a result is out of date once the reference frame sits in another cube.
  Phase 4 still needs the position and the chromatic reference to be the same frame; if they differ, that is for the correction step to say.
- An old `analysis/motion.h5` is left alone and not read; the check is re-run (about 2 s quick).
- The gate (phase 3) is next, on the LbL session.

Work-list items 6 (motion following) with the motion check. Status: **phase 0 (bug fix) and phase 1 (engine) done**; phases 2-5 not built. The app does not use the engine yet.

## Goal (maintainer, 2026-12-05)

1. A faster and more detailed motion check: also find a single frame, or a few, disturbed while the hardware was being handled.
2. Read only parts of the image where the format allows it (OME-Zarr chunks); optionally measure during a normal scan (a scan setting).
3. Then motion correction, probably as part of the chromatic correction, which already carries a transform per frame.

## The check today

`analysis/image_motion.py` (maths), `selection/image_motion_module.py` (run).

- One wavelength, one whole plane per cube, `cv2.phaseCorrelate` against **the first cube of the same experiment step**.
- So a shift **between** steps is not seen; cubes not wholly inside a step and steps with fewer than 3 cubes are not measured; a bump in the middle of a
  cube that moves only other wavelengths is not seen. The report is per step and does not name the disturbed cube.

## Bug found: `cv2.phaseCorrelate` changes its inputs

With OpenCV 5.0.0 and an image size that needs no FFT padding (1440 x 1080 does, 1439 x 1079 does not), the Hann window is multiplied **into the caller's arrays**.
`step_motion` / `frame_shifts` keep the step's first plane and pass it every time (`image_motion.py:50`), so it is windowed again for every cube: after N cubes
the reference is `first * window^N`, which keeps only the image centre. A float32 plane handed in by the caller is altered too.

**Fixed 2026-12-05**: copies are passed (`_shift_against`); test `test_measuring_changes_no_frame_and_the_reference_does_not_wear_off` (fails without the fix).
Changes the motion report's numbers only; no stored number. After the fix the app gives the "phase correlation on copies" row below, to the digits shown.
`image_motion.py` is the only user of the function in the Suite.

## Measured (prototype scripts, not in the repository)

Real raw frames (`Images_Tomas`, 1440 x 1080, cubes 0-31, two wavelengths: 539 and 623 nm). Jitter = SD of cube-to-cube differences / sqrt 2.

| Method | jitter x, y at 539 nm (px) | jitter x, y at 623 nm | y range 539 / 623 (px) | ms per plane |
|---|---|---|---|---|
| app before the fix | 0.025, 0.028 | 0.015, 0.018 | 0.63 / 0.64 | ~68 |
| phase correlation on copies | 0.007, 0.012 | 0.009, 0.011 | 0.59 / 0.61 | ~68 |
| least squares, 9 tiles of 192 px (21 % of the pixels), median | 0.002, 0.005 | 0.004, 0.008 | 0.68 / 0.68 | ~19 |

- End shift per tile (last 5 cubes): 7 of 9 tiles agree (y 0.60-0.68, x -0.10 to -0.20 at both wavelengths). Bottom left differs somewhat (-0.33, 0.75);
  bottom centre differs strongly (539 nm: -0.04, 0.13; 623 nm: -0.13, -1.24). Cause not looked at.
- Synthetic spot lattice with a known shift (0 to 2.5 px): phase correlation on copies had bias up to 0.14 px and scatter up to 0.25 px at some shifts;
  least squares on tiles had bias up to 0.05 px and scatter below 0.006 px. One synthetic scene; not a general accuracy claim.
- Lower jitter shows less noise, not correctness. Read time (8-13 ms per plane) was probably from the OS cache.
- The jitter values in `matlab_image_analysis_comparison_2026-12-03.md` come from the buggy path. Whether the 2026-11-06 numbers do depends on that image size (not checked).

## Method proposed

- **Reference**: each frame against the **same wavelength** of one motion reference cube. Chromatic offset and the wavelength's contrast cancel, and shifts
  are absolute over the whole run (steps are only used to present them).
- **Tiles**: about 9, chosen automatically where the reference has strong edges, spread over the image, fixed for the run. Each gives its own shift.
  Median = image motion; disagreement = rotation / scale (fit them from the tile shifts) or a local disturbance (flagged, not averaged in).
- **Maths**: least-squares (Lucas-Kanade) fit of shift + gain + offset per tile; the reference side is prepared once. It only converges for small shifts, so
  a coarse estimate (phase correlation or a downsampled search) comes first when the residual is large.
- **Per frame result**: dx, dy, tile spread, residual (quality). A frame that does not fit at any shift (blur, hand in the beam) is reported as such.
- **Two depths**: quick (one wavelength, every cube) and full (every cube x wavelength).
- **Reading**: OME-Zarr: only the chunks under the tiles. Raw camera frames are uncompressed, so rows of the tiles could be read alone. TIFF: whole plane.

## Plan

| Phase | What | Needs a decision |
|---|---|---|
| 0 | Fix the in-place bug, with a test that fails without the copies | go-ahead |
| 1 | Pure engine (no Qt): tiles, least squares, coarse step, per-frame result. Tests with known synthetic shifts; comparison on real runs | |
| 2 | The check: quick / full, off the GUI thread, workers from `lspr_core.perf`, progress and cancel; dx, dy against cube with jumps and bad frames listed, click to go there; result saved beside the session | new file or group: format |
| 3 | **Gate**: on real data, apply the measured shifts in a script and compare absorbance noise and drift with and without. Build phase 4 only if it helps | go / no-go |
| 4 | Correction: a motion table of its own, composed in `ChromaticModule.affine_for` (motion after chromatic), with its own "Apply" switch | session schema; before / after numbers |
| 5 | Scan setting "also measure motion", using the same engine | |

## Points for phase 4 and 5

- ROI masks are whole pixels, so a small shift changes which edge pixels belong: steps in the signal. `LayoutCache` is keyed by the affine's bytes
  (`frame_reduce.py:740`), so a different motion value in every frame would rebuild ROI layouts for every frame. Proposed: motion rounded to a step (e.g. 0.1 px)
  with hysteresis. Fractional pixel weighting (built, not wired) is the smooth alternative. Resampling the images is not proposed: it changes pixel values.
- Motion is a property of the run, chromatic correction of the optics: kept apart so that a chromatic refit does not drop the motion table.
- A scan cannot measure and apply motion in one pass without breaking the stale check (the affine is part of the cell hash and must be known before). The scan
  setting therefore only measures; applying marks the moved cells out of date. Update reads only stale cubes, so the motion table must say which frames it holds.
- Open: which cube is the motion reference (proposed: the one the ROIs and the chromatic correction were set on); whether ignore masks move with the image
  (a mark on the chip does, dirt on the camera does not).

## Maintainer's decisions (2026-12-05)

1. Fix the bug: done.
2. Motion reference: the cube the ROIs and the chromatic correction were set on.
3. Ignore masks follow the motion, but through the method (the saved mask layer is not edited; it could not be moved correctly). Detection and correction work
   on **static features**: ones present throughout, not ones that appear and disappear. (Reading to confirm before phase 4.)
4. Disturbances usually shift / rotate the whole image. Focus changes are expected too: they cannot be corrected, only flagged.
5. Display, later: an extra slider row for chromatic and motion correction, like the Mask and ROI rows, with its toggle in the ribbon.

Consequences for phase 1: fit shift + rotation to the tile shifts; tiles / features that do not move with the majority are left out (this also covers
things fixed to the camera, which are static but do not move with the sample); flag focus from loss of sharpness against the same wavelength of the
reference cube and from a poor fit.

Clarification (2026-12-05): ignore masks stay editable as now; motion enters the same transform the chromatic correction uses, so a mask is moved
wherever it is applied.

## Phase 1: the engine (`image_tools/motion/`, pure, no Qt)

- `engine.py`: `select_tiles` (12 cells, 4 x 3; in each the place whose weaker gradient direction is strongest, slow illumination removed first),
  `screen_tiles` (drop patches that disagree in at least half of a sample of frames), `measure_frame`, `measure_run` (progress, cancel), `flag_run`.
  Result per frame: shift at the image centre, angle, reference -> frame 2x3 matrix, scale (diagnostic), patches used, spread, match, sharpness, flags.
- `tile.py`: least squares per patch (shift + gain + offset + illumination slope; misfit pixels left out), template search when it fails.
  Interpolation: 6-point Lagrange. A normalised Lanczos-3 gave a bias of 0.015 px that followed the fraction of the shift; OpenCV 5.0.0 `warpAffine`
  with cubic / Lanczos4 misplaces a blurred dot by up to 0.045 / 0.025 px, so the tests move their frames with a quintic spline.
- `rigid.py`: shift + rotation over the patches, from the largest agreeing set (every one- and two-patch hypothesis; deterministic).
- Patches that missed are looked for once more where the agreeing ones predict; the whole plane is read only if too few are still found.
- Sharpness: fine detail against coarser detail, both projected onto the reference (noise cancels), then divided by the wavelength's usual value. The
  first version (ratio of variances) rose to 1.31 on a strongly blurred noisy frame and was replaced.
- Frames are independent of each other: same numbers in any order (tested), so phase 2 can run them in parallel.

Tests: `tests/unit/test_lspri_motion_engine.py` (known shift / rotation, large jump, brightness change, bubble, camera-fixed dirt, blur, unusable frame,
inputs unchanged, order, cancel). `.importlinter`: the three modules added to the no-Qt contract (`lint-imports` not run).

### Real frames (`Images_Tomas`, 512 frames = 32 cubes x 16 wavelengths, reference cube 0, single process)

Scatter = robust SD about a 5th-degree curve through all frames in acquisition order (all wavelengths see nearly the same motion).

| | scatter x, y (px) | y drift over the run, median (range over wavelengths) | ms per frame | pixels read |
|---|---|---|---|---|
| phase correlation, whole plane (fixed) | 0.026, 0.053 | 0.555 (0.458-0.591) | ~70 | 100 % |
| engine, 96 px patches (default; 10 kept) | 0.007, 0.013 | 0.594 (0.557-0.605) | ~35-40 | 11 % |
| engine, 128 px | 0.008, 0.015 | 0.588 (0.538-0.599) | ~50-75 | 18 % |
| engine, 192 px | 0.007, 0.015 | 0.588 (0.576-0.602) | ~100 | 35 % |

All frames measured, none flagged; angle at the end -0.035 mrad (0.03 px at the corners). One patch near the bottom right (x 1132, y 906) agrees in
only 79 % of frames. Timings from planes already in memory; reading comes on top.

### Limits

- Synthetic 640 x 480: rotation 15 mrad (0.9 deg) still measured (error 0.05 px, 7 of 12 patches), 30 mrad not measured (patches are fitted for shift
  only). Jumps of 70 px measured; the whole-plane search reaches a fifth of the image.
- No real recording with a disturbance, a bubble or defocus has been measured: the blur and match limits are set from synthetic frames only
  (the usual sharpness on the real frames ranged 0.93-1.02, limit 0.9).
- Screening can only find camera-fixed patches if the sample frames show motion.

## Phase 2: the check in the app

The old check ("The check today" above: `analysis/image_motion.py`, `check_report.motion_report`, the report window's compact mode) was removed with it
(maintainer, 2026-12-05).

Files: `analysis/motion_scan.py` (which frames are read how, worker processes, task key `analysis.motion`), `analysis/motion_store.py` (`motion.h5`, see
`format_versioning.md`), `analysis/motion_summary.py` (motion per cube, events, report), `selection/image_motion_module.py` (reference cube, runs, saved
results), `panels/motion_window.py`, `panels/image/motion_presenter.py`, the Motion button's menu in `panels/image/analysis_tab.py`.

- **Quick** = the wavelength on screen in every cube; **full** = every spectral frame. Both choose the same patches, so their numbers agree for shared frames.
- **Reference cube**: the user's pick (not saved), else the cube of the chromatic fit, else of the manual reference frame, else the first.
- **Events** (`motion_summary.py`): a change over 0.2 px between neighbouring cubes (jump; or "moved and came back" within 5 cubes), a frame over 0.2 px
  from the rest of its cube, and runs of flagged cubes. 0.2 px is a reading of one run (drift 0.02 px per cube, frame scatter 0.013 px), not a measured
  threshold. "How far apart" is the largest distance at the image corners, so rotation counts. With only two wavelengths a single moved frame also shifts
  its cube's median.
- **Per-step table**: same jitter / range limits as before. It uses the experiment plan as it is when the result is measured or read.
- **Out of date**: other engine version, other rotate / flip / crop, or cubes added or missing. Not checked: images overwritten on disk.
- **Reading**: OME-Zarr without a spatial transform: only the chunks under the patches (with one: whole planes). TIFF and raw: whole planes.
- **Workers**: up to 384 frames in this process; above that `lspr_core.perf`, starting at the number of physical cores.

### Real run (`Images_Tomas`, 4-core laptop, i7-10510U)

| | frames | time |
|---|---|---|
| raw, quick | 32 | 2.0 s (1.2 s of it choosing patches) |
| raw, full, one process | 512 | 14.3-14.7 s |
| raw, full, automatic (4 workers) | 512 | 10.9-13.1 s |
| OME-Zarr export, full, one process, chunk reads / whole planes | 512 | 20.0 s / 23.6 s |
| OME-Zarr export, full, automatic | 512 | 14.6 s |
| OME-Zarr export, quick | 32 | 2.8 s |

Same numbers from worker processes and one process, and from chunk reads and whole planes. `motion.h5`: 119 KiB. Up to 0.68 px from cube 0, no events.
Workers gain little at this size: starting four takes about 4 s, and a frame costs about 19 ms of measuring plus reading. Chunk reads save only about 15 % here.

### Where the time goes, and the faster combining step (same day, after the table above)

OME-Zarr export, one process, per frame: reading 10.7 ms whole plane, 3.7 ms needed chunks only (patches cover 15 % of the pixels, but 36 % of the 88 px
chunks: a 128 px patch region straddles several); measuring about 24 ms either way. So chunk reads can only save a modest share of a run (files were in the
OS cache; a first read from a slow disk was not measured).

`rigid.py` worked out the 78 hypotheses of 12 patches one at a time in Python. Now all together as arrays: combining 4.5 -> 0.5 ms (raw), 7.0 -> 0.5 ms
(OME-Zarr); full run in one process 12.0 -> 10.6 s raw, 15.7 -> 12.5 s OME-Zarr (median of 3; this laptop's times scatter by about 10 %, so the
combining times are the reliable figure). **Every number of all 1024 frames (both inputs) is bit-identical**; `ALGORITHM_VERSION` unchanged. Test: the array
form chooses the same patches as the plain loop on 300 random sets. Next lever if needed: the patch fits (`tile.py`, about 17 ms of a frame).

## Window changes after first use (2026-12-05)

- Quick / full did nothing with a fitted chromatic correction: `reference_cube()` asked a fitted model for a field only the settings have. Fixed, with a test.
- The reference cube choice was removed from the window (maintainer): chromatic correction's cube, else the stored reference frame's, else the first.
- Axis double-clicks switch cube / time and px / um app-wide (`panels/motion_plot_units.py`).
- The per-step table became the **Per step** view (`panels/motion_step_view.py`): range and jitter in separate plots, each with its limit line. Not drawn
  as a value with jitter as its error bar: jitter is not the uncertainty of the range. The numbers are `motion_summary.step_motion`, the report's.
- The events table became **Problems found** in plain words (`panels/motion_problems.py`).
- Every plot of the window carries the Sensorgram's plan bar (`panels/motion_plan_bar.py`, 2026-12-06): built by the Sensorgram
  (`SensorgramPanel.plan_bar_on`), so text, colours and the Steps menu's settings follow; locked (steps are edited on the Sensorgram). It replaced the step
  names in the Per step view. In cube numbers a cube now covers N .. N+1 there, as on the bar.
- One limit line per plot for x and y (maintainer, 2026-12-06; two unlabelled lines appeared in micrometers where the calibration differs per axis). In
  micrometers it stands at the mean calibration; the verdicts stay in pixels per axis, so a bar within half the calibration difference of the line can be
  marked on the other side of it (said in the tool tip).
- An edited experiment step regroups the per-step numbers (200 ms after the last change); nothing is measured again or saved.
- Open: the app does not make the chromatic reference cube and the stored reference frame agree; a motion correction (phase 4) needs one spatial reference.
