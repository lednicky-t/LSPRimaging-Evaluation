"""The Image panel's canvas: an object that owns the pyqtgraph view and everything drawn on it (maintainability audit F2; it replaces
`canvas_build.py`, which built the same items onto the panel's private fields).

`ImageCanvas` owns (public attributes):

- `view` (the `GraphicsLayoutWidget`), `plot` (its `PlotItem`), `image_item` and `no_data_item` (the checker under no-data pixels);
- the overlays, **created in the order that decides what paints over what**: the mask and highlight tints (handed in), `edit_preview_layer`,
  `lock_layer`, `roi_overlay`, `signal_map`, `chunk_grid_curve`, `source_grid_curve`, the three landmark items, `scale_bar_item`, `crop_outline_curve`;
- `decorations` (draws the scale bar, landmarks, crop outline and chunk grids);
- the canvas tools: `rotate_tool`, `crop_tool`, `measure_tool`, `area_tool`, the two floating control widgets `crop_controls` /
  `measure_controls` and `crop_measure` (where those sit and what the tools' results do to them), and `cursor_readout`.

The canvas never calls into the panel: what it needs from it (the frame on screen, the status line, the drag handlers, redraws) is handed in
as functions. Every Qt object keeps the panel as its parent, so lifetimes are those of the panel. Drawing a frame (`_on_rendered`, `_redraw`,
`_draw_*`) stays on the panel and reads these items as `self._canvas.<item>`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pyqtgraph as pg
from PyQt6.QtCore import QRectF
from PyQt6.QtWidgets import QGraphicsView, QWidget

from lspr_ui import get_active_theme

from .area_selection_tool import AreaSelectionTool
from .crop_measure_controls import CropMeasureControls
from .crop_size_controls import CropSizeControls
from .crop_tool import CropTool
from .cursor_readout import CursorReadout
from .decoration_overlays import DecorationOverlays
from .edit_preview_layer import EditPreviewLayer
from .gpu_view import mark_opaque
from .image_controls import ImageViewBox
from .lock_layer import LockLayer
from .measure_controls import MeasureCalibrationControls
from .measure_line_tool import MeasureLineTool
from .overlay_tint import OverlayTint
from .panel_constants import _CHUNK_GRID_COLOR, _CROP_OUTLINE_COLOR, _PREVIEW_TOOLS, _SOURCE_GRID_COLOR
from .roi_overlay import RoiOverlay, add_curve
from .rotate_line_tool import RotateLineTool
from .scale_bar_overlay import ScaleBarItem
from .signal_map_display import SignalMapDisplay
from .timed_canvas import TimedImageItem, TimedLayoutWidget


class ImageCanvas:
    """The Image panel's view and the items on it. Built once by the panel; see the module docstring for what it owns."""

    def __init__(
        self,
        panel: QWidget,
        *,
        dataset: Any,
        geometry: Any,
        chromatic: Any,
        mask: Any,
        area_selection: Any,
        active_tool: Any,
        roi_display: Any,
        mask_tint: OverlayTint,
        highlight_tint: OverlayTint,
        image_shape: Callable[[], tuple[int, int] | None],
        current_cube: Callable[[], int],
        current_wavelength: Callable[[], float],
        schedule_redraw: Callable[[], None],
        redraw_rois: Callable[[], None],
        refresh_overlay_items: Callable[[], None],
        roi_at: Callable[[float, float], int | None],
        status: Callable[[str], None],
        left_drag: Callable[[object], bool],
        right_drag: Callable[[object], bool],
        landmarks_view: tuple[bool, bool],
        landmarks_view_changed: Callable[[bool, bool], None],
        cursor_value_changed: Callable[[object], None],
    ) -> None:
        preview_tool_active = lambda: active_tool.active() in _PREVIEW_TOOLS  # noqa: E731 - one reader for the layers that hide under Rotate / Crop
        # Parent passed at construction, never set later via a layout that is not attached yet: a parentless widget flashes as a phantom window.
        self.view = TimedLayoutWidget(parent=panel)
        # Repaint the whole canvas on every change: the cursor crosshair's InfiniteLines span the full view, and Qt's partial-update
        # rectangles left stale copies of them behind as ghost lines.
        self.view.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        mark_opaque(self.view.viewport())  # its background brush fills it: the widgets behind need no repaint (gpu_view.py)
        self.refresh_theme()
        # ImageViewBox: middle-drag pans, wheel zooms, left/right drags do nothing (image_controls.py).
        self.plot = self.view.addPlot(viewBox=ImageViewBox())
        self.plot.invertY(True)  # image row 0 at the top
        self.plot.setAspectLocked(True)
        self.plot.hideAxis("left")
        self.plot.hideAxis("bottom")
        self.plot.setMenuEnabled(False)

        # Pixels without a value (NaN, e.g. rotation corners) are transparent in `image_item`; this checker sits underneath so they read as
        # "no data" and never as black or a colormap colour.
        self.no_data_item = pg.ImageItem(axisOrder="row-major")
        self.no_data_item.setZValue(-1)
        self.no_data_item.hide()
        self.plot.addItem(self.no_data_item)

        self.image_item = TimedImageItem(axisOrder="row-major")
        self.plot.addItem(self.image_item)

        # **From here on the order of creation is the paint order.**
        # The mask tint, between the image and the ROI curves (so ROI markers stay legible over it). Row-major, like `image_item`.
        mask_tint.attach(self.plot)
        # The Histogram highlight tint: the same shape, a separate item so the two tints are shown, hidden and recoloured independently.
        highlight_tint.attach(self.plot)

        # The Mask tab's edit preview: the pixels the picked tool would select or change, one more tint above the two above and below the
        # ROI curves. Fed by `MaskTab.edit_preview` once the ribbon exists (`ImagePanel._build_ribbon`).
        self.edit_preview_layer = EditPreviewLayer(self.plot, geometry, area_selection, hidden=preview_tool_active)
        # The selection lock: everything outside it dimmed, its border a solid line. Above the tints, below the ROI curves.
        self.lock_layer = LockLayer(self.plot, area_selection, hidden=preview_tool_active, image_shape=image_shape)

        # The ROI circles, reference rings, selection highlight and labels (roi_overlay.py). How they are drawn is the "ROIs" ribbon tab
        # (`roi_overlay_controls.py`); display-only: the panel owns the values, no other module does.
        self.roi_overlay = RoiOverlay(self.plot, roi_display)
        # The signal map: ROIs coloured by their response, its legend and hover text (`signal_map_display.py`); the owner calls `signal_map.set_view`.
        self.signal_map = SignalMapDisplay(self.plot, panel, redraw_rois, roi_at)
        self.chunk_grid_curve = add_curve(self.plot, _CHUNK_GRID_COLOR, width=1.0, dashed=True)
        self.source_grid_curve = add_curve(self.plot, _SOURCE_GRID_COLOR, width=1.0, dashed=True)
        # Chromatic landmark overlay: crosses = *estimated* (tracked on the image) positions, dots = *fitted* positions (what the correction
        # model says), lines connect them, each in its wavelength's own colour (`wavelength_color.py`). Symbol sizes are screen pixels; styling
        # is set per draw (`DecorationOverlays.draw_landmarks`).
        self.landmark_line_item = pg.PlotDataItem(connect="finite")
        self.plot.addItem(self.landmark_line_item)
        self.landmark_observed_item = pg.ScatterPlotItem(pxMode=True)
        self.landmark_fitted_item = pg.ScatterPlotItem(pxMode=True)
        self.plot.addItem(self.landmark_observed_item)
        self.plot.addItem(self.landmark_fitted_item)
        # Scale bar: a screen-space child of the ViewBox (`scale_bar_overlay.py`), laid out by `DecorationOverlays.draw_scale_bar`.
        self.scale_bar_item = ScaleBarItem(self.plot.vb)
        self.scale_bar_item.set_image_rect(self.image_rect)
        self.signal_map.legend.set_image_rect(self.image_rect)
        # ROI labels (the ROIs tab's toggle): the same kind of item, see `roi_label_overlay.py`.
        self.roi_overlay.attach_labels()
        self.roi_overlay.layers.set_refresher(refresh_overlay_items)
        # Drawn only while a preview tool is active (`ImagePanel._draw_overlays`).
        self.crop_outline_curve = add_curve(self.plot, _CROP_OUTLINE_COLOR, width=1.5, dashed=True)
        # The scale bar, landmarks, crop outline and chunk grids above are drawn by one object (decoration_overlays.py); the items stay
        # created here, in this order, because it decides what paints over what.
        self.decorations = DecorationOverlays(
            dataset,
            geometry,
            chromatic,
            view=self.view,
            chunk_grid_curve=self.chunk_grid_curve,
            source_grid_curve=self.source_grid_curve,
            crop_outline_curve=self.crop_outline_curve,
            landmark_line_item=self.landmark_line_item,
            landmark_observed_item=self.landmark_observed_item,
            landmark_fitted_item=self.landmark_fitted_item,
            scale_bar_item=self.scale_bar_item,
            legend_item=self.signal_map.legend,
            preview_tool_active=preview_tool_active,
            last_image_shape=image_shape,
            current_cube=current_cube,
            current_wavelength=current_wavelength,
            schedule_redraw=schedule_redraw,
            view_changed=landmarks_view_changed,
            landmarks_visible=landmarks_view[0],
            landmarks_all_wavelengths=landmarks_view[1],
        )
        self.plot.vb.sigRangeChanged.connect(self.decorations.draw_scale_bar)
        self.plot.vb.sigResized.connect(self.decorations.draw_scale_bar)

        self.rotate_tool = RotateLineTool(self.plot, geometry, parent=panel)
        self.rotate_tool.status_changed.connect(status)

        self.crop_tool = CropTool(self.plot, geometry, parent=panel)
        self.crop_tool.status_changed.connect(status)
        # Left-button drags do nothing by default (image_controls.py); Crop is the first tool to claim them: it declines (returns False)
        # unless it is the active tool, so every other case is untouched.
        self.plot.vb.set_left_drag_handler(left_drag)
        self.plot.vb.set_right_drag_handler(right_drag)  # the armed tool's numbers (tool_drag.py)

        # A real QWidget (QSpinBox / QToolButton need actual input, unlike a painted overlay item: see crop_size_controls.py), parented to
        # the viewport so it draws on top of the graphics content. Positioned in screen pixels by `CropMeasureControls.reposition_crop`;
        # hidden until Crop is active and has a rectangle to show a size for.
        self.crop_controls = CropSizeControls(self.view.viewport(), get_active_theme())
        self.crop_controls.setVisible(False)
        self.crop_controls.size_edited.connect(self.crop_tool.set_size)

        self.measure_tool = MeasureLineTool(self.plot, geometry, parent=panel)
        self.measure_tool.status_changed.connect(status)

        self.measure_controls = MeasureCalibrationControls(self.view.viewport(), get_active_theme())
        self.measure_controls.setVisible(False)
        # Where the two floating control widgets sit and what the tools' results do to them (crop_measure_controls.py).
        self.crop_measure = CropMeasureControls(
            self.plot,
            self.view,
            geometry,
            active_tool,
            crop_tool=self.crop_tool,
            crop_controls=self.crop_controls,
            measure_tool=self.measure_tool,
            measure_controls=self.measure_controls,
            status=status,
        )
        self.crop_tool.changed.connect(self.crop_measure.on_crop_tool_changed)
        self.plot.vb.sigTransformChanged.connect(self.crop_measure.reposition_crop)
        self.crop_controls.apply_requested.connect(self.crop_measure.on_crop_apply_requested)
        self.measure_tool.measured.connect(self.crop_measure.on_measure_measured)
        self.measure_controls.apply_requested.connect(self.crop_measure.on_measure_apply_requested)
        self.plot.vb.sigTransformChanged.connect(self.crop_measure.reposition_measure)

        # Area selection: drag gesture + marching-ants outline. The state is `AreaSelectionModule`'s; this only draws and forwards.
        self.area_tool = AreaSelectionTool(
            self.plot, area_selection, parent=panel, notify=status,
            brush_diameter=lambda: float(mask.settings().brush_size_px),
        )

        # Cursor readout text on the canvas, top-left; its toggle sits in the View controls (cursor_readout.py).
        self.cursor_readout = CursorReadout(self.view.viewport(), self.image_item, value_changed=cursor_value_changed)

    def image_rect(self) -> QRectF | None:
        """Where the image is on the plot, in the ViewBox's (screen) coordinates: the scale bar and the legend are placed on it."""
        image = self.image_item.boundingRect()
        if image.isEmpty():
            return None
        return self.plot.vb.childTransform().mapRect(self.image_item.mapRectToParent(image))

    def refresh_theme(self) -> None:
        """The active theme's canvas background, and the floating controls' and readout's look once they exist (the first call is
        during construction). Pyqtgraph draws its own canvas and ignores Qt style sheets, so a theme switch has to be applied by hand."""
        theme = get_active_theme()
        self.view.setBackground(theme.toolbar_bg)
        if hasattr(self, "cursor_readout"):
            self.crop_controls.refresh_theme(theme)
            self.measure_controls.refresh_theme(theme)
            self.cursor_readout.restyle()
