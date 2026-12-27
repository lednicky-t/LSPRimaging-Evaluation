"""Every keyboard shortcut and mouse gesture of the app, in one table.

Design record: ``docs/keyboard_shortcut_registry_design_2026-10-30.md``. The old app kept a hand-typed list of key texts for its F1
dialog and bound the keys somewhere else, so the two could drift apart. Here the table **is** the binding:

- a menu action gets its keys with :func:`bind_action` (it never carries a key string of its own);
- a key handler asks :func:`key_matches` / :func:`matches` instead of comparing ``event.key()`` with a literal;
- tooltips and the Help -> Keyboard shortcuts dialog read :func:`display` / :func:`all_bindings`.

So a key that works is a key that is listed, and the other way round. ``tests/unit/test_lspri_shortcuts.py`` checks that no two
bindings of one scope share a key and that every id used in the source exists in the table (and every table id is used).

**Matching is exact**: ``Ctrl+Delete`` is not ``Delete``. Only the keypad and group-switch modifier flags are ignored. A handler
that never looked at the modifiers (Esc cancels a tool whatever is held) passes ``NoModifier`` explicitly.

**Mouse gestures cannot be bound here** (the widgets own their mouse events), so they are text entries (``keys=()`` and a
``gesture``). They are the one part nothing can check: a new gesture adds its line to this table (``CLAUDE.md``).

Only ``QKeySequence`` and ``Qt`` are used (no ``StandardKey`` lookup, which needs a running application), so this imports and
works without a window.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QKeySequence

EVERYWHERE = "Everywhere"
"""Scope of a binding that works anywhere in the main window (a menu action). Such a key may not be used by any other binding."""


@dataclass(frozen=True)
class Binding:
    id: str
    section: str  # the group in the dialog
    label: str  # what it does, in the user's words
    keys: tuple[str, ...] = ()  # portable key text ("Ctrl+Shift+L"), one entry per alternative
    gesture: str = ""  # mouse text, for an entry with no keys ("Middle-drag")
    scope: str = EVERYWHERE  # where it works; shown as "Where" in the dialog


# Panels, in the order of the View menu (the dock titles are the keys: ``app_wiring/dock_layout.build_dock_layout``).
PANEL_TOGGLE_IDS: dict[str, str] = {
    "Image": "panels.image",
    "Histogram": "panels.histogram",
    "ROI / Groups": "panels.roi_groups",
    "Spectra": "panels.spectra",
    "Sensorgram": "panels.sensorgram",
}
# Layout presets (``panels/layout_presets.py`` ``PRESET_NAMES``).
PRESET_IDS: dict[str, str] = {
    "Image Tools": "presets.image_tools",
    "ROI": "presets.roi",
    "Analysis": "presets.analysis",
    "Visualization": "presets.visualization",
}

_ROI_TABLE = "ROI table"
_TOOLS = "Image panel, with a tool on"
_VIEW = "Image view"
_SLIDERS = "Wavelength and cube sliders"
_PLAN_EDITOR = "Sensorgram step text editor"
_RANGE_PANEL = "Range panel"
_ROI_KEYS = "Image view, ROIs tab, no tool on"

_ARROWS = ("Left", "Right", "Up", "Down")

BINDINGS: tuple[Binding, ...] = (
    # -- menu actions ----------------------------------------------------------------------------
    Binding("file.open_dataset", "File", "Open a dataset folder", keys=("Ctrl+O",)),
    Binding("file.dataset_manager", "File", "Open the Dataset Manager (overview, experiment plan, sessions)", keys=("Ctrl+I",)),
    # Undo / Redo / Copy / Paste: the keys Qt's ``StandardKey`` gives on Windows, written out (a ``StandardKey`` lookup needs a running
    # application, and this table must import without one). Not carried over: the dedicated Undo / Redo / Copy / Paste hardware keys.
    Binding("edit.undo", "Edit", "Undo the last edit", keys=("Ctrl+Z", "Alt+Backspace")),
    Binding("edit.redo", "Edit", "Redo the last undone edit", keys=("Ctrl+Y", "Alt+Shift+Backspace", "Ctrl+Shift+Z")),
    Binding("edit.preferences", "Edit", "Open Preferences", keys=("Ctrl+,",)),
    Binding("links.link", "ROIs", "Link the selected sample ROIs to the selected reference ROIs", keys=("Ctrl+L",)),
    Binding("links.unlink", "ROIs", "Take apart the links of the selected ROIs (samples and references)", keys=("Ctrl+K",)),
    Binding(
        "groups.group", "ROIs", "Group the selected ROIs under a name (an empty group when none is selected); works from the Image panel and the ROI table",
        keys=("Ctrl+G",),
    ),
    Binding(
        "groups.ungroup", "ROIs", "Take the selected ROIs out of their groups (the ROIs stay; a group left empty goes away)", keys=("Ctrl+Shift+G",),
    ),
    Binding(
        "roi.copy", "ROIs", "Copy the selected ROIs (their shapes, rims and roles; links between the copied ones); works on the Image panel, not in the ROI table",
        keys=("Ctrl+C", "Ctrl+Ins"), scope=_VIEW,
    ),
    Binding(
        "roi.paste", "ROIs", "Paste the copied ROIs with the middle of their box on the pointer; the copies become the selection",
        keys=("Ctrl+V", "Shift+Ins"), scope=_VIEW,
    ),
    Binding(
        "roi.step_selection", "ROIs", "Select the ROI nearest to the selection in the arrow's direction (references and ROIs the Show filter hides are skipped)",
        keys=_ARROWS, scope=_ROI_KEYS,
    ),
    Binding(
        "roi.nudge", "ROIs", "Move the selected ROIs by one image pixel in the arrow's direction, on every wavelength, in the Scope of the ROIs tab (a held key is one undo step)",
        keys=tuple(f"Ctrl+{arrow}" for arrow in _ARROWS), scope=_ROI_KEYS,
    ),
    Binding("roi.delete", "ROIs", "Delete the selected ROIs; works on the Image panel (the ROI table has its own Delete)", keys=("Delete",), scope=_VIEW),
    Binding(
        "selection.deselect", "ROIs", "Deselect: drop the ROI selection (unless it is locked) and the area selection (rectangle, lasso, wand, brush)",
        keys=("Ctrl+D",), scope=_VIEW,
    ),
    Binding("roi.select_all", "ROIs", "Select all ROIs (while the ROIs tab of the Image panel is open)", keys=("Ctrl+A",), scope=_VIEW),
    # Keys of the Image panel's right-click menu entries (every menu command has a key, shown beside it in the menu).
    Binding("selection.deselect_area", "Selection", "Deselect the area selection only (rectangle, lasso, wand, brush); the ROIs stay selected", keys=("D",), scope=_VIEW),
    Binding("selection.deselect_rois", "ROIs", "Deselect the ROIs only (unless the ROI selection is locked); the area selection stays", keys=("Ctrl+Shift+D",), scope=_VIEW),
    Binding("selection.invert", "Selection", "Invert the area selection", keys=("Ctrl+Shift+I",), scope=_VIEW),
    Binding(
        "selection.lock_toggle", "Selection", "Lock: the area selection becomes the fence the editing tools stay inside; again (while locked): Unlock",
        keys=("Ctrl+Alt+L",), scope=_VIEW,
    ),
    Binding(
        "selection.select_rois_inside", "Selection", "Select the ROIs inside or partly inside the area selection (replaces the ROI selection)",
        keys=("Ctrl+Shift+A",), scope=_VIEW,
    ),
    Binding(
        "roi.add_from_selection", "ROIs", "Add ROI > Current selection > All together: one pixel-map reference ROI from the whole area selection",
        keys=("Ctrl+R",), scope=_VIEW,
    ),
    Binding(
        "roi.add_from_selection_blobs", "ROIs", "Add ROI > Current selection > Separate blobs: one pixel-map reference ROI per blob of the area selection",
        keys=("Ctrl+Shift+R",), scope=_VIEW,
    ),
    Binding("roi.lock_selection", "ROIs", "Lock or unlock the ROI selection (while locked, clicks and keys do not change which ROIs are selected)", keys=("Ctrl+Shift+K",), scope=_VIEW),
    Binding("roi.ignore", "ROIs", "Ignore the selected sample ROIs (they stay drawn, grey, but feed no calculation)", keys=("Ctrl+Alt+I",), scope=_VIEW),
    Binding("roi.unignore", "ROIs", "Stop ignoring the selected ROIs", keys=("Ctrl+Alt+Shift+I",), scope=_VIEW),
    Binding("roi.select_group", "ROIs", "Select the whole group of the ROI under the pointer", keys=("Ctrl+Alt+G",), scope=_VIEW),
    Binding("roi.select_array", "ROIs", "Select the whole array of the ROI under the pointer", keys=("Ctrl+Alt+A",), scope=_VIEW),
    Binding("mask_edit.remove_blob", "Mask", "Remove the mask blob under the pointer (one undo step)", keys=("Ctrl+Delete",), scope=_VIEW),
    Binding("image.export", "Image", "Export the image with its overlays (PNG or SVG)", keys=("Ctrl+E",), scope=_VIEW),
    # Mask keys ("M" for mask, Shift = the opposite, as Ctrl+G / Ctrl+Shift+G); on any ribbon tab, as the right-click Mask menu.
    Binding("mask_edit.add_selection", "Mask", "Add the area selection to the mask (one undo step; the selection stays)", keys=("Ctrl+M",), scope=_VIEW),
    Binding(
        "mask_edit.subtract_selection", "Mask", "Subtract the area selection from the mask (one undo step; the selection stays)", keys=("Ctrl+Shift+M",),
        scope=_VIEW,
    ),
    Binding(
        "mask_edit.to_selection", "Mask", "Convert the mask at this frame to a selection (combined as the selection's mode button says)", keys=("Ctrl+Alt+M",),
        scope=_VIEW,
    ),
    Binding("help.log_console", "Help", "Show or hide the Log Console", keys=("Ctrl+Shift+L",)),
    Binding("help.shortcuts", "Help", "Show the keyboard shortcuts", keys=("F1",)),
    *(
        Binding(binding_id, "Panels", f"Show or hide the {title} panel", keys=(f"Ctrl+{number}",))
        for number, (title, binding_id) in enumerate(PANEL_TOGGLE_IDS.items(), start=1)
    ),
    *(
        Binding(binding_id, "Panel layouts", f"Apply the {name} layout", keys=(f"Ctrl+Shift+{number}",))
        for number, (name, binding_id) in enumerate(PRESET_IDS.items(), start=1)
    ),
    # -- ROI table -------------------------------------------------------------------------------
    Binding(
        "roi_table.copy", "ROI table", "Copy the picked cells (or the current cell); the copied cells get a moving dashed border", keys=("Ctrl+C", "Ctrl+Ins"),
        scope=_ROI_TABLE,
    ),
    Binding(
        "roi_table.paste", "ROI table",
        "Paste the copied cells into the matching columns of the selected ROIs: one row fills them all, several rows repeat down the selection (one selected row: the block runs on down)",
        keys=("Ctrl+V", "Shift+Ins"), scope=_ROI_TABLE,
    ),
    Binding(
        "roi_table.cancel_selection", "ROI table", "Let go of the picked cells and the dashed border of the copied ones", keys=("Esc",), scope=_ROI_TABLE,
    ),
    Binding(
        "roi_table.fill_down", "ROI table", "Fill the top selected row's value down the other selected rows (x, y, sizes, angle)",
        keys=("Ctrl+D",), scope=_ROI_TABLE,
    ),
    Binding("roi_table.delete", "ROI table", "Delete the selected ROIs", keys=("Delete", "Backspace"), scope=_ROI_TABLE),
    Binding(
        "roi_table.move", "ROI table", "Move the selected ROIs (or groups) up / down; they are renumbered",
        keys=("Alt+Up", "Alt+Down"), scope=_ROI_TABLE,
    ),
    Binding("roi_table.select_all", "ROI table", "Select every ROI the table lists (not the types the Show filter hides)", keys=("Ctrl+A",), scope=_ROI_TABLE),
    Binding("roi_table.toggle_row", "ROI table", "Add the current row to the selection, or take it out", keys=("Ctrl+Space",), scope=_ROI_TABLE),
    Binding("roi_table.add_row", "ROI table", "Add the current row to the selection", keys=("Space",), scope=_ROI_TABLE),
    Binding(
        "roi_table.select_by_keys", "ROI table",
        "Arrow keys, Page Up / Down, Home, End: the current row moves and is the only one selected. With Shift: the rows from the anchor are selected. With Ctrl: only the "
        "current row moves. Typing a label's first letters moves the current row only",
        gesture="Arrow keys", scope=_ROI_TABLE,
    ),
    Binding(
        "roi_table.cell_step", "ROI table", "While editing a number: step it up / down", keys=("Up", "Down"), scope=_ROI_TABLE,
    ),
    Binding(
        "roi_table.cell_step_large", "ROI table", "While editing a number: step it up / down in large steps",
        keys=("Shift+Up", "Shift+Down"), scope=_ROI_TABLE,
    ),
    Binding(
        "mouse.roi_table.step", "Mouse: ROI table",
        "Over a number of a selected ROI: step the value (Shift: large steps). A position moves the selected ROIs together; a size or angle is set on all of them",
        gesture="Wheel", scope=_ROI_TABLE,
    ),
    Binding(
        "mouse.roi_table.plot_select", "Mouse: ROI table",
        "In the column plot (the table's chart button): select the ROIs of a point or bar; with Ctrl add them, or take them out", gesture="Click or Ctrl+click a point or bar",
    ),
    Binding(
        "mouse.roi_table.step_any", "Mouse: ROI table", "The same over the number of any ROI, selected or not", gesture="Ctrl+wheel", scope=_ROI_TABLE,
    ),
    Binding(
        "mouse.roi_table.select_rows", "Mouse: ROI table",
        "Select a row (a group header: the whole group). Ctrl+click adds or removes one; Shift+click selects the rows from the last one clicked (Ctrl+Shift adds them); "
        "drag to select the rows passed over. A right-click on a row that is not selected selects it. A click below the last row lets go of the selection",
        gesture="Click, Ctrl / Shift+click, drag", scope=_ROI_TABLE,
    ),
    Binding(
        "mouse.roi_table.drag_rois", "Mouse: ROI table",
        "Move the selected ROIs into a group (drop on its header) or to another place in the list (drop between rows)",
        gesture="Drag a selected row", scope=_ROI_TABLE,
    ),
    Binding(
        "mouse.roi_table.pick_cells", "Mouse: ROI table",
        "Pick cells: click a number of an already selected row again and drag over the numbers (Geometry view). Then copy them; right-click for the menu",
        gesture="Click again and drag", scope=_ROI_TABLE,
    ),
    Binding(
        "mouse.roi_table.select_column", "Mouse: ROI table",
        "Select the column (Ctrl+click adds or removes one, Shift+click extends to it). Selected step columns are the steps selected on the Sensorgram's plan bar, and the other way round",
        gesture="Click a column header", scope=_ROI_TABLE,
    ),
    Binding(
        "mouse.roi_table.sort", "Mouse: ROI table", "Sort the table by the column; again to reverse", gesture="Click a column header's sort end (right for a left-aligned title, left for a right-aligned one)", scope=_ROI_TABLE,
    ),
    # -- tools of the Image view -----------------------------------------------------------------
    Binding(
        "tools.cancel", "Image tools",
        "Leave the tool that is on (Rotate, Crop, Measure, Rectangle, Lasso, Wand, Draw, Histogram range, Threshold, Local contrast): the first Esc drops what the "
        "tool is in the middle of (a placed first point, a crop that is not applied, a straight line being placed), the next one leaves it. Not while a number or text field has the keyboard",
        keys=("Esc",), scope=_TOOLS,
    ),
    Binding(
        "tools.finish", "Image tools", "Finish: Crop applies the crop; Draw (straight lines) finishes the line being placed",
        keys=("Return", "Enter"), scope=_TOOLS,
    ),
    Binding(
        "tools.brush_line_back", "Image tools", "Draw (straight lines): remove the last corner of the line being placed (with only its start left: drop it)",
        keys=("Backspace",), scope=_TOOLS,
    ),
    Binding(
        "tools.rotate_nudge", "Image tools", "Rotate tool: turn the image by 0.1 degree (Left / Down: back, Right / Up: forward)",
        keys=_ARROWS, scope=_TOOLS,
    ),
    Binding(
        "tools.rotate_nudge_medium", "Image tools", "Rotate tool: turn the image by 1 degree",
        keys=tuple(f"Ctrl+{arrow}" for arrow in _ARROWS), scope=_TOOLS,
    ),
    Binding(
        "tools.rotate_nudge_coarse", "Image tools", "Rotate tool: turn the image by 5 degrees",
        keys=tuple(f"Shift+{arrow}" for arrow in _ARROWS), scope=_TOOLS,
    ),
    Binding("range_panel.close", "Image tools", "Close the Range panel (same as its tick button)", keys=("Esc",), scope=_RANGE_PANEL),
    # -- Sensorgram ------------------------------------------------------------------------------
    Binding("plan_text.cancel", "Sensorgram", "Close the step text editor without saving", keys=("Esc",), scope=_PLAN_EDITOR),
    # -- mouse gestures: text only (see the module docstring) ------------------------------------
    Binding("mouse.view.select", "Mouse: image view", "Select the ROI under the pointer", gesture="Click", scope=_VIEW),
    Binding(
        "mouse.view.select_more", "Mouse: image view", "Add the ROI under the pointer to the selection",
        gesture="Ctrl+click or Shift+click", scope=_VIEW,
    ),
    Binding(
        "mouse.view.menu", "Mouse: image view", "Open the menu of the ROIs tab, of the Mask tab (delete the mask, convert it to a selection), or of the tool that is active",
        gesture="Right-click", scope=_VIEW,
    ),
    Binding(
        "mouse.view.rectangle_handles", "Mouse: image view",
        "Selected rectangle ROI: drag an edge or a corner to change its width / height, drag the round knob above it to turn it, drag an edge of its "
        "rim (shown with the reference rims) to change the gap (inner edge) or the thickness (outer edge) (every selected rectangle gets the value)",
        gesture="Drag", scope=_VIEW,
    ),
    Binding("mouse.view.wand", "Mouse: image view", "Magic wand (armed in the selection toolbar): select the feature under the pointer", gesture="Click", scope=_VIEW),
    Binding(
        "mouse.view.select_add", "Mouse: image view",
        "Rectangle, Lasso, Wand, Draw, select by value: add the new selection to the current one (for one selection; the mode picker sets it for all)",
        gesture="Shift+drag or Shift+click", scope=_VIEW,
    ),
    Binding(
        "mouse.view.select_subtract", "Mouse: image view",
        "Rectangle, Lasso, Wand, Draw, select by value: take the new selection out of the current one (for one selection)",
        gesture="Alt+drag or Alt+click", scope=_VIEW,
    ),
    Binding(
        "mouse.view.select_intersect", "Mouse: image view",
        "Rectangle, Lasso, Wand, Draw, select by value: keep only what the new selection and the current one share (for one selection)",
        gesture="Shift+Alt+drag or Shift+Alt+click", scope=_VIEW,
    ),
    Binding(
        "mouse.view.brush", "Mouse: image view",
        "Draw, the selection brush (armed in the selection toolbar), Freehand: paint into the selection; Alt erases from it, Shift+Alt keeps only what the stroke covers (a click is one stamp)",
        gesture="Drag or click (Alt = erase)", scope=_VIEW,
    ),
    Binding(
        "mouse.view.brush_lines", "Mouse: image view",
        "Draw, Straight lines: click for the start and for each corner, double-click (or Enter) to finish; the line is one stroke and one undo step. "
        "Ctrl: the next segment in 15-degree steps. Shift / Alt at the first click: add / erase, as a drag. A drag places one segment",
        gesture="Click, click, double-click (Ctrl = 15-degree steps)", scope=_VIEW,
    ),
    Binding(
        "mouse.toolbar.brush_kind", "Mouse: image view", "Switch Draw between Freehand and Straight lines (on the brush button; its icon shows which)",
        gesture="Wheel", scope=_VIEW,
    ),
    Binding(
        "mouse.toolbar.tool_settings", "Mouse: image view",
        "Open the numbers of a tool (the brush's kind and size, the wand's settings, Threshold, Local contrast, the Histogram range) beside its button of the selection toolbar",
        gesture="Right-click", scope=_VIEW,
    ),
    Binding(
        "mouse.toolbar.view_menu", "Mouse: image view",
        "Open the menu of a button of the View ribbon (the column beside the image; the menu opens beside the button, over the image): colour and "
        "transparency of the histogram highlight, mask, sample ROIs and reference rims, the label places and size, the "
        "landmarks' every-wavelength switch, the group-label strip, the scale bar's pixels / micrometers and colour, the Display range's numbers. A left click on those buttons shows or hides the overlay",
        gesture="Right-click", scope=_VIEW,
    ),
    Binding(
        "mouse.rail.move", "Mouse: image view",
        "Move a side ribbon (the selection toolbar or the View ribbon): drag its grip, the strip of three dots at its top, to the other half of the image; "
        "a frame shows where it will dock. Both ribbons may be on the same side",
        gesture="Drag the grip", scope=_VIEW,
    ),
    Binding(
        "mouse.rail.roll", "Mouse: image view",
        "Roll a side ribbon up, out of the way (only its handle is left; the View ribbon rolled up also stops the Histogram following the area selection), "
        "and roll it down again",
        gesture="Double-click the grip; click the handle", scope=_VIEW,
    ),
    Binding(
        "mouse.rail.menu", "Mouse: image view",
        "The same two commands as words: Hide / Show the ribbon, Move to the other side of the image",
        gesture="Right-click the grip", scope=_VIEW,
    ),
    Binding(
        "mouse.view.tool_adjust", "Mouse: image view",
        "Draw: set the brush size (sideways, right = bigger). Threshold, Local contrast: set the threshold (sideways, right = a bigger region) "
        "and the sigma (up = bigger), with the tool armed",
        gesture="Right-drag", scope=_VIEW,
    ),
    Binding(
        "mouse.view.select_by_value", "Mouse: image view",
        "Select by value (Histogram range, Threshold, Local contrast: pick the tool in the selection toolbar): select what the method finds "
        "(with the Threshold armed, the pixels a click would select are tinted on the image)",
        gesture="Click on the image", scope=_VIEW,
    ),
    Binding(
        "mouse.toolbar.layers", "Mouse: image view",
        "Layers (Image / ROI / Ignore mask): the wheel over the Layers button changes the active layer the wand works on; a click or a right-click shows "
        "the layers with an eye each (show / hide) and picks the active one",
        gesture="Click, right-click or wheel", scope=_VIEW,
    ),
    Binding(
        "mouse.toolbar.select_mode", "Mouse: image view",
        "Pick the selection mode: Replace, Add, Subtract, Intersect (the Venn-diagram button of the selection toolbar: click or right-click for the menu, wheel to step)",
        gesture="Click, right-click or wheel", scope=_VIEW,
    ),
    Binding(
        "mouse.toolbar.menus", "Mouse: image view",
        "Open the pop-up of the selection toolbar's View eye (how the selection looks) or of its Modify selection button (Grow, Shrink, Open, Close, Fill holes, Invert)",
        gesture="Click or right-click", scope=_VIEW,
    ),
    Binding(
        "mouse.view.wand_adjust", "Mouse: image view",
        "Magic wand: set the threshold (sideways, right = bigger region) and Grow (up = more) without opening the settings",
        gesture="Right-drag", scope=_VIEW,
    ),
    Binding(
        "mouse.toolbar.wand_settings", "Mouse: image view", "Open the magic wand's settings (on the wand button of the selection toolbar)",
        gesture="Right-click", scope=_VIEW,
    ),
    Binding(
        "mouse.toolbar.wand_method", "Mouse: image view", "Switch the magic wand's method: Contrast, Brightness, Edges (on the wand button)",
        gesture="Wheel", scope=_VIEW,
    ),
    Binding(
        "mouse.toolbar.threshold_side", "Mouse: image view",
        "Switch the Threshold between Brighter and Darker than the local background (on the Threshold button; its icon shows which)",
        gesture="Wheel", scope=_VIEW,
    ),
    Binding("mouse.view.decoration_move", "Mouse: image view", "Move the scale bar or the signal map's legend", gesture="Drag it", scope=_VIEW),
    Binding("mouse.view.scale_bar_units", "Mouse: image view", "Scale bar: pixels or micrometers", gesture="Double-click the scale bar", scope=_VIEW),
    Binding(
        "mouse.view.decoration_menu", "Mouse: image view", "Scale bar or signal map legend: its menu (scale bar length, colours, reset position, ...)",
        gesture="Right-click it", scope=_VIEW,
    ),
    Binding("mouse.view.zoom", "Mouse: image view", "Zoom the image", gesture="Wheel", scope=_VIEW),
    Binding("mouse.view.zoom_fine", "Mouse: image view", "Zoom the image in finer steps", gesture="Ctrl+wheel", scope=_VIEW),
    Binding("mouse.view.pan", "Mouse: image view", "Pan the image", gesture="Middle-drag", scope=_VIEW),
    Binding("mouse.slider.set", "Mouse: sliders", "Set the value", gesture="Click or drag", scope=_SLIDERS),
    Binding(
        "mouse.slider.step", "Mouse: sliders",
        "Step the value (leaves out what the slideshow skips, stays in the Range); on the wavelength slider one more turn at the end "
        "goes on into the next / previous cube",
        gesture="Wheel", scope=_SLIDERS,
    ),
    Binding(
        "mouse.slider.keys", "Mouse: sliders", "Step the value, or go to the first / last (as the wheel: Skip and Range apply)",
        gesture="Arrow keys, Page Up / Down, Home / End after a click on the slider", scope=_SLIDERS,
    ),
    Binding(
        "mouse.slider.menu", "Mouse: sliders", "Frame icons (Reference, Ignore, Dark, cube unit) and the Range's start / end",
        gesture="Right-click a slider", scope=_SLIDERS,
    ),
    Binding("mouse.slider.unit", "Mouse: sliders", "Show cubes by number or by start time", gesture="Double-click the Cube title", scope=_SLIDERS),
    Binding(
        "mouse.slider.ribbon_roll", "Mouse: sliders", "Roll the slider ribbon up (click its handle to roll it down again)",
        gesture="Double-click empty space of the slider ribbon", scope=_SLIDERS,
    ),
    Binding(
        "mouse.slider.row_go", "Mouse: sliders",
        "ROI / Mask rows: go to a mark exactly; on empty space go there as a drag on the slider above would (Skip and Range apply)",
        gesture="Click or drag", scope="Cube strip",
    ),
    Binding("mouse.slider.zoom", "Mouse: sliders", "Zoom the axis", gesture="Ctrl+wheel", scope=_SLIDERS),
    Binding("mouse.slider.pan_wheel", "Mouse: sliders", "Pan the zoomed axis", gesture="Shift+wheel or side wheel", scope=_SLIDERS),
    Binding("mouse.slider.pan", "Mouse: sliders", "Pan the zoomed axis", gesture="Middle-drag", scope=_SLIDERS),
    Binding("mouse.slider.reset", "Mouse: sliders", "Show the whole axis again", gesture="Middle double-click", scope=_SLIDERS),
    Binding("mouse.slider.marks", "Mouse: sliders", "Cube strip: hop to the previous / next mark", gesture="Wheel", scope="Cube strip"),
    Binding("mouse.slider.mark_menu", "Mouse: sliders", "Cube strip: open the menu of a mark", gesture="Right-click on a mark", scope="Cube strip"),
    Binding("mouse.play_speed", "Mouse: sliders", "Change the slideshow speed", gesture="Wheel on the speed button", scope="Slideshow controls"),
    Binding(
        "mouse.sensorgram.anchor_add", "Mouse: Sensorgram", "Add a baseline anchor point at the nearest cube", gesture="Click",
        scope="Sensorgram plot, anchor-point edit on",
    ),
    Binding(
        "mouse.sensorgram.anchor_remove", "Mouse: Sensorgram", "Remove a baseline anchor point", gesture="Right-click on its square",
        scope="Sensorgram plot, anchor-point edit on",
    ),
    Binding(
        "mouse.sensorgram.anchor_menu", "Mouse: Sensorgram", "Anchor menu: add here, remove nearest, scope, clear all, stop editing",
        gesture="Right-click away from the squares", scope="Sensorgram plot, anchor-point edit on",
    ),
    Binding(
        "mouse.sensorgram.plan_move", "Mouse: Sensorgram", "Plan bar: slide the selected step(s) along time (after Move in a step's right-click menu); the length stays",
        gesture="Drag the step", scope="Sensorgram plan bar, Move armed",
    ),
    Binding(
        "mouse.guides.decimals", "Mouse: Sensorgram", "Guides panel: one decimal more (up) or fewer (down) in the written y value", gesture="Wheel on the Decimals control",
        scope="Guides panel (Sensorgram, LbL, S_bulk)",
    ),
    Binding(
        "mouse.guides.value", "Mouse: Sensorgram", "Guides panel: move a guide by one unit of its last shown decimal (Ctrl: ten units); up = higher", gesture="Wheel or Ctrl+wheel on a Value field",
        scope="Guides panel (Sensorgram, LbL, S_bulk)",
    ),
    Binding(
        "mouse.position.axes", "Mouse: Position check", "Switch the axis unit for the whole app: x cube number / time, y pixels / micrometers",
        gesture="Double-click on the axis label", scope="Position window",
    ),
)

_BY_ID: dict[str, Binding] = {binding.id: binding for binding in BINDINGS}
if len(_BY_ID) != len(BINDINGS):  # a duplicated id would silently hide one binding
    raise RuntimeError("shortcuts.BINDINGS has a duplicated id")

_IGNORED_MODIFIERS = Qt.KeyboardModifier.KeypadModifier | Qt.KeyboardModifier.GroupSwitchModifier


def binding(binding_id: str) -> Binding:
    try:
        return _BY_ID[binding_id]
    except KeyError:
        raise KeyError(f"No shortcut with the id {binding_id!r}: add it to lspr_imaging_app/shortcuts.py") from None


def all_bindings() -> tuple[Binding, ...]:
    return BINDINGS


def sections() -> tuple[str, ...]:
    """The sections in table order, each once."""
    return tuple(dict.fromkeys(item.section for item in BINDINGS))


def sequences(binding_id: str) -> tuple[QKeySequence, ...]:
    """The key sequences of a binding, in table order."""
    return tuple(QKeySequence(text) for text in binding(binding_id).keys)


def display(binding_id: str) -> str:
    """What to show for the keys: ``"Ctrl+Y or Ctrl+Shift+Z"``, or the mouse gesture for an entry with no keys."""
    item = binding(binding_id)
    texts = [sequence.toString(QKeySequence.SequenceFormat.NativeText) for sequence in sequences(binding_id)]
    return " or ".join(texts) if texts else item.gesture


def bind_action(action: QAction, binding_id: str, *, context: Qt.ShortcutContext | None = None) -> None:
    """Give a menu action the keys of ``binding_id``. ``context``: ``ApplicationShortcut`` for a key that must also work from a
    floating panel (a panel outside the main window is its own top-level window); None keeps Qt's default."""
    action.setShortcuts(list(sequences(binding_id)))
    if context is not None:
        action.setShortcutContext(context)


def show_key(action: QAction, binding_id: str) -> QAction:
    """Show the key of ``binding_id`` beside a pop-up menu entry, as text after a tab (Qt's menu convention: drawn right-aligned like a
    shortcut, but registers none). The working key is another, window-lifetime action; a live shortcut on the pop-up entry would also fire
    while the menu is open (Esc would pick "Exit tool" instead of closing the menu). Returns ``action``."""
    action.setText(f"{action.text()}\t{display(binding_id)}")
    return action


def key_matches(key: int, modifiers: Qt.KeyboardModifier, binding_id: str) -> bool:
    """Whether ``key`` with exactly ``modifiers`` is one of the keys of ``binding_id`` (keypad / group-switch flags ignored)."""
    held = modifiers & ~_IGNORED_MODIFIERS
    for sequence in sequences(binding_id):
        if sequence.count() == 1:
            combination = sequence[0]
            if int(combination.key()) == int(key) and combination.keyboardModifiers() == held:
                return True
    return False


def matches(event, binding_id: str) -> bool:
    """:func:`key_matches` for a ``QKeyEvent``."""
    return key_matches(event.key(), event.modifiers(), binding_id)


def find_conflicts(bindings: Iterable[Binding] | None = None) -> list[tuple[str, str, str]]:
    """Pairs ``(key text, id, id)`` that would fight for one key: two bindings of the same scope, or one of scope
    ``EVERYWHERE`` with any other (a menu shortcut takes the key before a widget sees it). ``bindings``: the table by default."""
    seen: dict[str, list[Binding]] = {}
    for item in BINDINGS if bindings is None else bindings:
        for text in item.keys:
            seen.setdefault(QKeySequence(text).toString(QKeySequence.SequenceFormat.PortableText), []).append(item)
    conflicts: list[tuple[str, str, str]] = []
    for text, holders in seen.items():
        for index, first in enumerate(holders):
            for second in holders[index + 1:]:
                if first.scope == second.scope or EVERYWHERE in (first.scope, second.scope):
                    conflicts.append((text, first.id, second.id))
    return conflicts


def shortcuts_as_text() -> str:
    """The whole table as plain text, grouped by section (the dialog's "Copy as text")."""
    lines: list[str] = []
    for section in sections():
        lines.append(section)
        for item in BINDINGS:
            if item.section == section:
                where = "" if item.scope == EVERYWHERE else f" ({item.scope})"
                lines.append(f"  {display(item.id)}: {item.label}{where}")
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"
