"""The canvas tools that the Image panel's ribbon tabs open, and the row of side rails (2026-11-15; the tab pages themselves moved to
`image_ribbon.py` `ImageRibbon` on 2026-12-22, maintainability audit F2).

`build_ribbon_tools` makes what the tabs' buttons drive on the canvas: the ROIs tab's Array, Find* and Stripes tools with the Reorder preview,
Auto rotate / Auto crop (Image tools tab), the scale bar's actions (View controls) and the cursor readout (its icon sits in the View controls).
They draw on the panel's plot and read the frame on screen, so they belong to the panel; each function lists what it reads and creates.
**Still a builder that reaches into the panel** (the next step of `docs/image_panel_split_investigation_2026-11-15.md`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtWidgets import QApplication
from lspr_ui import get_active_theme
from ..cursor_overlay import CursorOverlay
from .array import ArrayController
from .array_find import ArrayFindController
from .array_reorder_preview import ArrayReorderPreview
from .auto_transforms import AutoTransforms
from .general_group import style_general_icon_button
from .panel_constants import CORRECTIONS_TAB
from .scale_bar_actions import ScaleBarActions
from .side_rails import LEFT, RIGHT, SideRail, SideRails
from .stripe_find import StripeFindController
from .tool_ribbon import ROI_TAB

if TYPE_CHECKING:
    from .panel import ImagePanel


def build_ribbon_tools(panel: ImagePanel) -> None:
    """The canvas tools the ribbon's buttons open. Built after `panel.ribbon`. On the panel it
    creates: `_array`, `_array_find`, `_stripes`, `_reorder_preview`, `_auto_transforms`, `_scale_bar_actions`, `_cursor_overlay`
    reads: `ribbon`, `_plot`, `_view`, `_roi_toolbox`, `_roi_overlay`, `_roi_queries`, `_selection`, `_area_selection`, `_transforms`, `_geometry`,
    `_background`, `_chromatic`, `_mask`, `_dataset`, `_array_find_task`, `_stripe_task`, `_last_image_shape`, `_scale_bar_item`, `_cursor_readout`
    calls its methods: `_current_cube`, `_current_wavelength`, `_resolve_reference_frame`, `_on_tool_status`, `_on_auto_crop_readiness`
    """
    ribbon = panel.ribbon
    current_frame = lambda: (panel._current_cube(), panel._current_wavelength())  # noqa: E731 - one shared reader for the three tools
    has_dataset = lambda: bool(panel._dataset.spectral_cubes())  # noqa: E731
    # Array (manual array with a live preview on the canvas): the controller draws on the plot, the ROIs tab gives its button a place.
    panel._array = ArrayController(
        plot=panel._plot, toolbox=panel._roi_toolbox, selection=panel._selection, chromatic=panel._transforms, geometry=panel._geometry,
        current_frame=current_frame, host=panel, parent=panel,
    )
    panel._array.status.connect(panel._on_tool_status)
    # Find* (the array finder, next to Array): same place, its own pop-out; works on the reference-wavelength image of the cube on screen.
    panel._array_find = ArrayFindController(
        plot=panel._plot, toolbox=panel._roi_toolbox, selection=panel._selection, area_selection=panel._area_selection, image_shape=lambda: panel._last_image_shape,
        chromatic=panel._transforms, geometry=panel._geometry, background=panel._background, mask=panel._mask, task=panel._array_find_task,
        current_frame=current_frame, resolve_reference=panel._resolve_reference_frame,
        load_plane=panel._dataset.load_plane, has_dataset=has_dataset, host=panel, parent=panel,
    )
    panel._array_find.status.connect(panel._on_tool_status)
    # Stripes (sample + reference rectangles on a striped sample, next to Find*): same place, its own pop-out, the same reference-wavelength image.
    panel._stripes = StripeFindController(
        plot=panel._plot, toolbox=panel._roi_toolbox, selection=panel._selection, area_selection=panel._area_selection, image_shape=lambda: panel._last_image_shape,
        chromatic=panel._transforms, geometry=panel._geometry, background=panel._background, task=panel._stripe_task,
        current_frame=current_frame, resolve_reference=panel._resolve_reference_frame,
        load_plane=panel._dataset.load_plane, has_dataset=has_dataset, host=panel, parent=panel,
    )
    panel._stripes.status.connect(panel._on_tool_status)
    ribbon.roi_tab.add_array(panel._array, panel._array_find, panel._stripes)
    # Reorder (the third icon of that section): while its pick-up is open the canvas shows the numbers the ROIs would get.
    panel._reorder_preview = ArrayReorderPreview(
        plot=panel._plot, overlay=panel._roi_overlay, toolbox=panel._roi_toolbox, selection=panel._selection,
        view_centers=lambda: panel._roi_queries.view_centers(current_frame(), panel._transforms.affine_for(current_frame())),
        button=ribbon.roi_tab.reorder_button, parent=panel,
    )
    # Auto rotate and Auto crop (Image tools tab) act through the ROIs tab's array tools. Auto crop also shows which of its dependencies are
    # still missing, and its menu rows lead to the tab that fixes them.
    panel._auto_transforms = AutoTransforms(
        toolbox=panel._roi_toolbox, selection=panel._selection, geometry=panel._geometry, background=panel._background, chromatic=panel._chromatic,
        load_plane=panel._dataset.load_plane, has_dataset=has_dataset, raw_plane_shape=panel._dataset.raw_plane_shape,
        resolve_reference=panel._resolve_reference_frame,
        finder_settings=lambda: panel._array_find.panel.settings(),  # the Find pop-out's own settings, as last set (dark / bright spots, mask, thresholds)
        dialog_parent=panel, parent=panel,
    )
    panel._auto_transforms.status.connect(panel._on_tool_status)
    app = QApplication.instance()
    if app is not None:
        app.aboutToQuit.connect(panel._auto_transforms.shutdown)
    section = ribbon.transforms_section
    section.auto_rotate_requested.connect(panel._auto_transforms.auto_rotate)
    section.auto_crop_requested.connect(panel._auto_transforms.auto_crop)
    section.navigate_requested.connect(lambda key: ribbon.show_tab(ROI_TAB if key == "rois" else CORRECTIONS_TAB))
    panel._auto_transforms.auto_crop_readiness_changed.connect(panel._on_auto_crop_readiness)
    panel._on_auto_crop_readiness(panel._auto_transforms.auto_crop_readiness())

    # The scale bar's right-click menu, double-click and remembered look.
    panel._scale_bar_actions = ScaleBarActions(panel._scale_bar_item, panel._geometry, ribbon.view_tab.scale_bar_controls, panel._on_tool_status, panel)
    ribbon.view_tab.scale_bar_color_changed.connect(panel._scale_bar_actions.set_color)

    # Cursor-crosshair toggle (maintainer, 2026-09-29). It shares `CursorOverlay` with the Histogram plot; only `CursorReadout.value_at` differs
    # (a pixel lookup here, a nearest-bin lookup there). Its live text goes to the canvas corner, so the icon never changes width.
    panel._cursor_overlay = CursorOverlay(
        scene_view=panel._view,
        plot_item=panel._plot,
        overlay_parent=ribbon,
        value_at=panel._cursor_readout.value_at,
        theme=get_active_theme(),
        readout_sink=panel._cursor_readout.set_text,
    )
    # Styled like the bar's other icons: the shared look overrides the class's own default sizing (tuned for the Histogram's gear button).
    style_general_icon_button(panel._cursor_overlay.icon_label)
    ribbon.view_tab.add_image_icon(panel._cursor_overlay.icon_label)  # first icon of the View controls' "Image" group, the scale bar's icon next to it


def build_side_rails(panel: ImagePanel) -> SideRails:
    """The row under the top bar (2026-11-22): the pyqtgraph view with the selection toolbar and the View ribbon beside it, each a rail that can be
    docked on either side of the image and rolled up (`side_rails.py`). On the panel it
    creates: nothing (the caller keeps the row as `side_rails`)
    reads: `_selection_tools`, `_view`, `ribbon`, `view_controls_open_changed`
    calls its methods: none
    """
    rails = SideRails(panel._view, panel)
    toolbar = panel._selection_tools.toolbar
    rails.add_rail(SideRail("selection", "Selection toolbar", toolbar, rails, side=LEFT, on_side=toolbar.set_side))
    view = SideRail("view", "View ribbon", panel.ribbon.view_ribbon, rails, side=RIGHT, on_side=panel.ribbon.view_tab.set_side)
    rails.add_rail(view)
    view.expanded_changed.connect(panel.view_controls_open_changed)

    def margins() -> None:
        # No pyqtgraph margin between the selection toolbar and the image (maintainer, 2026-11-15), on whichever side it stands; 9 px at the other edge.
        selection_left = rails.side_of("selection") == LEFT
        panel._view.ci.setContentsMargins(0 if selection_left else 9, 9, 9 if selection_left else 0, 9)

    rails.arranged.connect(margins)
    margins()
    return rails
