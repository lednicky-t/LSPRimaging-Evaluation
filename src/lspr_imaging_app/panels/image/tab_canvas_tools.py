"""The canvas tools that the Image panel's ribbon tabs open: an object that owns them (maintainability audit F2; it replaces
`ribbon_build.build_ribbon_tools`, which built the same tools onto the panel's private fields).

`TabCanvasTools` owns (public attributes):

- `array`, `array_find`, `stripes`: the ROIs tab's Array, Find* and Stripes tools, each drawing a live preview on the plot;
- `reorder_preview`: the numbers the ROIs would get, shown while the ROIs tab's Reorder pick-up is open;
- `auto_transforms`: Auto rotate and Auto crop (Image tools tab), which act through the array tools;
- `scale_bar_actions`: the scale bar's right-click menu, double-click and remembered look (View controls);
- `cursor_overlay`: the cursor crosshair; its icon sits in the View controls, its text in the canvas corner (`ImageCanvas.cursor_readout`).

Built after the ribbon (the tools put their buttons on its tabs) and the canvas (they draw on its plot). The tools never call into the
panel: what they need from it (the frame on screen, the status line, the reference frame) is handed in as functions.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PyQt6.QtWidgets import QApplication, QWidget

from lspr_ui import get_active_theme

from ..cursor_overlay import CursorOverlay
from .array import ArrayController
from .array_find import ArrayFindController
from .array_reorder_preview import ArrayReorderPreview
from .auto_transforms import AutoCropReadiness, AutoTransforms
from .general_group import style_general_icon_button
from .image_canvas import ImageCanvas
from .image_ribbon import ImageRibbon
from .panel_constants import CORRECTIONS_TAB
from .scale_bar_actions import ScaleBarActions
from .stripe_find import StripeFindController
from .tool_ribbon import ROI_TAB


class TabCanvasTools:
    """The tools the ribbon's buttons open on the canvas. Built once by the panel; see the module docstring for what it owns."""

    def __init__(
        self,
        panel: QWidget,
        canvas: ImageCanvas,
        ribbon: ImageRibbon,
        *,
        dataset: Any,
        geometry: Any,
        chromatic: Any,
        corrections: Any,
        background: Any,
        mask: Any,
        roi_toolbox: Any,
        selection: Any,
        area_selection: Any,
        array_find_task: Any,
        stripe_task: Any,
        image_shape: Callable[[], tuple[int, int] | None],
        current_frame: Callable[[], tuple[int, float]],
        view_centers: Callable[[tuple[int, float], Any], Any],
        resolve_reference_frame: Callable[[], tuple[int, float] | None],
        status: Callable[[str], None],
        auto_crop_readiness_changed: Callable[[AutoCropReadiness], None],
    ) -> None:
        plot = canvas.plot
        has_dataset = lambda: bool(dataset.spectral_cubes())  # noqa: E731 - one reader for the tools below
        # Array (manual array with a live preview on the canvas): the controller draws on the plot, the ROIs tab gives its button a place.
        self.array = ArrayController(
            plot=plot, toolbox=roi_toolbox, selection=selection, chromatic=corrections, geometry=geometry,
            current_frame=current_frame, host=panel, parent=panel,
        )
        self.array.status.connect(status)
        # Find* (the array finder, next to Array): same place, its own pop-out; works on the reference-wavelength image of the cube on screen.
        self.array_find = ArrayFindController(
            plot=plot, toolbox=roi_toolbox, selection=selection, area_selection=area_selection, image_shape=image_shape,
            chromatic=corrections, geometry=geometry, background=background, mask=mask, task=array_find_task,
            current_frame=current_frame, resolve_reference=resolve_reference_frame,
            load_plane=dataset.load_plane, has_dataset=has_dataset, host=panel, parent=panel,
        )
        self.array_find.status.connect(status)
        # Stripes (sample + reference rectangles on a striped sample, next to Find*): same place, its own pop-out, the same reference-wavelength image.
        self.stripes = StripeFindController(
            plot=plot, toolbox=roi_toolbox, selection=selection, area_selection=area_selection, image_shape=image_shape,
            chromatic=corrections, geometry=geometry, background=background, task=stripe_task,
            current_frame=current_frame, resolve_reference=resolve_reference_frame,
            load_plane=dataset.load_plane, has_dataset=has_dataset, host=panel, parent=panel,
        )
        self.stripes.status.connect(status)
        ribbon.roi_tab.add_array(self.array, self.array_find, self.stripes)
        # Reorder (the third icon of that section): while its pick-up is open the canvas shows the numbers the ROIs would get.
        self.reorder_preview = ArrayReorderPreview(
            plot=plot, overlay=canvas.roi_overlay, toolbox=roi_toolbox, selection=selection,
            view_centers=lambda: view_centers(current_frame(), corrections.affine_for(current_frame())),
            button=ribbon.roi_tab.reorder_button, parent=panel,
        )
        # Auto rotate and Auto crop (Image tools tab) act through the ROIs tab's array tools. Auto crop also shows which of its dependencies are
        # still missing, and its menu rows lead to the tab that fixes them.
        self.auto_transforms = AutoTransforms(
            toolbox=roi_toolbox, selection=selection, geometry=geometry, background=background, chromatic=chromatic,
            load_plane=dataset.load_plane, has_dataset=has_dataset, raw_plane_shape=dataset.raw_plane_shape,
            resolve_reference=resolve_reference_frame,
            finder_settings=lambda: self.array_find.panel.settings(),  # the Find pop-out's own settings, as last set (dark / bright spots, mask, thresholds)
            dialog_parent=panel, parent=panel,
        )
        self.auto_transforms.status.connect(status)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.auto_transforms.shutdown)
        section = ribbon.transforms_section
        section.auto_rotate_requested.connect(self.auto_transforms.auto_rotate)
        section.auto_crop_requested.connect(self.auto_transforms.auto_crop)
        section.navigate_requested.connect(lambda key: ribbon.show_tab(ROI_TAB if key == "rois" else CORRECTIONS_TAB))
        self.auto_transforms.auto_crop_readiness_changed.connect(auto_crop_readiness_changed)
        auto_crop_readiness_changed(self.auto_transforms.auto_crop_readiness())

        # The scale bar's right-click menu, double-click and remembered look.
        self.scale_bar_actions = ScaleBarActions(canvas.scale_bar_item, geometry, ribbon.view_tab.scale_bar_controls, status, panel)
        ribbon.view_tab.scale_bar_color_changed.connect(self.scale_bar_actions.set_color)

        # Cursor-crosshair toggle. It shares `CursorOverlay` with the Histogram plot; only `CursorReadout.value_at` differs (a pixel lookup
        # here, a nearest-bin lookup there). Its live text goes to the canvas corner, so the icon never changes width.
        self.cursor_overlay = CursorOverlay(
            scene_view=canvas.view,
            plot_item=plot,
            overlay_parent=ribbon,
            value_at=canvas.cursor_readout.value_at,
            theme=get_active_theme(),
            readout_sink=canvas.cursor_readout.set_text,
        )
        # Styled like the bar's other icons: the shared look overrides the class's own default sizing (tuned for the Histogram's gear button).
        style_general_icon_button(self.cursor_overlay.icon_label)
        ribbon.view_tab.add_image_icon(self.cursor_overlay.icon_label)  # first icon of the View controls' "Image" group, the scale bar's icon next to it

    def on_frame(self) -> None:
        """A new frame is on screen: the Array, Find* and Stripes previews follow it (each a no-op while its pop-out is closed)."""
        self.array.on_frame()
        self.array_find.on_frame()
        self.stripes.on_frame()
