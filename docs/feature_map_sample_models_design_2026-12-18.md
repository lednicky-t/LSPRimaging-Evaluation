# Feature map on any sample: spots, stripes, or the sample ROIs as the clean model (design proposal, 2026-12-18)

> **Status: open.** Work list item 13: design written, awaiting answers to Q1-Q3; nothing built. All open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Status: **proposal, not built, not yet agreed.** Nothing in `src/` changed. Not run on data yet.

## Why

The Feature map (`image_tools/mask/feature_map.py`) finds dust, scratches and damaged nanostructure, but only on a sample of **round
dark spots of one size**: it finds the spots itself (`find_disks`) and stops with "No nanostructure disks found in the picture." on
anything else. The striped samples (`stripe_roi_pattern_design_2026-12-18.md`) have scratches (bottom right, x ~1000-1100, stripes differ
by 7 % there against 0.6-2.5 % elsewhere) and no way to find them automatically.

## Decisions so far (maintainer, 2026-12-18)

- Make the Feature map work for more than one sample geometry; spots and stripes now.
- Also allow the **sample ROIs as the clean sample model**: the workflow is to place sample ROIs of the intended geometry first (Find*,
  Array, Stripes or by hand), then find the defects against them and mark them in the ignore mask.
- Keep today's automatic spot finder as the fallback when there are no ROIs, **and add an automatic stripe version** next to it.

This revises the 2026-11-03 decision "the Feature map uses no ROIs" (`roi_feature_detection_2026-10-29.md` s.10, rule `lspri-mask.md`).
What that decision protected stays true (see "What stays"): the whole picture is searched, not only ROIs, and moving ROIs after a run
does not change or drop the result.

## How the Feature map works today (the parts that matter here)

1. Mean over the chosen cubes, log intensity at every wavelength, aligned on one frame (chromatic model), geometry applied.
2. `find_disks` + lattice completion + `refine_centres`: the spots and their centres, from the picture.
3. Per wavelength, twice in turn: **shading** (a local plane through 8 px block medians, from pixels far from every spot) and the
   **spot model** (`_RadialModel`): the picture as a function of the distance `r` from the nearest spot's centre, 0.5 px bins. Inside
   a spot the model is the **median of its 9 nearest spots' profiles** (so a half-damaged spot does not model itself); at the edge and
   in the halo it is the spot's own profile.
4. The deviation from shading + model is fitted per pixel over the wavelengths as `g + s * c(wl)`: `g` = dirt (flat over wavelength),
   `s` = nanostructure change (where `c`, the model's spectral shape, varies enough).
5. `score`: `g` and `s` divided by their robust spread **per distance bin, pooled over all spots**, then seeds (`certainty`), size
   limits (`dirt_min` 2 % of the light, `structure_min` 10 % of the contrast), growth, kinds, the border and rim rules.

Steps 1, 4 and the kinds / margin / selection after step 5 do not depend on the geometry. What does: step 2 (finding the copies), step 3
(the model and its bins) and the parts of step 5 that use `r`, `radius` and `which` (spread per distance bin, the rim of a spot cut by the
border, `structure_max_share` of a disk's area, `_notch_rims`).

## The proposal: one idea, "copies of an intended structure"

Today's spot model is already a model of *copies*: every spot is a copy of one intended spot, and a pixel is judged against the same
place in the copies around it. Make that explicit and let three **sources** provide the copies:

| Source | Copies | Position inside a copy (the model's bins) | Neighbour copies (whose median is the clean model) |
|---|---|---|---|
| **Spots (auto)**, today | found spots | distance from the centre, 0.5 px | 9 nearest spots |
| **Stripes (auto)**, new | short segments of each found stripe | offset across the stripe, 0.5 px | the same segment (same x) on the nearby stripes |
| **Sample ROIs**, new | sample ROIs of the same shape and size | circle: distance from the centre; rectangle / other: (dx, dy) whole-pixel offset in the ROI's frame | see "Which ROIs are copies" |

One **copy model** interface (pure numpy, in `image_tools/mask/`) answers for each source: which copy a pixel belongs to, its bin inside
the copy, the neighbour copies of each copy, the core (where the level is measured), the reach (how far around a copy its model holds)
and the copy's area. `prepare` and `score` use only this interface; today's `which` / `r` / `radius` become the spot source's answers.

### Stripes (auto)

- Copies come from `roi/stripe_finder.py` (`find_stripes`, already finds every band's edges per column, follows tilt and bow, flags the
  ruler gap and the seal stripes): no new detector.
- **Why segments and "same x" neighbours.** On this dataset the film **changes continuously along a stripe** (~0.25 nm of resonance per
  pixel in x). So the parts of one stripe are *not* copies of each other; the stripes at the same x are (they agree within 0.6-2.5 %).
  The model at a pixel is the median, over the ~8 nearest stripes, of the profile across the stripe in the same short x window (the
  segment length is a setting, default ~ the stripe width, 26 px).
- Gaps (bare substrate) are modelled the same way (a gap is a copy of the other gaps), so a scratch over a gap is found too. Shading is
  fitted as now.
- The ruler gap and the seal are excluded from the copies (they are not copies of anything) and searched against shading only.

### Sample ROIs

- **ROIs give the intended geometry, not the search area.** Every pixel of the picture is still searched; pixels away from every copy are
  judged against shading only, as between the spots today.
- **Each copy's position is refined from the picture** (the radial fit for circles as now; a small shift search for other shapes,
  accepted only below ~1.5 px as in `refine_centres`). A ROI placed one pixel off would otherwise show a false crescent at its edge.
- **The model window is larger than the ROI.** A sample ROI usually covers only the inside of the structure (`roi/edge_size.py`: the ROI
  holds only pixels that look like the inside). The copy reaches to the halo (`halo_factor` x the ROI's size, as for spots).
- Reference ROIs are not copies; their pixels are searched against shading (and against the gap model when they are Stripes gaps).

### Which ROIs are copies (the one real choice in this design)

The neighbours decide what "normal" is. Spots on one array: nearest in space is right. Stripe rectangles: nearest in space is **wrong**
(the next column along the same stripe, 20 px away, has ~5 nm different film; the same column on the next stripe, 53 px away, is the
true copy). Options:

- **(a)** nearest copies of the same shape and size, but **across the direction the sample changes**: the Stripes array recipe knows
  the stripe direction and each ROI's column, so its ROIs take neighbours from the same column; every other ROI takes nearest in space.
- **(b)** a user setting "copies are: nearest / same column / same row".
- **(c)** neighbours = the copies whose clean picture is most similar (picked from the data). Most general, but harder to verify and it
  can hide a defect that several copies share.

Recommendation: **(a)**, it follows the geometry the user placed, needs no new setting and is explainable. (b) can be added later if a
sample needs it.

## What stays

- Kinds (light-blocking, light-adding, weaker / stronger resonance, faint), margin, the result as a selection, Add to mask, undo: unchanged.
  `prepare` (slow) and `score` (~2 s) stay split; the source and its settings join `stage_a_key`.
- The whole picture is searched. The ROIs are read **once, at Run**; moving ROIs afterwards keeps the result (as today); new rotation /
  crop / chromatic model still drop it.
- **Spots (auto) results stay bit-identical**: the refactor to the copy interface comes first, alone, with a test that compares the old
  and new maps on the existing synthetic data and on one real spot dataset.
- No saved data format changes: the Feature map result is not stored in the session; only the chosen source is a remembered UI setting.

## UI

One explicit choice in the Feature map settings: **Clean model: Spots / Stripes / Sample ROIs**. No automatic switching (a control does
what it says). If the choice cannot be used (no spots found, no stripes found, no sample ROIs), the run stops and says why in the
status bar and the task row, as today.

## Limits (said now so they are not a surprise later)

- A defect present on **most neighbour copies** becomes part of "normal" and is not found. Risky case: a scratch running **along** a
  stripe across several neighbouring stripes at the same x; a scratch across the stripes or a single dirty stripe is fine.
- The spread is pooled per bin over all copies: where copies differ a lot naturally (the stripes at x ~1000-1100 already differ 7 %),
  the limits rise and faint defects there are missed. This is the honest answer, not a bug; the result says how many copies it used.
- `s` (nanostructure change) needs the model's spectral shape `c(wl)`; on the thin film right of x ~1150 (T -> 0.93) it may be too
  weak, and only `g` (dirt) is judged there (as on the substrate between spots today).

## Check plan

1. **Refactor only**: the copy interface with the spot source; old vs new maps identical (bit for bit) on the synthetic tests
   (`tests/unit/test_lspri_feature_map.py`) and on one real spot dataset.
2. **Stripes, synthetic**: `tests/_stripe_synth.py` plus painted defects of known size and contrast: a dot on a stripe, a dot in a gap,
   a scratch across the stripes, a scratch along one stripe, a scratch along three neighbouring stripes. Expected: all found except the
   last, which is documented as missed.
3. **Stripes, real**: `E:\Work\Papers\Library depositions (Peter, Attila)\LCTF measurements\bulk\Ome-zarr\images_1289x797_317x27_c88FZ_u16.ome.zarr`.
   Report: features found per kind, a close-up of every feature for checking by eye, false-feature count on a clean region chosen by the
   maintainer, the scratches at x ~1000-1100. Compare **Stripes (auto)** with **Sample ROIs** on the Stripes tool's ROIs (they should agree).
4. **Sample ROIs on spots**: on a spot dataset with Find* ROIs, compare with Spots (auto): agreement expected; differences listed and explained.
5. Timings of `prepare` and `score` per source on the real datasets.

## Build order (each step its own commit in the eva repo, then the umbrella bump)

1. Copy interface + spot source (no change in behaviour, step 1 of the check plan).
2. Stripes (auto) source + the UI choice.
3. Sample ROIs source (circles first, then rectangles / other shapes).
4. Real-data check (steps 3-5), results added to this note; rule `lspri-mask.md` updated ("uses no ROIs" -> "reads ROIs once at Run
   when the source is Sample ROIs").

## Later: other features that assume round spots (survey 2026-12-18, from reading the code, nothing run)

The maintainer asked to make "most features" more versatile; the Feature map comes first. The rest, for later:

| Feature | On stripes | Why |
|---|---|---|
| Feature map | no | this note |
| Edge-based spot size (`roi/edge_size.py`) | no | measures a round spot's radius; not needed for stripes (the Stripes tool sizes its rectangles) |
| Find* / array finder (`roi/array_finder.py`, `array_detection.py`) | no | looks for a lattice of spots; the Stripes tool is its stripe counterpart |
| Chromatic auto landmarks (`image_tools/chromatic/auto_landmarks.py`) | partly | rejects stripes on purpose (`_trackability`: a stripe slides along its length); on a striped sample only stripe ends, corners and dirt are usable; may find too few landmarks: check on the bulk dataset |
| Mask Scan / Auto mask (`transient_detection.py`) | should work | compares frames, no sample model; not tried on stripes |
| ROI scan (`analysis/frame_reduce.py`) | yes | any ROI shape |
| Selection tools, Local contrast, Threshold | yes | no sample model |

## Open questions for the maintainer

- Q1: which ROIs are copies: (a) / (b) / (c) above. Recommendation (a).
- Q2: stripe segment length (how far along x the "same place" reaches): default ~ the stripe width (26 px here)? Shorter follows the film
  gradient better, longer is less noisy.
- Q3: on the real dataset, a clean region to count false features in (x, y range), and which scratches you already know of.
