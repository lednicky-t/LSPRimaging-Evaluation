# Background tab audit (2026-12-16)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Fifth ribbon-tab audit, after `corrections_tab_audit_2026-12-16.md`. The audit itself changed no code; the fixes are in **Built** at the end. Probes are in the session scratchpad
(`bg_audit/probe_mask.py`, `probe_refroi.py`, `probe_dilate.py`, `probe_tab.py`); they call the real pure functions and an offscreen `BackgroundTab`.

**Scope.** `panels/image/background_tab.py`; `image_tools/background/` (`model.py`, `module.py`, `estimate.py`, `apply.py`); the background parts of
`image_tools/preprocess.py`, `panels/image/render.py`, `panels/image/panel.py`, `analysis/scan.py`, `analysis/scan_fingerprint.py`,
`analysis/provenance.py`, `analysis/tasks.py`; `domain/ignored_pixels.py`.

**Checked and fine:**

- Display, scan and the reference `compute_cell` pass the same inputs (every ROI, detection settings, warped processed-space mask); the render's
  ROI-exclusion and weights caches are bit-identical by contract.
- The estimate runs off the GUI thread (render thread, scan workers). The View toggle stores nothing; the cursor readout and Histogram keep describing
  the real data.
- A ROI edit re-renders pixels only when the estimate uses ROIs (`_rois_change_pixels`); a changed setting reaches the scan hash (`recipe_of`), and
  `layout_is_global` / `masks_are_global` cover the whole-frame dependence.
- Divide-only, NaN never filled, background <= 0 gives NaN.
- Session restore is not undoable and emits once; the tab re-syncs without pushing back (`_syncing`).

## Bugs

**B1. "Exclude mask" does nothing in the app.** `ignored_pixel_mask` passes the ignore mask on only when
`AreaRoiDetectionSettings.ignore_marked_pixels` is True. That field defaults to False and nothing in the app sets it (only `Spectra` calls
`set_detection_settings`, for `formula_key`); only tests and `tools/bg_study` set it. Probe (bright 60,000-count masked patch on 3,000 substrate,
sigma 24): the estimate beside the patch is 13,168 with the toggle off **and** on; the substrate there is flattened to 683 instead of ~3,000.
Display, scan and reference implementation all agree, so nothing looks inconsistent: the button is simply inert. Scans made with it "on" also
pay for whole-mask hashing (`masks_are_global`) for nothing.
Fix: the Background toggle alone decides (drop the `ignore_marked_pixels` gate on the background path, or set it with the toggle). Changes stored
numbers for any session that had the toggle on: bump `SCAN_ALGORITHM_VERSION`.

**B2. "Exclude ROIs" also cuts out the reference ROIs, so the substrate the reference measures is guessed from outside it.** `roi_exclusion_mask`
takes every ROI, whatever its role, and excludes a disk of 1.35 x its reach radius (a rectangle's half diagonal). Under a large reference ROI the
estimate is then extrapolated from far away (beyond ~3 sigma: the global-median fallback). Probe (synthetic uneven lamp, particle transmitting
0.800, reference rectangle ~260 px away, sigma 48, bin 8):

| Reference ROI | no removal | removal today | removal, sample ROIs only excluded |
|---|---|---|---|
| 60 x 60 px | 0.7163 | 0.7928 | 0.7970 |
| 150 x 150 px | 0.7202 | 0.7758 | 0.7973 |
| 250 x 250 px | 0.7278 | 0.7642 | 0.7979 |

So with a large linked reference, removal recovers only about half of the lamp error. Synthetic data only; real size to be measured on a session
with linked references. Fix (science, check in first): exclude only sample ROIs (`role == "sample"`); possibly a shape-true exclusion for
rectangles / masks instead of a disk around the bounding box (S2). Changes stored numbers: bump `SCAN_ALGORITHM_VERSION`; the provenance digest
and `layout_is_global` would then follow sample ROIs only.

**B3. Changing Sigma, Bin, Exclude or dilatation while removal is off makes the whole scan out of date.** `recipe_of` stores
`asdict(settings.background)` whatever `flatten_background_enabled` is, so every field is in every cell's hash although none can change a number
while removal is off. The natural way to tune Sigma (View the estimate first, switch removal on later) therefore marks every cell stale, and
Update rescans everything for identical numbers. Fix: record only `{"flatten_background_enabled": false}` (plus mode) while off. That changes the
hash of every existing scan file with removal off once; to avoid a full rescan, recognise the old form the way `stamped_by_previous_formula` /
`ScanStore.restamp` does. Decision needed.

**B4. Every Sigma / dilatation step is its own undo step, render and staleness check.** Probe: 8 mouse-wheel notches on Sigma = 8 "Image
processing" undo entries and 8 `background_model_changed`. Fix: give the command a `merge_key` + window (the undo manager already merges
snapshot commands, as Rotate's nudges do) and a clearer label ("Background removal").

## Speed

**P1. The exclusion dilatation is redone for every frame.** `_combined_exclusion_mask` dilates the full combined mask each call
(`ndimage.binary_dilation`, `iterations=N`), after the cached ROI part was combined. Probe at 1269 x 742, 252 ROIs, bin 8: 8.7 ms/frame at 0 px,
18 ms at 5, 25 ms at 20, 36 ms at 100: a 20 px dilatation triples the cost of every rendered and scanned frame. Fix: dilate the cached ROI part once
(dilation of a union = union of dilations) and dilate only the per-frame part (mask, NaN corners); bit-identical, so no version bump.

## Smaller

- **S1.** The dilatation grows a diamond, not a disk (default cross structure): "20 px" grows 20 px along the axes but 14 px along the diagonals.
  Use a disk, or say "city-block". A disk changes numbers when dilatation > 0 (bump).
- **S2.** Rectangle and mask ROIs are excluded as a disk around their bounding box (x 1.35): a long thin rectangle hides much more substrate than it covers.
- **S3.** `BACKGROUND_INFO_HTML` says analysis repeats the estimate "currently also for every ROI": stale since the scan (one estimate per frame).
  Its timings (22 ms/frame at 8x8) also predate the weights cache; P1's 8.7 ms is a 252-ROI synthetic frame.
- **S4.** A session holding a binning that is not an option (e.g. 3, hand-edited) shows "2x2" while the estimate uses 3; the next edit writes 2.
  A session with Sigma below the bin rule (12 / 8x8) is kept as is (the rule is applied only on edits). Rare.

## Noted, not a bug

- The ROI exclusion is not moved by the chromatic / position correction (deliberate, `analysis/tasks.py`: the 35 % margin is meant to cover it).
  The margin is `max(1.35 r, r + 2)`: 2 px for a 4 px-radius ROI. With a strong chromatic scale near the image edge it may not cover it; the effect
  on a sigma-48 estimate is small. Revisit only if B2's fix touches the exclusion anyway.
- "the background toggle" in the eva `CLAUDE.md` not-built list is the second toggle planned for the Analysis section, not this tab.

## Built (2026-12-16)

Maintainer's decisions: B2 only sample ROIs are excluded; B1 the Exclude-mask button (it exists: mask icon in the Exclude group) must work;
B3 the maintainer proposed switching removal off on every settings change, Claude proposed fixing the hash instead (below; the
auto-off is open as an extra); everything else as proposed. S2 not built (with B2 only sample ROIs, mostly circles, are excluded).

- **B1** `estimate._combined_exclusion_mask` excludes `external_mask` whenever it is given (the callers give it only with "Exclude mask" on);
  `mask_settings` is kept in the signatures and not read. `provenance.background_exclusion_digest` no longer records `ignore_marked_pixels`.
- **B2** `roi_exclusion_mask` skips reference ROIs (`roi_links.is_reference`); the provenance digest records sample ROIs only; the render
  cache key holds the roles. `layout_is_global` still covers every ROI (conservative: moving a reference ROI still makes cells stale).
- **B3** `scan_fingerprint.background_recipe`: removal off records the fixed `BACKGROUND_OFF_RECIPE` (= the 2026-12-16 defaults, so stored
  cells with removal off and default settings keep their hash; off with other settings: stale once); removal on records every field plus
  `BACKGROUND_METHOD_VERSION = 2`, which makes stale exactly the cells B1/B2/S1 can change. `SCAN_ALGORITHM_VERSION` not bumped.
- **B4** Sigma and dilatation steps closer than 1.5 s merge into one undo step (`begin_batch(merge_key=...)`); label "Background removal settings".
- **P1 + S1** `grow_exclusion`: an exact Euclidean disk via `cv2.distanceTransform` (equal to scipy's EDT, tested), ~5 ms whatever the size;
  `grown_roi_exclusion` / `RoiExclusion` grow the ROI part once per run (render cache, scan worker), a mismatched dilatation raises. Unrotated
  frame, 20 px: 25 -> 12 ms; frames with rotation corners pay ~6 ms for the per-frame part.
- **S3** info text; **S4** `restore_settings` snaps a binning that is not an option down to one (WARNING logged).

Tests: `tests/unit/test_lspri_background_tab_audit_fixes.py`; `test_lspri_rewrite_image_refresh_speedups.py` follows the new cache.
