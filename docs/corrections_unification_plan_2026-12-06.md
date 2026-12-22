# One Run, one Apply, one transform per frame: chromatic + position correction (plan, 2026-12-06)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Status: **plan only, nothing built.** Maintainer request 2026-12-06. Follows `position_correction_plan_2026-12-05.md` (phase 4 there
becomes this plan; its phase 3 gate is benchmark A1 below).

## 1. What the maintainer asked for

- **One Run** in the Corrections tab (like the chromatic Run now). Its menu picks what it measures: chromatic (CC, landmarks), position (PC, every
  frame), or both. One run gives both results: the landmarks and the position plot.
- **One Apply** with the same menu: apply both, or either alone.
- In the end **one 2x3 matrix per frame** holding everything applied, in place of the chromatic transforms.
- Before building: **benchmark** what this costs against today's CC-only analysis. CC is the same for every cube, so the app builds
  each ROI layout once per wavelength. PC differs per cube. Is it faster to apply the two separately one after the other, or together, which loses that reuse?

## 2. How CC enters the analysis today (facts, with where)

- **The scan never resamples an image.** It maps each ROI's geometry through the frame's affine into pixel indices: a `PixelLayout`
  (`analysis/frame_reduce.py:595`, `build_layout`). A `LayoutCache` keys a layout by (ROI set, affine bytes, shape, exclusion mode) (`frame_reduce.py:726`).
  With CC there is one affine per wavelength, so a whole run needs ~27 layouts (8,164 frames: 26 layouts).
- **A layout costs 25-39 ms** for ~160 ROIs (`roi_subset_scan_bottlenecks_2026-10-28.md:33`). It is ~4.6-9 MB (`LayoutCache` docstring), and
  `partial_read_plan` (which chunks to read) is made once per layout too.
- **Reading and reducing one frame costs ~34 ms of CPU** (layout 6 + read wait 5.8 + reduce 28 ms busy, 4 workers, `scan_speed_2026-12-01.md:47`).
  The scan is CPU-bound at ~82 frames/s.
- **The staleness check** went from 18 s to 1 s (`scan_check_and_fit_speed_2026-11-26.md`) because "the run has ~27 affines". `window_sets` is
  computed once per (mask, affine, ROI layout) triple, so per-frame affines would remove that saving.
- **Ignore masks** are authored in raw space and forward-warped per use (`affine_between(authored, frame)`, `preprocess.py:64`, cached by warp
  bytes). Today the warp is the same for every cube. With PC every frame has its own warp.
- **Other users of the affine:** ROI overlay and queries (`panels/image/roi_overlay.py`, `roi_queries.py`), histogram ROI masks,
  feature map, array find, mask tools, landmark overlay, provenance (`analysis/provenance.py`), the snapshot tables (`scan_jobs.py`
  `FrameTableCache`, filled on the GUI thread). All go through `ChromaticModule.affine_for` / `affine_between` / `warp_mask`, the module's only public surface.
- **PC result:** per measured frame a 2x3 **reference -> frame** matrix against the same wavelength of the reference cube
  (`image_tools/position/engine.py:98`, saved in `analysis/position.h5`).

## 3. The key point for the speed question

For the scan, "separately one after the other" and "together" give **the same layout**. Which pixels belong to a ROI depends only on the
**total** transform of that frame: CC then PC is one affine either way. A per-wavelength layout cannot be reused and then "shifted by PC"
afterwards, because a sub-pixel shift changes which edge pixels are in a ROI. So the real choice is not separate versus together. It is
**how to keep layouts reusable when every frame's total transform differs.** The options:

| | Idea | Exact? | Expected cost | Risk |
|---|---|---|---|---|
| **E0** | CC only (today) | yes | baseline | - |
| **E1** | Exact per-frame layout (one build per frame, cache useless) | yes | +25-39 ms CPU per frame: LbL 71,685 frames ≈ +30-45 min CPU, ≈ **+50-100 % wall time** at 4 workers (estimate) | slow; staleness check back to ~18 s or worse |
| **E2** | **Integer split**: total = integer translation ∘ remainder. An integer translation of a layout is an index offset (cheap, exact away from the image border); the remainder is the per-wavelength CC plus the fractional PC | exact | depends on how many distinct fractional remainders exist (E2 alone: as many as frames) | border handling |
| **E3** | **Quantised PC**: snap the PC translation (and rotation) to a grid *q* (e.g. 0.01 / 0.02 / 0.05 px), key layouts by (λ, snapped PC) | error ≤ q/2 per axis | distinct layouts ≈ 27 × (drift path / q); reuse is high if the scan reads cubes in order | an approximation: must be quantified (A3) |
| **E4** | E2 + E3: integer part as offset, fractional part snapped | error ≤ q/2 | fewest layouts even with jumps of several px | most code |
| **E5** | Resample each frame (warp the image) instead of the ROIs | no: interpolation changes values (Lanczos rotation moved ratios ~720 ppm, `rotated_zarr_export_interpolation_2026-10-20.md`) | full-plane warp per frame | **rejected** unless A2 shows a surprise; listed for completeness |

Scale for E3: the limits note (`position_limits_sensitivity_2026-12-06.md`) found 0.2 px ≈ 18 pm and 0.1 px ≈ 8 pm of peak shift. So
q = 0.05 px (error ≤ 0.025 px) is ≈ 2 pm, well under the 35-57 pm peak noise. That is a candidate to test, not a decision.

## 4. Benchmarks (planned, none run yet)

Data: **bulk** (`04_Bulk_.../images_1275x799_314x27...ome.zarr`, 314 cubes, 8,478 planes, 10.6 GB, session `2026-10-22_172035`) and
**LbL** (`LbL/05_LbL_..._2655x27...ome.zarr`, 2,655 cubes, ~71,700 planes, 89 GB, session `2026-11-20_174644`, 161 ROIs). Both are on the
same machine. Every benchmark is a script in `tools/` (no GUI). Each gives a quiet-machine number with workers from `lspr_core.perf` and
1 worker, repeated 3x (median). A worker-count change must give identical numbers.

**A. Science (decides whether PC is worth applying at all = phase 3 gate of the position plan)**

- **A0 PC measurement on LbL**: run the full position check (every frame) on LbL. Record wall time, frames/s, and the distribution of x, y,
  angle, scale. *Expected ~25 min* (bulk: 512 frames in 11-13 s), so this itself is a cost of the unified Run. Also record how much the
  wavelengths of one cube disagree (does PC need to be per frame, or is one shift per cube enough?), and **how large the rotation is**
  (angle × half image width in px). If rotation is ≤ ~0.01 px at the edge, PC can be translation-only, which makes E2-E4 much simpler.
- **A1 Effect on the signal (the gate)**: scan bulk and LbL ROIs with CC only, CC + PC exact (E1), and CC + PC with per-cube PC (median over
  wavelengths). Compare per-ROI absorbance noise per step, drift per step, peak-position noise and S/N per evaluation pair (same metrics as
  `position_limits_sensitivity_2026-12-06.md`). **Go / no-go**: PC is built only if it measurably lowers noise or drift (numbers in the record).
- **A2 PC per frame vs smoothed**: per-frame PC carries the measurement's own scatter (0.007-0.013 px). Compare raw per-frame, per-cube
  median and a time-smoothed PC on the A1 metrics. This picks what "the PC of a frame" means before anything is stored.
- **A3 Quantisation error (for E3/E4)**: for q in {0.01, 0.02, 0.05, 0.1} px, the ROI means of every frame against exact E1: max and RMS
  difference per ROI (in absorbance and in peak shift), and the fraction of frames whose pixel membership changes at all.

**B. Speed (decides E1 to E4)**

- **B1 Layout build micro-benchmark**: `build_layout` for the real LbL and bulk ROI sets: CC affine alone versus CC ∘ small PC. ms per
  build, MB per layout, and also `partial_read_plan` and `ignore_lookup` per build (both are per layout today).
- **B2 Whole scan, cold and warm**, both datasets: E0, E1, E3 (each q), E4. Record frames/s, total wall time, layout hit rate, number of
  distinct layouts, peak memory (`LayoutCache` size), and per-stage busy ms (layout / read / reduce). **Pass**: identical numbers to E1 for E2,
  differences within A3 for E3/E4.
- **B3 Integer-offset reuse (E2)**: cost of offsetting a cached layout versus building it. Check that it is bit-identical to a fresh build away from the
  border, and what share of ROIs touch the border.
- **B4 Staleness check**: `scan_fingerprint` stages (snapshot, plan, hash) with E0 versus per-frame affines versus E3 keys, on LbL. Today the hash is 1 s;
  per-frame affines may bring back the 18 s and starve the GUI thread.
- **B5 Snapshot / frame tables on the GUI thread**: `FrameTableCache` build with a per-frame affine table (71,700 x 6 floats ≈ 3.4 MB).
  Must stay off the GUI thread or under the existing budget.
- **B6 Ignore masks**: per-frame forward warp of persistent masks (`warp_boolean_mask_affine`, full plane) and the `ignore_lookup` cache
  with per-frame keys: ms per frame and hit rate.
- **B7 Display**: a cube-slider step and Play with PC on. ROI overlay geometry, mask warp for the shown frame, histogram ROI masks. ms per
  step against today (the overlay is drawn on every step).
- **B8 Export and other consumers**: OME-Zarr export with corrections, feature map, array find. Do they use the per-frame affine, and at what cost?
- **B9 Run time of the unified Run**: CC detection (reference cube only, seconds) plus PC (A0, minutes). Sequential versus parallel (they read different
  frames; PC dominates), with the shared core budget (`perf.get_runtime().begin(...)`).

Output: one dated record `docs/corrections_unification_benchmarks_<date>.md` with every table above, and a recommendation E1 / E2 / E3 / E4.

## 5. Design (to be confirmed after the benchmarks)

**UI (Corrections tab).** Display only; the panels rule holds.

- **Detect** group: one **Run** (play icon; red Stop while running). Its right-click / gear menu has two ticks, **Chromatic (landmarks)** and
  **Position (every frame)**, both remembered. A run does the ticked ones and reports both in the task indicator. Results: landmarks overlay
  (as now) and the position window. The Position button in its own group goes away (the window stays, opened from the menu).
- **Apply** group: one wand. Its menu has ticks **Apply chromatic** and **Apply position**. The tab is green while either is applied. Clear stays per
  correction (menu).
- The Chromatic settings popover stays; the position check has no settings today.

**Model.**

- A new image tool, e.g. `image_tools/corrections/` (`CorrectionsModule`), becomes **the** public surface: `affine_for(frame)`,
  `affine_between(a, b)`, `warp_mask(...)`. It composes **T(c, λ) = P(c, λ) ∘ C(λ)**: CC takes the reference-wavelength geometry to λ (in
  the reference cube), PC takes the reference cube to cube c at λ. Only the switched-on parts are used. Chromatic and position become its
  inputs. Today every outside caller uses `ChromaticModule.affine_for`, so this is the one switch point. **It changes the module boundary
  rule in the app's CLAUDE.md**: approval needed.
- Under E3/E4 the composed matrix is built from the **snapped** PC, so what the scan uses and what is stored agree exactly.
- **Direction check**: CC and PC must use the same convention ("reference -> frame", processed space). A test with a synthetic shift must show a ROI
  landing on the moved feature with both on.

**Data integrity.**

- Scan results computed with PC on depend on the PC values. The **applied** PC (the values actually used, after A2's choice and E3's
  snapping, plus engine version and reference cube) must be saved **with the session**, not only in the derived `position.h5`, which a new
  check overwrites. This is a **session schema bump** (1.21 -> 1.22) with a read path for older sessions (no PC = today). Needs approval
  and a migration note in `docs/format_versioning.md`.
- The cell hash already includes the affine of each frame, so changing what is applied marks the right cells out of date; nothing else is
  needed. A test pins it.
- `SCAN_ALGORITHM_VERSION` is unchanged if E1/E2 (same layouts for the same matrix). Under E3/E4 it is unchanged too, because the snapped matrix *is* the matrix.

**Tests.** Composition order and direction; switching each part on/off gives the right matrix; out-of-date marking; worker count gives identical
numbers; E2 bit-identical to a fresh build; E3 error bound; an older session opens with PC off; the unified Run's menu offers only what can run now.

## 6. Phases and gates

| Phase | What | Gate / decision |
|---|---|---|
| 0 | A0 (PC on LbL) + B1 (layout micro-benchmark): the two numbers everything else depends on | - |
| 1 | A1-A3: does PC help, which PC, which q | **go / no-go** for applying PC at all |
| 2 | B2-B9: speed of E1-E4, staleness check, display, masks | choose E1/E2/E3/E4 |
| 3 | Unified Run + Apply UI (measure + show only; no new transform yet) | layout looked at by eye |
| 4 | `CorrectionsModule` + chosen layout strategy + session schema 1.22 | approval: module boundary, schema |
| 5 | Full LSPRi suite, before/after record on both datasets | - |

## 7. Open questions for the maintainer

1. If A0 shows rotation is negligible, may PC be **translation-only**? That makes E2/E4 simple and exact.
2. Is an error bound of q/2 (E3/E4, e.g. ≤ 0.025 px ≈ 2 pm) acceptable for scientific results, or must the scan stay exact (E1/E2)?
3. Should "the PC of a frame" be per frame, per cube (median over wavelengths) or smoothed? This is decided by A2, but it is your call on the science.
4. ~25 min to measure PC on LbL (estimate). Is that acceptable inside one Run, or should the Run allow measuring PC on fewer wavelengths per cube?

## 8. Maintainer answers (2026-12-06)

1. Translation-only PC is fine **if measured**: A0 reports the rotation, and a threshold (largest edge displacement from rotation) decides; above it, rotation stays in.
2. A rounding error is acceptable, with **a control for it** (the grid q as a setting); 0.05 px is probably good enough.
3. Per frame / per cube / smoothed: no strong preference; A2 decides.
4. ~25 min PC on LbL is too long (a whole analysis scan is ~1 h). **Find ways to make the position measurement faster** before the unified Run.

## 9. First measurements: making the position check faster (2026-12-06, bulk run, not yet LbL)

Scripts (scratch, not kept): cProfile of 10 cubes x 26 wavelengths in one process; agreement of the wavelengths of a cube on every 10th cube
(32 cubes, 832 frames, 37.6 s in one process = **45 ms per frame**; 62 ms under cProfile).

Where the time goes (cProfile, share of 16 s): patch fits `_fit` 46 % (only ~2 Gauss-Newton iterations per patch on average, so a warm start
from the previous cube saves little); frame reads 20 %; robust spread (`np.median`) inside every fit iteration ~10 %; blurs (smoothing + sharpness)
~7 %; the interpolation kernel built in Python (`_kernel`, `math.prod`) ~5 %. Code tuning: perhaps 20-30 % in all.

Do the wavelengths of one cube sit at one position? (position against the same wavelength of the reference cube, so per-wavelength offsets cancel)

| | x | y |
|---|---|---|
| SD over the 26 wavelengths of a cube, median / max (px) | 0.015 / 0.073 | 0.019 / 0.033 |
| range of the cube median over the run (px) | 0.61 | 0.68 |
| cube-to-cube change of the median, median (px) | 0.040 | 0.017 |
| error of the median of k evenly spread wavelengths vs all 26, k = 3: median / max (px) | 0.005 / 0.013 | 0.011 / 0.030 |
| k = 5 | 0.004 / 0.013 | 0.005 / 0.021 |
| k = 9 | 0.003 / 0.013 | 0.003 / 0.016 |

**Lever:** measure k = 5 wavelengths per cube and use their median for the whole cube: 26/5 = **5x fewer frames**, error at most 0.021 px
(under the 0.025 px of q = 0.05). LbL estimate ~25 min -> ~5 min, ~4 min with code tuning. Cost: a single frame disturbed inside a cube
is no longer seen (the full check found those), and one shift per cube is applied (answer 3: fine).

**Rotation is not negligible here:** largest |angle| 1.4e-4 rad = 0.088 px at 640 px from the centre, above 0.05 px. Whether it is real or
measurement scatter (per frame) is still to check (its median per cube, and over time). Until then, rotation stays in.

To do: the same on LbL (every 10th cube); A1 (does PC help at all) before building anything.

## 10. Density control, built (2026-12-06)

The maintainer corrected the "k wavelengths per cube" idea of section 9: each frame takes its own time, so a skipped frame is **skipped time**.
Built instead (maintainer approved the design):

- **One frame in every N, in recording order** (frame times when every frame has one, else cube then wavelength), counted straight across cube
  boundaries, so the measured frames are evenly spread in time and the chosen wavelength moves from cube to cube (staggered). N is held to the
  fewest frames a cube has, so every cube keeps at least one. Default **N = 5**; 1 = every frame. Pure functions: `analysis/position_check.py`
  `recording_order`, `sample_frames`, `max_every`; the module's `run(every)`, `sampling(every)`.
- **Right-click on Position**: a spin box "Measure one frame in every [N]" and under it, before running, e.g. "14,300 of 71,700 frames, one every
  3.2 s, about 5 min" (the gap is the median time between measured frames; "no frame times" when a dataset has none). The estimate is frames x
  this machine's last measured seconds per frame (runs of 50+ frames only; 0.022 s before the first, from the bulk run with 4 workers). N and
  the speed are remembered (`position/every`, `position/seconds_per_frame`). The window's Run uses the same N.
- Nothing about N is written into `position.h5`: the frames measured are in the result. The shift of an unmeasured frame is to be **interpolated
  in time** between its measured neighbours when the correction is applied (not built; part of phase 2).

## 11. A0 on LbL: every frame (2026-12-06)

Script `tools/corrections_bench/a0_position_full.py` (read-only; per-frame numbers to an .npz outside the session). LbL, session
`2026-11-20_174644`, reference cube 0 (the reference frame's cube; the chromatic correction's cube is also 0), automatic workers (`lspr_core.perf`).

**Speed.** 69,030 frames in **861 s (14.4 min) = 80 frames/s, 12.5 ms/frame**, all measured, 41 flagged (40 cubes). Better than the ~25 min
estimate (OME-Zarr partial reads). At the default density N = 5: about 3 min.

**Position over the run (per-cube median, 7.1 h).** y drifts from +0.09 px (cubes 0-149) to +0.37 px (cubes 750-1199), steps back to +0.26-0.30 px
around cube 1200 and stays there; x stays within -0.07..+0.19 px (+0.05 -> +0.12 -> -0.01 -> +0.07). Cube-to-cube change is small (median
0.004 px x, 0.008 px y; p95 0.013 / 0.023): the movement is slow drift, no jumps.

**Wavelengths of one cube (measured against the same wavelength of cube 0).**

| | x | y |
|---|---|---|
| SD over the 26 wavelengths of a cube, median / p95 / max (px) | 0.016 / 0.020 / 0.032 | 0.034 / 0.064 / 0.092 |
| share of that variance that is a fixed offset per wavelength | 0.75 | 0.18 |
| trend with time inside a cube (9 s), y | | median 0.0007 px/s (IQR -0.0013..0.0029) |

- The scatter inside a cube is **measurement noise, not movement**: no trend in time within the cube, and in y almost all of it is random. A
  per-frame PC would therefore add ~0.03 px (y) of random error to every frame; the median of a cube's 26 frames is good to about 0.03/sqrt(26)
  ~ 0.006 px. **This favours one PC per cube (or smoothed) over per frame**: A1/A2 test it on the signal.
- The fixed per-wavelength offset in x (75 % of its small scatter) is most likely the error of the **reference cube's own frame** at that
  wavelength, carried into every cube measured against it. A per-cube median averages it out.

**Rotation.** Per frame up to 3.5e-4 rad (0.22 px at the edge), but that is scatter: the per-cube median ranges -6.7e-5..+5.5e-5 rad (edge
0.043 px), its SD over the run 1.4e-5 rad against an expected error of 0.9e-5 rad per cube, and a 25-cube running mean stays within 0.015 px
at the edge (100 cubes: 0.013 px). The running mean follows time (r = 0.52), so a **slow real rotation of at most ~0.015 px at the edge**
exists: just above the 0.01 px threshold of answer 1, well under q/2 = 0.025 px. Translation-only is defensible for a per-cube or smoothed PC;
decide after A1 (rotation can be kept at no extra cost under E1/E3).

Next: A1 on cubes 1-144 (step 1, no solution change), 300-449 (y drift) and 1200-1349 (the step back), CC only vs CC + PC per frame vs per cube.

**Found while running A1 (B6 answered early):** with a per-frame matrix the scan warps the persistent ignore mask once **per frame** into a
full-plane mask: 444 LbL cubes gave 11,544 distinct masks (12.1 GB) and a worker ran out of memory. Per-cube PC does not help (CC differs per
wavelength, so cube x wavelength is still distinct). Today's CC-only scan holds 26. **The built feature must not warp masks per frame**: e.g.
masks follow CC only plus a whole-pixel (or q-snapped) PC offset, or the mask lookup is cut to the ROI boxes before warping. A1 therefore warps
the masks with CC only in all three variants.
- **Second memory finding (A1, same day):** the scan worker's read-plan cache (`analysis/scan.py` `_read_plan`, `_read_plans`) has **no size
  limit** and holds each layout (~9 MB for 160 ROIs) alive. Harmless at ~27 layouts per run; with one layout per frame (E1) a worker ran out of
  memory. E1 needs that cache bounded (like `IGNORE_LOOKUPS_KEPT`); E2/E3 avoid it by sharing layouts. A1 scans with whole-plane reads.

## 12. A1 on LbL: does PC help the signal? (2026-12-06)

Scripts `tools/corrections_bench/a1_scan_variants.py` (scan, in memory, autosave suspended) and `a1_analyse.py`. LbL, 160 sample ROIs
(own rim), the session's metric (template shift, centroid; template from cubes 1-10 of each variant's own scan, because the session's cubes
0-9 were not scanned; spectral correction not applied). Three windows: step 1 (cubes 1-144, no solution change), 300-449 (y drift phase),
1200-1349 (the step back). Variants: **cc** = as the session; **pc_frame** = CC + PC per frame (exact, E1); **pc_cube** = CC + the cube's median PC.
Masks follow CC only in all three (section 11 findings). Whole-plane reads. Scan time for 11,544 frames: cc 174 s, pc_cube 242 s (+39 %),
pc_frame 428 s (+146 %; 4 automatic workers, one layout per frame).

| window | position range x / y (px) | variant | peak noise (pm) | \|drift\| peak (pm) | abs noise | \|drift\| abs |
|---|---|---|---|---|---|---|
| 1-144 (step 1) | 0.11 / 0.16 | cc | 181.9 | 78.9 | 2.16e-3 | 4.8e-4 |
| | | pc_frame | 181.8 | 82.0 | 2.14e-3 | 5.3e-4 |
| | | pc_cube | 181.8 | 80.5 | 2.15e-3 | 5.7e-4 |
| 300-449 | 0.13 / 0.10 | cc | 159.6 | 3485 (real signal) | 1.71e-3 | 1.0e-2 |
| | | pc_frame / pc_cube | 159.8 / 160.1 | 3498 / 3498 | 1.71e-3 | 1.0e-2 |
| 1200-1349 | 0.07 / 0.16 | cc | 113.5 | 613 | 1.52e-3 | 1.3e-3 |
| | | pc_frame / pc_cube | 113.0 / 113.4 | 594 / 594 | 1.51e-3 / 1.52e-3 | 1.4e-3 |

- **Noise: no change.** Per-ROI ratio PC/CC median 1.000, 0.999, 0.998 (95 % interval of the median within 0.995-1.001); 0-4 of 160 ROIs
  move by more than 3 % either way. Expected: the cube-to-cube position jitter is 0.004-0.013 px, far below the ~0.14-0.2 px where a shift
  reaches a third of the noise (`position_limits_sensitivity_2026-12-06.md`).
- **Drift: changes of 10-20 pm, either sign** (+10.7 / +9.4 pm in step 1, +19 pm in the drift window, -20 pm at the step back), against a
  per-cube peak noise of 110-180 pm. That size matches the sensitivity study (0.16 px -> ~15 pm). PC does not lower the step-1 drift
  (79 -> 80-82 pm). The absorbance drift is slightly larger with PC in step 1 and at the step back.
- The CC-only peak position does correlate with the measured shift over time (regression 100-1800 pm per px), but that is **shared timing, not
  cause**: removing the shift changed the drift by only 10-20 pm, not the 100-300 pm those coefficients would predict.
- Per frame vs per cube: the same within 0.5 pm of noise and 1 pm of drift; per cube costs 39 % instead of 146 % scan time.

**Verdict (proposed, maintainer to decide): no-go for applying PC to this recording.** It moved at most 0.45 px, slowly, and the
correction changes the results by <= ~20 pm, about a tenth of the per-cube noise, with no consistent direction. The position check keeps its
value as a monitor (it would show a recording that moves by 0.5 px or more, where the sensitivity study predicts a real effect). If PC is
built later, the data say: one PC per cube (not per frame), translation plus at most a slow rotation, and masks/read plans must not be per frame.

## 13. Maintainer decision after A1 (2026-12-06): build it as an option

Build the position correction anyway, **optional**, with the user deciding from a measured hint. Answers:

- **Hint: "Estimate effect" only** (no rule-of-thumb estimate): an in-app A1 on a few stretches of cubes where the position changes most, with and
  without PC, reporting the noise and drift change per ROI in pm.
- **Rotation: translation + rotation** (per-cube median). Snapped like the shift: angle grid q / (half image diagonal), so the edge moves by <= q/2.
- **Masks: CC exactly + the PC rounded to whole pixels** (integer offset of the CC-warped mask, cached per offset).
- **Scope: chromatic and position stay separate** (no unified Run; "we will have them separated in the end"). Section 5's single Run is dropped.
- One PC per cube (median of the cube's measured frames; cubes without one interpolated in time), q-snapped (setting, default 0.05 px).

## 14. Part A built (2026-12-06; uncommitted until the maintainer says)

Maintainer approved session schema 1.22 and `CorrectionsModule` as the one source of transforms.

- `image_tools/corrections/position_table.py` (pure): `PositionTable` (one snapped rigid shift per cube; `matrix`, `mask_offset`, JSON) and
  `build_table` (per-cube medians -> every dataset cube: reference cube = identity, unmeasured cubes linear in time (cube start times; cube order
  without), held beyond the ends, re-based on the chromatic correction's cube, shift snapped to q, angle to q / half diagonal).
- `image_tools/corrections/module.py` `CorrectionsModule`: `affine_for` (ROIs: P(c) o C(l)), `mask_affine_for` / `affine_between(_memo)` /
  `warp_mask(_between)` (masks: C(l) then whole-pixel offset), `transform_changed`, undoable switch and table, `state()` / `restore_block()`.
- Wired: scan source (`analysis_scan_source`), staleness check trigger, frame-table cache, image panel (ROI drawing, queries, masks, array,
  Find*, feature map, scope binding, mask tab), histogram. Chromatic tab, landmarks, auto transforms, export keep `ChromaticModule`.
- Session 1.22: optional "position_correction" block (`storage/session.py`), captured / restored in `app_rewrite`; the session carry to an export
  leaves it out (the exported pixels have other coordinates: the correction would have to be measured again).
- Corrections tab, Position group: a wand (checkable) beside the Position button; `PositionCheckModule.correction_table` builds the table only
  from an up-to-date result; a new check while on replaces the table (moved cubes out of date). Tooltip: largest shift, distinct positions, grid.
- `analysis/scan.py`: the worker's read-plan cache is bounded (`READ_PLANS_KEPT` = 64).
- Tests: `tests/unit/test_lspri_corrections_module.py` (15), `tests/integration/test_lspri_position_correction.py` (4); schema pins -> 1.22.

Part A committed and pushed 2026-12-06 (eva d906e08, umbrella 2923e64).

## 15. Part B built: Estimate effect (2026-12-06; uncommitted)

The in-app A1: the user's hint for deciding whether to switch the correction on.

- **Where**: Corrections tab, right-click Position -> **Estimate effect** (icon `scale`, vendored into `packages/lspr_ui`). Offered only when an
  up-to-date check exists and no check is running; while it runs the entry is **Stop Estimate effect**, and the status bar shows it as a task with
  Stop (`TASK_ID` "checks.position_effect").
- **What it does** (`analysis/position_effect.py`, pure + runner; `selection/position_effect_module.py` runs it on a `threading.Thread`):
  1. The table as the wand would apply it (`correction_table`, based on the CC cube) -> per-cube movement (shift + rotation at the image corner).
  2. `choose_windows`: up to 3 non-overlapping stretches of 40 cubes where the movement changes most.
  3. Scans those cubes twice into memory (never into the session's scan store): with the current transforms ("off") and with a temporary
     `CorrectionsModule` with the table on ("on"); template cubes added when the metric is the template shift.
  4. Fits the metric of every sample ROI (`RoiToolbox.sample_ids`) in the Sensorgram helper process (`TracePool.run`), with the user's formula
     and metric settings; the response metric is refused (it needs a plan).
  5. Per stretch: noise = SD of cube-to-cube differences / sqrt(2) (blind to slow trends), median over ROIs; ROIs better / worse (> 3 % change);
     |drift| = last fifth minus first fifth. Verdict: worth switching on if noise drops > 3 % in every stretch, worse if it rises > 3 %, else optional.
- **Report**: a non-modal window, one row per stretch (Cubes, Moved px, Noise off / on pm, Noise change, ROIs better / worse, |Drift| off / on pm)
  and the verdict; the wand's tooltip adds "Last estimate: ...". Cleared with the dataset / session. Nothing is saved.
- **Real data (LbL, A0 table, template metric, 160 sample ROIs)**: 158 s; windows 25-64 / 345-384 / 2572-2611 (0.30 / 0.25 / 0.25 px); noise
  210 -> 211, 160 -> 160, 145 -> 146 pm (change -0.1 to +0.0 %); drift change -9 to +10 pm. Verdict "no clear effect, optional": agrees with A1.
- Tests: `tests/unit/test_lspri_position_effect.py` (7), `tests/integration/test_lspri_position_correction.py` (+2 menu / report).

Still open: the q grid has no UI (0.05 px); B4 (staleness-check time with many distinct affines) and a real scan with the correction on
(layouts per run, speed) to measure on LbL; the wand makes 2 undo steps (switch + table) where one would do.

## 16. Benchmark B on LbL: a real scan with the correction on, and the q grid (2026-12-07)

Scripts `tools/corrections_bench/b_scan_with_correction.py` (one variant per process: the app's own scan source `analysis_scan_source`, table
built as the wand builds it from the A0 result, the session's out-of-date check against its `scan.h5`, scan in memory, fits in `TracePool`) and
`b_analyse.py`. LbL, 160 sample ROIs, template-shift metric, 8-core / 32 GB machine. Largest shift 0.43-0.45 px, so **every cube's mask
offset is (0, 0)**: on this recording the masks do not move at all.

**Correctness (all pass).**
- App scan without PC = A1's `cc` (independent script, whole-plane reads): **bit-identical**, 3.7 M values.
- App scan with PC unsnapped (q = 0) = A1's `pc_cube`: **bit-identical** (the table's re-basing and interpolation agree with A1's matrix code).
- Out-of-date marks after switching on: exactly the cubes whose matrix is not the identity, for every q (e.g. 2,649 of 2,655 at q 0.05; 0 extra, 0 missing).

**Full run, q 0.05, on vs off.**
- Noise unchanged: 130.7 -> 130.4 pm over the run; per ROI ratio median 0.999 (0.964-1.016); in 66 stretches of 40 cubes 0.995-1.002, none beyond 3 %.
- The correction moves the peak position **systematically with the shift**: the part shared by all ROIs correlates +0.98 with |shift|,
  ~220 pm per px in y (per ROI 125-312 pm/px, IQR), ~80 pm/px in x; up to +88 pm at the largest shift; RMS on - off per ROI 60 pm (largest 229).
  This is what the correction is supposed to do if the image moved, but these data cannot tell which trace is the truer one (A1: drift not lower).
- **Cost: scan 447 s -> 1,124 s (+152 %, 155 -> 61 frames/s), peak memory 5.9 -> 13.2 GB.** Memory: each scan worker keeps up to 64 read plans
  (`READ_PLANS_KEPT`) and 64 ignore lookups (`IGNORE_LOOKUPS_KEPT`), each holding a ~9 MB layout; off has 26 layouts per run, on fills both caches
  (~1 GB per worker x 8). Speed: each worker builds layouts for 26 wavelengths x each new position it meets (`LayoutCache` 40 entries).
- Out-of-date check (B4): snapshot 2.7 -> 5.1 s (GUI thread, but read in 15 ms slices by `FrameCacheWarmer`), plan + hash + compare in the check
  process 2.8 -> 6.9 s (26 -> 1,222 distinct affines).

**q sweep (cubes 0-449; off: 84 s, 140 frames/s, check 2.7 s, 5.7 GB, noise 168.0 pm).**

| q (px) | positions | affines | check (s) | scan (s) | frames/s | GB | RMS vs q=0 (pm) | worst cube (pm) | noise ratio on/off | RMS vs off (pm) |
|---|---|---|---|---|---|---|---|---|---|---|
| 0 (exact) | 2,655 | 69,030 | 51.6 | 372 | 31 | 13.0 | 0 | 0 | 0.9991 | 50.0 |
| 0.01 | 991 | 25,766 | 25.9 | 385 | 30 | 13.1 | 7.3 | 90 | 0.9991 | 51.4 |
| 0.02 | 323 | 8,398 | 13.8 | 319 | 37 | 13.1 | 9.4 | 93 | 0.9994 | 50.3 |
| 0.05 | 47 | 1,222 | 5.3 | 185 | 63 | 12.9 | 20.4 | 129 | 0.9994 | 43.1 |
| 0.1 | 14 | 364 | 3.6 | 116 | 101 | 13.0 | 37.7 | 361 | 0.9995 | 39.0 |
| 0.2 | 6 | 156 | 2.7 | 114 | 103 | 12.9 | 38.9 | 361 | 0.9999 | 34.7 |

- **Noise does not depend on q** (0.999-1.000 for all). q changes only the systematic part (how exactly the trace follows the measured shift).
- **The check time follows the number of distinct affines**: exact (q 0) costs 52 s per check, after every edit; q 0.01 26 s. Not usable.
- q 0.01 is still 7 pm from exact (expected from rounding alone: < 1 pm): binary pixel membership makes a ROI's pixels change in steps as its edge
  crosses pixel centres, so the trace follows the shift in steps of a few pm whatever q is.
- q 0.05 keeps ~40 % of the 50 pm correction's size as error (20 pm), at 2.2x the off scan time; q 0.1 is nearly as fast as off but has 361 pm cubes.
- Memory is ~13 GB for every q (the caches fill whatever the count): a cache bound, not q, decides it.

**Proposals (not built):** (1) memory: bound the worker caches by the layouts one cube needs (~32) or by bytes; measure. (2) speed: hand
each worker cubes that share a position (order the jobs by the table's position) so layouts are reused. (3) q control: offer a few steps only
(e.g. 0.02 / 0.05 / 0.1), never exact or 0.01 (the check alone 26-52 s); default stays 0.05.

## 17. The three proposals built (2026-12-07)

**Memory** (`analysis/scan.py`): a worker's read plans and ignore lookups no longer keep their layout alive; a layout's entries are dropped when
the layout is freed (`weakref.finalize`, holding the worker only weakly so a dropped worker is freed too). The layouts alive are the
`LayoutCache`'s 40. One worker after 100 corrected cubes: caches 416 MB (layouts 302, plans 101, lookups 13; without the correction 270 MB).
The automatic worker count now assumes 1.3 GB per worker when the cubes need different layouts (`_SCAN_WORKER_BYTES_VARYING`, measured
~1.25 GB), 600 MB otherwise, so a machine with less memory starts fewer workers instead of running out.

**Speed** (`scan.group_by_layouts`, called by `scan_cubes`): cubes that need the same layouts (same ROIs, subset and affines) are handed out next
to each other, groups in order of first appearance, cubes in order inside a group; a run with one group keeps its order exactly. Layout work for
300 cubes 475 -> 190 s.

**Grid** (Position right-click > **Correction grid**: 0.02 / 0.05 (default) / 0.1 px; `ui_state` `position/grid_px`): the wand and Estimate effect
build on it; changing it while the correction is on rebuilds the correction (undoable; the cubes whose rounded position changes go out of
date). Exact and 0.01 are not offered (the out-of-date check alone 26-52 s after every edit).

**Measured on LbL after the change (all numbers bit-identical to before: raw means and traces, full off / full on 0.05 / 0-449 at 0.02 and 0.1):**

| run | before | after |
|---|---|---|
| full, off | 447 s, 5.9 GB | 401 s, 5.9 GB (same code path; run-to-run spread) |
| full, on q 0.05 | 1,124 s (+152 %), 13.2 GB | **516 s (+29 %), 8.3 GB** |
| 0-449, off | 84 s, 5.7 GB | 76 s, 5.7 GB |
| 0-449, on q 0.02 | 319 s, 13.1 GB | 197 s, 8.0 GB |
| 0-449, on q 0.05 | 185 s, 12.9 GB | 125 s, 8.0 GB |
| 0-449, on q 0.1 | 116 s, 13.0 GB | 93 s, 8.0 GB |

Not changed: the out-of-date check's time per grid (section 16) and the GUI-thread snapshot (read in slices).
