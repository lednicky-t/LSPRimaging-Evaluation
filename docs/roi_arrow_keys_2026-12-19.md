# Arrow keys on the ROIs tab (2026-12-19, maintainer request)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

On the Image view, ROIs tab open, **no tool armed** (the same condition as the ROI gestures, `CanvasInteraction._roi_gestures_enabled`):

- **Arrow**: select the ROI nearest to the selection in that direction. **Ctrl + arrow**: move the selection by one image pixel.
- Before this, bare arrows did something only with the Rotate tool on (turn the image), and Ctrl + arrow nothing; the tools' own arrows are untouched
  (they are asked first, and only while their tool is on).

## Selection step (`roi/neighbour.py`, pure)

From the middle of the selected ROIs' centres, take the ROI in a 45-degree cone around the arrow's direction with the smallest `along + 2 * sideways`;
if the cone is empty, any ROI in front by the same score; ties go to the lower id. It replaces the selection, through `SelectionModule.set_roi_selection`
(so a locked selection refuses, and says so as it always does). Candidates: not the selected ROIs, **not reference ROIs**, **not ROIs the Show filter
hides**; ignored ROIs count (they are still on the image). Nothing that way: status bar "No ROI further that way.", selection unchanged. With nothing
selected the key is not used. Directions are on screen (row 0 is the top: Up = smaller y); centres are the view centres of the shown frame.

## Move (`panels/image/roi_keys.py`)

The whole selection, in the ROIs tab's **Scope** (`RoiEditTarget`: Persistent from this cube on, or Individual; an Individual edit on a cube that starts a
persistent layout is refused with the same sentence as a drag). It is `RoiToolbox.translate_rois`, so it holds for every wavelength of the cube, exactly
like dragging. One pixel of the image on screen is pulled back through the frame's chromatic affine (the inverse of its linear part), as a drag is, so a
ROI moves one screen pixel even where the correction scales or rotates. A pixel map moves by whole pixels (`whole_pixels`); a step that rounds to nothing
for every map is reported, not silent. **A run of nudges is one undo step** (same ROIs, scope and cube, within 1.5 s: the Rotate tool's arrow nudges'
way, `undo_manager.begin_batch(merge_key=)`); another selection, scope or cube starts a new step.

## Shortcut table

`roi.step_selection` (arrows) and `roi.nudge` (Ctrl + arrows), scope "Image view, ROIs tab, no tool on", section ROIs. They cannot clash with the Rotate
tool's rows (another scope; the tool is asked first and uses the key only while it is on).

## Not built / ideas

Shift + arrow to *add* the nearest ROI to the selection; a larger step (Ctrl + Shift + arrow = 10 px); the same keys in the ROI table's own scope.

Tests: `tests/unit/test_lspri_roi_neighbour.py`, `tests/integration/test_lspri_roi_arrow_keys.py`. Not seen by eye; arrows need the image view to have the
keyboard focus (click the image first).
