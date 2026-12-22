# ROI table "Show" filter (2026-12-19)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Maintainer request: reference ROIs are not important for tracking, colour changes or a tidy view, so the ROI table gets a button (next to the selection lock) that hides ROI types.
Hidden ROIs leave the table and **every selection** (Ctrl+A, select-all in the table, rubber band, a click on the image, "Select whole group").

## What it is

A **view filter**, not a calculation setting. A hidden ROI stays in the scan, the plots, the exports and the image; it is just not listed and cannot be selected. Contrast
**Ignore ROI** (`roi_ignore_design_2026-12-19.md`), which takes a ROI out of the numbers.

Types (`roi/view_filter.py`; switch one off and every ROI that has it is hidden):

| Group | Types |
|-------|-------|
| Role | Samples, References |
| Shape | Circles, Rectangles, Pixel maps (any role) |
| Rim (samples only) | with own rim, without own rim |
| State | Ignored ROIs |

"With own rim" is the ring round the Type column's pictogram: the sample's rim is on **and** it is not linked to a reference ROI. A linked sample counts as "without own rim"
(its rim is dormant). A reference has no rim type, so the rim entries never hide one. A test pins this against `rows.icon_of`.

## Where things are

* Rule (pure): `roi/view_filter.py` (`types_of`, `hidden_roi_ids`, `type_counts`, `clean_types`).
* State + signals: `selection/module.py` (`set_hidden_roi_types`, `restore_hidden_roi_types`, `hidden_roi_ids`, `trim_hidden_from_selection`; signals `roi_view_filter_changed`,
  `roi_selection_trimmed`). `set_roi_selection` drops hidden ROIs, so one place covers every gesture. The module has no ROI knowledge: `app_wiring/hidden_rois.py` gives it a
  resolver (types -> ids, on the cube on screen).
* Table: `panels/roi_table/model.py` (`set_content(..., hidden_ids)`, `_shown_sections`): hidden rows are not listed under their header; a header whose members are all hidden is
  left out; an originally empty group stays. **`rows()` and a section's members keep every ROI** so the reorder / drop / empty-group commands and a group's numbers, count and plots
  are not changed by a view setting; the header tooltip says how many members are hidden.
* Button + menu: `panels/roi_table/view_filter_menu.py` (`RoiViewFilterControl`; the menu stays open while ticking). Eye icon, crossed eye in the accent colour while something is
  hidden; tool tip counts the hidden ROIs.
* Session: schema **1.25**, `selection.hidden_types` (sorted list, written only when non-empty; an unknown type is dropped on load; a blank session shows everything).

## Decisions

1. Saved with the session (like the lock), not a remembered UI setting.
2. **While the ROI selection is locked the button is greyed** (tool tip says why) and `set_hidden_roi_types` refuses: the lock promises the selection stays as it is.
3. Switching a type off drops the hidden ROIs from the selection; so does a table rebuild (an edit can give a selected ROI a hidden type, e.g. adding a rim while "without rim" is
   off), so a hidden ROI is never selected unseen (Delete / colour would act on it).
4. A selection gesture that hit hidden ROIs says how many were left out (table title bar / status bar).

## Known limits

* Move up / down counts a hidden ROI as a place (the reorder works on the full list), so one step can look like nothing happened next to a hidden row.
* A new ROI of a hidden type is added but not selected (it is hidden).
* Unseen by eye; per-cube geometry (a ROI whose shape differs along the cube timeline) is judged on the cube on screen.
