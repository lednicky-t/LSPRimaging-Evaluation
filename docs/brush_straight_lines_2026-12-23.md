# Selection brush: Straight lines (2026-12-23)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Maintainer request: the pencil (Draw, the selection brush) should draw straight lines too, "something similar like in Inkscape", picked in the
pencil's menu.

## Decisions (maintainer, 2026-12-23)

1. A kind in the brush's pop-up, like the other tools: **Freehand / Straight lines** icon buttons (the wand's method row pattern); the wheel over
   the brush button switches it too; the button's icon shows the kind (`pencil` / hand-drawn `pencil-straight-line`). Remembered (`selection/brush_kind`).
2. A line finishes on **double-click or Enter**.
3. **Ctrl** puts the next segment on a direction in **15-degree** steps (Inkscape), relative to the last corner; the pointer is projected onto that ray.
4. **No closed shapes**: clicking back on the start does not fill anything (a polygon lasso would be a separate tool).

## How it works

- Click = start, each click = a corner, the rubber band (the brush-width outline) follows the pointer; Backspace takes the last corner back (with
  only the start left the line is dropped); Esc drops the line, the next Esc leaves the tool. A drag places one segment (press = start when there is
  no line, release = the corner), so a mouse that moves during a click never pans instead.
- The corners are one polyline painted by the unchanged `stroke_region` (same pixels a freehand stroke along those points gives): **no new image maths,
  no stored number changes, no format change**. One undo step, named "Brush line" / "Brush line erase" / "Brush line intersect".
- How the line combines is fixed by the first click (mode picker, or Shift / Alt then); later keys are ignored. Ctrl is free for the snap because Shift
  / Alt already mean Add / Subtract.
- Picking another tool or kind, leaving the tool, or losing the image drops an unfinished line.
- Enter was Crop's own binding (`tools.crop_apply`) in the same key scope: it became one shared binding `tools.finish` (Crop applies, Draw finishes
  the line), not two clashing rows. Backspace: `tools.brush_line_back`.

## Where

`image_tools/brush_stroke.py` (`BrushKind`, `snap_to_angle`), `panels/image/brush_line.py` (`BrushLine`, no Qt), `panels/image/area_selection_tool.py`
(preview + commit), `panels/image/interaction.py` (`_click_brush_line`, `_drag_brush_line`, `_brush_line_key`), `panels/image/brush_settings.py`
(the kind row), `panels/image/selection_toolbar.py` (icon, tip, wheel), `shortcuts.py`. Tests: `tests/unit/test_lspri_brush_line.py`,
`tests/integration/test_lspri_selection_modify_brush.py` (straight-lines section).
