# One Run, one Apply, one transform per frame: chromatic + position correction (plan, 2026-12-06)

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
