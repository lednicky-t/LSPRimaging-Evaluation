# Group colouring, stripe grouping, labels and background exclusion around long ROIs (2026-12-18)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Reported by the maintainer after using the Stripes tool: "Group by columns" put **two** stripe columns in each group
(40 groups instead of 80), and group colours **ran out after 20** groups.

## 1. Rows / columns of long rectangles

**Cause.** `roi/ordering.grid_lines` grouped ROIs whose x (columns) or y (rows) lay within one band of a line's mean:
0.75 x the median `nominal_diameter`. For a rectangle that is the **diagonal**, so for a tall, narrow stripe
rectangle the band was about its height, far wider than the column pitch.

**Fix.** Each ROI brings its own band, `grid_bands_px` = 0.75 x its width *across the line*
(`domain/roi_shapes.axis_extent`: x-extent for columns, y-extent for rows, a turned rectangle's bounding-box side, a
circle's diameter). A ROI joins a line if its distance to the line's mean is at most the mean of its band and the
line's mean band. This matters with horizontal stripes: thin reference ROIs in the gaps lie between thick sample
rows, and one shared band let them join the neighbouring stripe. Circles: same result as before (width = diameter).
Used by Group by rows / columns (`panels/image/group_actions.py`) and Reorder (`panels/image/array_reorder.py`).
Tests: `tests/unit/test_lspri_roi_order_by_grid.py` (`StripeRectangleLinesTests`).

## 2. Colours past 20 groups

**Cause.** `palette.next_group_color` cycled by `len(used) % 20`, but `used` counted *distinct* colours, which stays
at 20: every group past the twentieth got the first colour (blue).

**Fix.** Past the hand-picked 20 colours, `next_distinct_color` picks the candidate (36 hues x 5 lightness /
saturation levels, toned down from neon) farthest in CIE Lab from every colour in use. `palette_colors(base, n)`
does the same for a whole palette: no repeats for 200 groups or more with the default palette; past every
candidate it starts over instead of stopping.

## 3. "Color groups…" window

A group header's right-click menu in the ROI / Groups table (offered when there are two or more groups), next to
"Set color…".

```text
Screen purpose: colour many groups at once, from a palette or along a gradient.
Main user actions: choose the groups, the way, its options; Apply (try, stays open), OK, Cancel.
Layout (one form, top to bottom):
- Apply to: Selected groups (N) [when 2+ are selected] / All groups (M)
- Colouring: Palette (every group its own colour) | Gradient (a colour scheme across the groups)
- Palette: Default (20) / Okabe–Ito / Tol bright / Paired light-dark (20)     [palette only]
- Scheme: Turbo / Rainbow / Viridis / Plasma / Magma / Inferno / Cividis (colour bars)  [gradient only]
- Direction: Left → right / Top → bottom / Table order, [ ] Reverse
- Spacing: Even steps / By distance on the image   [gradient only; off for table order]
- Range: 0 % to 100 % of the scheme                [gradient only]
- Repeats: 1..10 passes through the scheme         [gradient only]
- ROIs in a group: Shades of the group colour / The group colour itself
  (switching the mode picks shades for palette, the group colour for gradient; can be changed)
- Preview: a strip of the groups' colours in the order they are handed out
- Bottom: OK, Apply, Cancel
Important states: options remembered between sessions (UI state `roi_table/group_coloring`).
Validation rules: none needed: every combination is valid; Start > End runs the scheme backwards.
Error messages: a refused command (a group deleted meanwhile) shows in the table's notice line, as Set color does.
```

- Positions for the image orders are the mean stored centres of each group's ROIs on the cube shown; a group with
  none there goes last.
- One Apply / OK = one undo step (`RoiToolbox.recolor_groups`). Like recolouring one group, it **replaces colours
  set on single ROIs by hand**. "Set color…" on several groups is now one undo step too (it was one per group).
- Only display colours change; they are stored per group / ROI as before: no session format change.
- Code: pure colours `roi/group_coloring.py`; palettes and member shades `roi/palette.py`; scheme stops
  `colour_schemes.py` (a new leaf module, moved out of `analysis/signal_map.py`, which shows the same six as before;
  `roi` may not import `analysis`); colour-bar icon `panels/gradient_swatch.py` (shared with the Signal map);
  window `panels/roi_table/group_color_dialog.py`.
- Tests: `tests/unit/test_lspri_group_coloring.py`, `tests/integration/test_lspri_group_color_dialog.py`, palette and
  `recolor_groups` in `tests/unit/test_lspri_rewrite_roi_commands.py`, the menu entry in
  `tests/integration/test_lspri_rewrite_roi_table_panel.py`.

Not done: no live preview on the image itself (the strip only; Apply shows it on the image and undo takes it back);
"Color groups…" is not in the ROI rows' menu, only in the group headers' one.

## 4. Labels beside rectangles (ROI numbers, group labels, Reorder preview)

**Cause.** Every label was placed just outside the circle of the ROI's reach (half diagonal): beside a 24 x 300 px
stripe a "right" label sat ~150 px to the right, several columns over.

**Fix.** `roi_shapes.label_outline` gives `(half_width, half_height, is_box)`; `label_placement.placement_origin`
places around that: a circle exactly as before, a box beside its own sides and off its own corners. Used by
`RoiLabelItem` (entries are now `RoiLabel` named tuples), `GroupLabelItem` / `label_rect` and the Reorder preview.

## 5. Group label length ("Box %")

**Cause.** The box was a percent of the distance between neighbouring ROIs of the label's *own* group. For a column
of stripes that is the pitch down the column (hundreds of px) while the next column's label is ~15-40 px to the side.

**Fix.** The box is a percent of the distance, **along the direction the text runs**, to the nearest other group's
label (anchors within 45 degrees of that direction: `group_label_overlay.along_text_spacings`, cached per zoom and
angle). Where there is none (row labels written along their rows, labels turned 90 degrees along columns) the old
in-group rule applies. A square array gives the same box as before.

## 6. Background estimate: exclusion around rectangle and mask sample ROIs

**Cause.** With background removal on, each sample ROI hid a circle of `max(1.35 r, r + 2)` from the estimate, `r`
its reach (half diagonal). Around a long rectangle that hides the substrate on both sides, reference ROIs included.

**Fix.** Each sample ROI's own shape is hidden, grown by `exclusion_margin_px` = 35 % of its half-thickness, at least
2 px (circle: radius, as before and bit-identical; rectangle: half its shorter side, outer corners rounded via the
shared `roi_shapes.rectangle_signed_distance`, moved from `roi/rasterize.py`; mask: its deepest pixel, grown by an
exact distance transform). **`BACKGROUND_METHOD_VERSION` 2 -> 3**: every cell computed with removal on reads as out
of date once (circle-only sessions hold the same numbers; a Fast scan refreshes them). The provenance snapshot's
`background_exclusion` also records a rectangle's / mask's shape (a circle's entry unchanged).

**Before / after on the real stripe dataset** (bulk run, 1300 x 900, frame 0 of 500-700 nm, Stripes tool defaults,
app background defaults sigma 48 / binning 8 / divide; T = sample / pooled references, both flattened; script kept
out of the repo):

| | 15 px columns (1118 samples) | 40 px columns (416 samples) |
|---|---|---|
| image hidden from the estimate | 45.1 % -> 35.4 % | 74.5 % -> 35.5 % |
| reference pixels the estimate may read | 100 % -> 100 % | **13.3 % -> 100 %** |
| T change, median | +81 .. +374 ppm (by wavelength) | -233 .. +1024 ppm |
| T change, mean abs / max abs | 1,354 / 16,160 ppm | 7,291 / 120,757 ppm |

The largest changes are at x ~ 1200, y ~ 128 (thin film with scratches, second stripe from the top), where "after"
moves T towards the value without background removal (e.g. 0.7920 -> 0.7792, no removal 0.7532). Background removal
itself shifts T by about -1,500 .. -2,600 ppm (median) on this sample, either way.

**Caveat for striped samples.** The new exclusion hides only the ROI and its margin: the strip of dark film between a
sample rectangle's edge and the film's edge (the Stripes tool's edge margin, blurred film) is now read by the estimate,
which the old circle happened to hide. With local references in the neighbouring gaps, background removal may not be
needed on such a sample at all; otherwise "Exclude mask" with a mask over the film keeps it out.

## Label box: sideways clearance instead of the 45-degree cone (2026-12-18, later)

Seen by the maintainer: at 45-degree text, the stripe column labels came out a random mix of tiny wrapped labels and long ones, in a wave. Cause: `along_text_spacings` counted a neighbour when it lay "within 45 degrees of the text direction". A row of labels is exactly 45 degrees away from 45-degree text, so sub-pixel wobble in the anchors decided label by label (measured: boxes 8.5 .. 110 px for one row).

Now (`group_label_overlay.along_text_spacings(..., clearance_px)`): labels at one angle are parallel strips, so a neighbour limits the length only if it is closer sideways than `label_clearance_px()` (one line at the normal 9 pt bold, plus the 2 px halo); the box is still the distance along the text. Every label of a row gets the same box at any angle. Limit: a label wrapped onto several lines is taller than that clearance and can still touch a close neighbour sideways (kept fixed so the box does not depend on its own fit). Pinned by `test_a_row_with_sub_pixel_wobble_gives_every_label_the_same_box_at_any_angle`.

## Reference ROIs in groups: a display switch (2026-12-18, later)

Maintainer: colouring groups should be able to leave reference ROIs in the reference colour, as an option. Built as a **display rule**, not a change to stored colours: `roi/color_rule.py` `RoiColorRule.shown(own, reference=, grouped=)` is the one rule the Image panel overlay (`roi_overlay.draw`) and the ROI table's dots (`rows.build_roi_rows`) both use. A reference ROI in a group shows the Reference colour unless `RoiDisplayStyle.references_take_group_color` is on; a reference with no colour of its own always shows the Reference colour; anything else shows its own colour or the Sample colour.

The switch is "Reference ROIs too" in the Color groups… window (off by default), kept in that window's remembered options (`GroupColoring.include_references`) and put back at start by the ROI table panel (`restore_reference_coloring`). Being display-only it holds for every way a group gets coloured (Set color…, a new group, Add to group, this window), follows a later role change, and needs no undo step; the member shades stay stored, so switching it on shows them again. The Image panel now redraws on `RoiDisplayStyle.changed` (was: only after its own ribbon controls), so a change from either panel reaches both.

Tried first and dropped the same day: clearing the references' stored colour inside `recolor_groups`. It covered only that one command, would have needed the same in group creation, Add to group, Set color… and role changes, and the toolbox is 23 lines under its size budget.

Fixed with it (was there before): the ROI table's dot of a reference ROI with no colour of its own showed the Sample colour while the image showed the Reference colour.

Limits: a colour set by hand on a reference ROI **inside a group** is not shown while the switch is off. The Groups table's header colour and the group label keep the group / middle member colour.
