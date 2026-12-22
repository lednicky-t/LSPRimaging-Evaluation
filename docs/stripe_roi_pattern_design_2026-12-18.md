# Stripe ROI pattern: automatic sample + reference rectangles for striped samples (design proposal, 2026-12-18)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Status: **proposal, not built, not yet agreed.** Written after looking at the dataset below.

## The dataset

`E:\Work\Papers\Library depositions (Peter, Attila)\LCTF measurements\bulk\images\`: 8559 TIFFs `imLCTFatWL<nm>Frame<n>.tiff`,
1300 x 900 px (binning 4), 470-720 nm in 10 nm steps plus WL0 (dark), ~317 frames per wavelength (time series, bulk run).

Measured on WL650 frame 0 (scratch scripts, not kept):

- **15 dark stripes** (deposited film), ~26.5 px high, alternating with ~26.5 px bright gaps (bare substrate). **Period 53.2-53.3 px**, very
  regular, including across the ruler.
- **Tilt ~0.07 deg** (1 px over 800 px). Small, but larger than nothing against a 4 px edge margin.
- **Edges blurred ~3-4 px**: a sample/reference core needs an edge margin.
- **Ruler** sits in the gap at y 464-486: anomalous (23 px, mean 43.8k vs 53.7k for normal gaps). Not a valid reference.
- **Seal** (dark wavy band) at top (y < 56) and bottom (y > 850); the top dark stripe (y 63-89) reads ~0.56 transmission vs ~0.475 for the
  inner stripes at 650 nm, x 600 -> edge stripes need checking, maybe exclusion.
- **Along x the film changes continuously, no plateaus**: transmission minimum moves from > 720 nm (x < 450) to ~540 nm (x ~ 1200);
  roughly 0.25 nm of resonance per pixel in x 450-1150. Right of x ~ 1150 the film is thin (T -> 0.93). Left of x ~ 450 the minimum is out of
  the measured range.
- **Stripes are equivalent**: at the same x the inner stripes agree within ~0.6-2.5 % (600 nm, x 500-900); worse near x 1000-1100 (scratches
  bottom right, 7 %).
- Illumination varies ~25 % along x and somewhat along y: references must be **local** (the gaps directly above/below, same columns).

Consequence for column width: a column w px wide averages ~0.25*w nm of resonance spread. 50 px -> ~13 nm broadening; 10-20 px -> 3-5 nm.
With 13-15 stripes x ~18 px core height a 10 px column still has ~2500 px per column (good SNR).

## What exists that it can build on

- `Rectangle(width_px, height_px, angle_deg)`, `MaskShape` (free-form, can hold several pieces), linked references (`reference_roi_ids`,
  many-to-many: `toolbox.references_of` / `samples_of`), `group_id` on ROIs.
- Manual Array (`roi/array_layout.py`, `roi/array_stamp.py`) can stamp a sample + 2 linked reference rectangles on a 15 x N lattice today,
  but: shared gaps are stamped twice (overlapping references), links are only within one node, ruler/seal references must be deleted by hand.
- A ROI's built-in rim is **wrong** here: a rim around a stripe rectangle includes the same film left and right. Linked gap ROIs are needed.

## Proposed tool ("Stripes" pop-out in the ROIs tab, next to Array / Find*)

Pure module (no Qt), e.g. `roi/stripe_layout.py`, plus a pop-out with a live ghost preview; Apply = one undo step.

1. **Input**: the reference frame image (or the wavelength sum); optional area selection = region to use (excludes seal, bad corners).
2. **Bands**: per column (not once globally), take the row profile of that column and find dark/bright bands by half-level crossings
   (subpixel). Per-column detection follows tilt and bow without rotating rectangles. Check regularity against the global period.
3. **Anomalous bands** (width or level outliers: ruler gap, seal-adjacent bands) are flagged, shown, and excluded by default; per-band toggle.
4. **Edge margin** (px, default ~15 % of band height) shrinks every band to its core.
5. **Columns**: x range (default: area selection), column width (px or um) or count, gap between columns (default 0).
6. **Output** (option to decide): per (stripe, column) a sample rectangle linked to the gap cores directly above and below in the same column
   (one if the other is excluded); one reference rectangle per (gap, column), shared by its two neighbours. Grouped by column (`group_id`).

## Decisions (maintainer, 2026-12-18)

- Q1: one sample ROI per (stripe, column): a 2D array.
- Q2: column width and gap between columns are user-set array parameters.
- Q3: horizontal and vertical stripes.
- Q4: skip the stripes next to the seal (first / last dark band) for now.
- Reference ROIs: several options; now "both neighbours": the bright gap above and below, one reference ROI per (gap, column) shared by the
  two neighbouring sample ROIs; each sample ROI links two reference ROIs.
- Shared reference ROIs were checked first: **already built and efficient**. A reference ROI is scanned once as its own region
  (`lspri-scan.md`); the pairing (`analysis/reference_pairing.py` `pair_scan`) pools a sample's linked reference ROIs by pixel from stored
  mean / SD / count, no image read, no rescan on link changes. Nothing to build there.
- Storage: a `RoiArrayGroup` with an empty `spec` (as Find* arrays are stored) -> no session format change.

## Open questions for the maintainer (answered above, kept for the record)

- Q1 one ROI per (stripe, column) [~15 x N samples + ~16 x N references; gives stripe-to-stripe spread as an error bar] vs one ROI per column
  (all stripes as one `MaskShape`; N samples, best SNR, simpler table) vs both. The app rule "average fitted per-ROI values; never average raw
  spectra and fit once" favours per-(stripe, column) ROIs with a per-column average of the fitted values.
- Q2 default column width, and whether columns should be in um (pixel size: the ruler could calibrate it).
- Q3 vertical stripes too (rotate the logic) or horizontal only.
- Q4 exclude the top/bottom stripe next to the seal by default?
- Check: does the ROI table / scan stay responsive with ~800 ROIs (15 x 26 columns of 50 px, plus references)?

## Built (2026-12-18; tested offscreen and on the real frame, not yet seen by eye)

Changes to the proposal, agreed the same day: one stripe is enough (a refusal only when no stripe is found); the rectangle height is an option
(Measured band, default, or Fixed with a sample and a reference height).

| Piece | File |
|---|---|
| Detection (pure numpy) | `roi/stripe_finder.py` (`find_stripes`, `StripeSettings`, `StripeResult`) |
| Result -> ROIs, links, recipe (pure) | `roi/stripe_plan.py` (`plan_stripes`) |
| Command (one undo step) | `RoiToolbox.place_stripe_array` (shares `_commit_array_plan` with Array and Find*) |
| Threads (load the image; find on each settings change, newest wins) | `roi/stripe_find_task.py` (`threading.Thread`, task id `roi_stripe_find`) |
| Pop-out | `panels/image/stripe_panel.py` (widgets), `stripe_find.py` (controller, preview, Apply), `stripe_icon.py` |
| Wiring | `ribbon_build.py`, `roi_tab.add_array(..., stripes)`, `ImagePanel.roi_tool_tasks()` (replaced the one-tool `array_find_task` accessor: the app shell joins every ROI-tool task to the task indicator in a loop, so a new tool adds no `ImagePanel` method) |
| Saved settings | `storage/ui_state_keys.STRIPE_KEYS` (`stripes/...`) |
| Tests | `tests/unit/test_lspri_stripe_finder.py`, `tests/integration/test_lspri_stripe_find.py`, helper `tests/_stripe_synth.py` |

Rules worth knowing:

- Rectangles cover **whole pixels**: centres on whole or half pixels, integer sizes (a rectangle edge never lies on a pixel centre).
- Each **column finds its own band edges** (median profile of the column, its own threshold); an edge it cannot find keeps the global one and is
  counted in the pop-out's message. On the real frame (WL650 frame 0, 20 px columns) 57 of ~4,000 edges fell back: 25 are the ruler gap's own edges
  (its ticks), 10 the skipped edge stripes'.
- **Level tolerance default 0.15** (not 0.30): with 0.30 the ruler gap (30 % of the contrast below the other gaps) was taken as a reference. Usable
  gaps vary ~3 %, stripes ~8 % on the real frame.
- Numbering: the samples first (rows or columns from a corner, on the image), then the reference ROIs in the same order.
- Real frame, defaults (20 px columns): 13 stripes x 65 columns = 845 sample + 845 reference ROIs, found in ~0.2 s.

Open: never seen by eye; the ROI table / Scan with ~1,700 ROIs not measured; a ROI on a scratch is not dropped by the tool (delete it, undoable).

## Stripes touching the region's edge (2026-12-19, maintainer report)

A stripe that touches the edge of the searched region (the image border, or the area selection) was always **cut**: left out, because its other edge is
not seen. With *Skip edge stripes* on, the clean stripe beside it then counted as the first usable one and was skipped too, so two stripes were lost per
side. New option **Use bands cut by the edge** (`StripeSettings.use_cut_bands`, default off, saved as `stripes/use_cut_bands`):

- A cut band is used from its **visible part** when that is at least `cut_min_share` (default 50 %, Advanced "Cut band ≥") of the typical height of its kind and
  not more than `height_tolerance` above it (a 50 px dark band at the border is a seal, not a stripe: stays cut). Its level must pass the same `level_tolerance`.
- The side the region cuts needs **no edge margin** and holds no rows past the region; the other side keeps the margin. Fixed height is clipped to the region.
- Works for gaps too (a reference gap at the border). The result says how many bands are used cut (`StripeResult.cut_stripe_count`, a warning line).
- *Skip edge stripes* is unchanged: it skips the outermost **used** stripe, so with cut bands on, the cut stripe is the first and the clean one beside it is kept.
  (Making a cut band count as "the edge stripe" by itself would have kept the stripe beside a seal, which the 2026-12-18 decision Q4 wants skipped.)
- Period comes from the complete stripes only (a cut stripe has no centre).

Not built, asked: a stripe **count** control (Auto / N) that widens the search toward the user's geometry.

## Align columns and Within-radius links (2026-12-22)

Maintainer asked for the ROIs of one stripe to line up, and for more reference ROIs per sample "by some radius". Decisions (2026-12-22):

- **Align columns** (checkbox, off by default): every rectangle of one band gets the band's **common span**, from the latest start to the earliest end
  over all columns (`stripe_finder.find_stripes`, `spans`). No rectangle reaches past an edge in any column; on a tilted sample they get lower by the
  tilt, and a warning gives the largest edge shift. Measured height: a band with no row left after the margins is refused (`_check_aligned`), not
  quietly placed on the global edges. Fixed height: same height, centred on the common span. Per stripe, not one height for every stripe (Fixed does that).
- **Reference ROIs > Within radius**: each sample rectangle is linked to every usable gap rectangle whose centre is within `link_radius_px` (centre to
  centre), in any column; `link_max` > 0 keeps the nearest that many (ties: lower gap, then lower column). Gaps no sample reaches are not made (`SPARE`).
  Several references are pooled by pixel, as before (`analysis/reference_pairing.py`); nothing changed in the scan.
- `StripeResult.links` is now per sample rectangle: `links[stripe][column]` = `(gap, column)` cells (it was per stripe, same column implied).
- Asked for later, not built: a general command that attaches the nearest reference ROIs to **any** selected sample ROI (not only Stripes).
