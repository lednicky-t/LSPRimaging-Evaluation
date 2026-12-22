"""The Image panel's ribbon: an object that owns its tab pages (2026-12-22, maintainability audit F2; it replaces the tab builders of
`ribbon_build.py`, which built the same widgets onto the panel's private fields).

`ImageRibbon` is the bar above the canvas. What it owns (public attributes):

- the tab pages: `transforms_section` (Image tools), `mask_tab`, `roi_tab`, `chromatic_tab` (Corrections, with `position_group` in it),
  `background_tab`, `analysis_tab`, `export_tab` (OME-Zarr);
- `view_tab` and `view_ribbon`: the View controls. They are not a tab: `build_side_rails` puts `view_ribbon` beside the image;
- `tool_ribbon` (the row of tabs), `drawer` (rolls the ribbon up), `tool_info` (the "i" icon: help for the open tab or the active tool).

The ribbon connects its own parts to each other (the View tab mirrors buttons of the Mask, ROIs, Corrections, Background and OME-Zarr
tabs; a tab's status line goes to `status`; the Corrections and Background tabs turn green while their correction is applied). The panel
connects its handlers to the parts' signals; the ribbon never calls into the panel. `image_panel` is handed in only because `MaskTab`
reads the frames the panel renders.

The tools that the tab buttons open on the canvas (Array, Find*, Stripes, Reorder, Auto rotate / crop) and the scale bar and cursor
readout belong to the panel; `ribbon_build.build_ribbon_tools` makes them and hands them to the tabs.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QMouseEvent
from PyQt6.QtWidgets import QHBoxLayout, QToolButton, QWidget

from lspr_ui import get_active_theme, load_tabler_icon

from ...image_tools import ImageTool
from ..ribbon_drawer import RibbonDrawer
from .analysis_tab import AnalysisTab
from .background_tab import BACKGROUND_INFO_HTML, BackgroundTab
from .canvas_tools import _ICON_SIZE, style_bar_icon_button
from .chromatic_tab import ChromaticCorrectionTab, ChromaticUiValues
from .export_tab import ExportTab
from .image_controls import controls_text
from .mask_tab import MaskTab
from .panel_constants import ANALYSIS_TAB, BACKGROUND_TAB, CORRECTIONS_TAB, EXPORT_TAB, MASK_TAB
from .position_group import PositionGroup
from .roi_tab import RoiTab
from .tool_ribbon import ROI_TAB, ImageToolRibbon
from .transforms_settings import TransformsSection
from .view_ribbon import ViewRibbon
from .view_tab import ViewTab

if TYPE_CHECKING:
    from .panel import ImagePanel

# The "i" icon's text per ribbon tab ("Image tools" and "ROIs" show the active tool's canvas controls instead; Analysis and OME-Zarr their own live text).
_TAB_INFO: dict[str, str] = {
    MASK_TAB: (
        "Mask: pixels to ignore (kept out of the background estimate and ROI sampling). "
        "State: edit scope (persistent / individual). "
        "Selection: add / subtract / replace the mask by the selection, or make the mask the selection (the selection tools are beside the image). "
        "Feature map: find the small features of the image and select them (Selection > Add puts them in the mask). Scan, Auto mask: mark and mask frames where something crossed the field. PNG: load/save the mask."
    ),
    CORRECTIONS_TAB: (
        "Chromatic correction: Run finds landmarks on the reference frame and follows them through the "
        "wavelengths (gear: settings). Eye/stack: show landmarks for one or all wavelengths. "
        "Wand: switch the correction on/off. Trash: clear landmarks and correction. "
        "Position: where each frame sits against the reference cube (click: quick check, right-click: full check and results); it only measures."
    ),
    BACKGROUND_TAB: BACKGROUND_INFO_HTML,
}


class ImageRibbon(QWidget):
    """The bar above the Image panel's canvas. Built once by the panel; see the module docstring for what it owns."""

    def __init__(
        self,
        image_panel: ImagePanel,
        *,
        dataset: Any,
        selection: Any,
        geometry: Any,
        active_tool: Any,
        corrections: Any,
        roi_toolbox: Any,
        roi_overlay: Any,
        roi_scope: Any,
        mask: Any,
        mask_scope: Any,
        mask_tint: Any,
        mask_pointers: Any,
        transient_scan: Any,
        mask_auto: Any,
        mask_export: Any,
        feature_map: Any,
        chromatic: Any,
        chromatic_auto: Any,
        background: Any,
        frame_roles: Any,
        session_carry: Any,
        highlight_tint: Any,
        scale_bar_color: QColor,
        resolve_reference_frame: Callable[[], tuple[int, float] | None],
        image_aspect: Callable[[], float],
        visible_cube_range: Callable[[], tuple[int, int] | None],
        status: Callable[[str], None],
        initial_chromatic_values: ChromaticUiValues | None,
        initial_chromatic_view: tuple[bool, bool],
        show_background: bool,
        initial_category: str | None,
    ) -> None:
        super().__init__(image_panel)
        self.setObjectName("imageTopBar")
        # Style sheet while the bar is still empty (2026-11-11): set after the ribbon was added it re-styled every widget in it
        # (~150 ms at launch) for a rule that matches only the bar.
        self._refresh_bar_style()
        self._active_tool = active_tool
        self._chromatic = chromatic
        self._background = background

        # Image tools: a second front door onto the same `GeometryModule` / `ActiveToolModule` as the Transforms dock (see its docstring),
        # so the two cannot drift apart.
        self.transforms_section = TransformsSection(geometry, active_tool, self)
        image_tools_page = QWidget(self)
        image_tools_layout = QHBoxLayout(image_tools_page)
        image_tools_layout.setContentsMargins(0, 0, 0, 0)
        image_tools_layout.setSpacing(6)
        image_tools_layout.addWidget(self.transforms_section)
        image_tools_layout.addStretch(1)

        self.mask_tab = MaskTab(
            mask, geometry, corrections, dataset, mask_scope, mask_tint, image_panel, self,
            events=mask_pointers, scan=transient_scan, auto=mask_auto, export=mask_export,
            features=feature_map, status=status, visible_cubes=visible_cube_range,
        )

        self.chromatic_tab = ChromaticCorrectionTab(
            chromatic, chromatic_auto, dataset, geometry, resolve_reference_frame, image_aspect, self,
            initial_values=initial_chromatic_values,
            initial_show_landmarks=initial_chromatic_view[0],
            initial_all_wavelengths=initial_chromatic_view[1],
            is_spectral=None if frame_roles is None else frame_roles.is_spectral,
        )
        self.chromatic_tab.status_message.connect(status)  # a Run that cannot start says why (audit 2026-12-16 B1)
        self.background_tab = BackgroundTab(background, show_background=show_background, parent=self)
        self.position_group = PositionGroup(self)  # the position check's button, in the Corrections tab beside the chromatic groups
        self.position_group.status_message.connect(status)
        self.chromatic_tab.add_group(self.position_group)
        self.analysis_tab = AnalysisTab(self)
        self.analysis_tab.status_message.connect(status)
        self.export_tab = ExportTab(
            dataset, self, geometry=geometry, roi_toolbox=roi_toolbox, chromatic=chromatic,
            status=status, session_carry=session_carry, lazy_estimates=True,
            selection=selection, frame_roles=frame_roles,
        )
        # The Analysis and OME-Zarr tabs' "i" text is live (what the last scan did, chunk counts): re-read while the tab is open.
        self.analysis_tab.info_changed.connect(lambda: self._refresh_info_if_open(ANALYSIS_TAB))
        self.export_tab.info_changed.connect(lambda: self._refresh_info_if_open(EXPORT_TAB))

        self.roi_tab = RoiTab(roi_overlay, roi_scope, roi_toolbox, selection, self)
        self.roi_tab.status.connect(status)

        # The View controls mirror buttons of the tabs above, so they come after them.
        self.view_tab = ViewTab(
            geometry, highlight_tint, mask_tint, self.mask_tab.overlay_controls,
            self.chromatic_tab, self.background_tab, self.roi_tab, scale_bar_color,
            dataset, self.export_tab, image_panel,
        )
        self.view_ribbon = ViewRibbon(self.view_tab, image_panel)  # put beside the image by `build_side_rails`

        self.tool_ribbon = ImageToolRibbon(
            [
                ("Image tools", image_tools_page),
                (MASK_TAB, self.mask_tab),
                (ROI_TAB, self.roi_tab),
                (CORRECTIONS_TAB, self.chromatic_tab),
                (BACKGROUND_TAB, self.background_tab),
                (ANALYSIS_TAB, self.analysis_tab),
                (EXPORT_TAB, self.export_tab),
            ],
            self,
        )
        if initial_category:
            # A saved tab that no longer exists ("View", "Histogram"): `set_category` ignores an unknown name, so the first tab opens.
            self.tool_ribbon.set_category(initial_category)  # before any connect: restoring is not a user change
        self.tool_ribbon.category_changed.connect(lambda _label: self._show_current_tab())  # a tab scrolled half out of view comes into view
        self.tool_ribbon.category_changed.connect(lambda _label: self.refresh_tool_info(self._active_tool.active()))
        # Short tab label, full name in the tooltip; the tab is green while the correction is applied.
        self.tool_ribbon.set_tab_tooltip(CORRECTIONS_TAB, "Image corrections: chromatic (by wavelength) and position (by time)")
        chromatic.chromatic_model_changed.connect(self._show_corrections_applied)
        self._show_corrections_applied()
        background.background_model_changed.connect(self._show_background_applied)
        self._show_background_applied()

        # The ribbon rolls up on a double-click on the bar's empty space (`mouseDoubleClickEvent`), leaving a thin strip with a "..." handle,
        # like the slider ribbon. The drawer takes all the room the bar has: with a plain stretch after it the ribbon got only its natural width,
        # so a page whose minimum width is a little more than its natural one scrolled with half the bar empty.
        self.drawer = RibbonDrawer(self.tool_ribbon, "Show the tool ribbon.", self, handle_alignment=Qt.AlignmentFlag.AlignTop)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 6, 2)
        layout.setSpacing(6)
        layout.addWidget(self.drawer, 1)

        # The permanent "i" icon: hovering it shows the open tab's help, or the active tool's controls from `image_controls.py` (the single
        # source of truth, so it cannot drift from what is wired). A real `QToolButton`, the size and chrome of the bar's other icons; it does
        # nothing on click. A live in-progress status (the rotate tool's angle) goes to the status bar instead: nobody hovers it mid-gesture.
        self.tool_info = QToolButton(self)
        style_bar_icon_button(self.tool_info)
        self.refresh_tool_info(None)
        layout.addWidget(self.tool_info)
        self.drawer.expanded_changed.connect(self.tool_info.setVisible)  # rolled up: only the handle is left

    # -- tabs ------------------------------------------------------------------------------------

    def current_category(self) -> str:
        """The label of the open tab ("Image tools", "Mask", "ROIs", ...)."""
        return self.tool_ribbon.current_category()

    def show_tab(self, label: str) -> None:
        """Open the tab *label* (File > Export > Dataset as OME-Zarr... opens the OME-Zarr tab; Auto crop's menu leads to ROIs / Corrections)."""
        self.tool_ribbon.set_category(label)

    def _show_current_tab(self) -> None:
        """Scroll the tool ribbon (it scrolls when the panel is narrower than its row) so the chosen tab is fully visible."""
        self.drawer.ensure_visible(self.tool_ribbon.tab_button(self.tool_ribbon.current_category()))

    def _show_corrections_applied(self, *_args: object) -> None:
        """Green "Corrections" tab while a fitted correction is switched on, so it is visible even when another tab is open."""
        applied = bool(self._chromatic.settings().chromatic_correction_enabled) and self._chromatic.has_fitted_models
        self.tool_ribbon.set_tab_applied(CORRECTIONS_TAB, applied)

    def _show_background_applied(self, *_args: object) -> None:
        """Green "Background" tab while background removal is applied."""
        self.tool_ribbon.set_tab_applied(BACKGROUND_TAB, self._background.settings().flatten_background_enabled)

    # -- the "i" icon ----------------------------------------------------------------------------

    def refresh_tool_info(self, tool: ImageTool | None) -> None:
        """Point the "i" icon's tooltip at the open tab's help, or on the tool tabs ("Image tools", "ROIs") at *tool*'s canvas controls
        (with no tool: the plain-image controls). Rendered at twice `_ICON_SIZE` and shown at `_ICON_SIZE`, like the bar's other icons."""
        self.tool_info.setIcon(load_tabler_icon("info-circle", color=get_active_theme().text_muted, size=_ICON_SIZE * 2))
        self.tool_info.setToolTip(self._info_text(tool))

    def _info_text(self, tool: ImageTool | None) -> str:
        category = self.tool_ribbon.current_category() if hasattr(self, "tool_ribbon") else None
        if category == EXPORT_TAB:
            return self.export_tab.info_html()
        if category == ANALYSIS_TAB:
            return self.analysis_tab.info_html()
        return _TAB_INFO.get(category) or controls_text(tool)

    def _refresh_info_if_open(self, label: str) -> None:
        if hasattr(self, "tool_info") and self.tool_ribbon.current_category() == label:
            self.refresh_tool_info(self._active_tool.active())

    # -- look and gestures -----------------------------------------------------------------------

    def refresh_theme(self) -> None:
        """Re-style every part after a theme switch (icons baked into themed pixmaps, the tabs' own colours)."""
        theme = get_active_theme()
        self._refresh_bar_style()
        self.refresh_tool_info(self._active_tool.active())
        for part in (self.mask_tab, self.roi_tab, self.view_tab, self.view_ribbon, self.transforms_section, self.drawer,
                     self.analysis_tab, self.position_group, self.export_tab):
            part.refresh_theme()
        self.tool_ribbon.refresh_theme(theme)
        self.chromatic_tab.refresh_theme(theme)
        self.background_tab.refresh_theme(theme)

    def _refresh_bar_style(self) -> None:
        """No border: the bar sits flush against the canvas (maintainer, 2026-10-18). Kept as the theme-switch hook of the bar."""
        self.setStyleSheet("#imageTopBar { border: none; }")

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        """Buttons and fields take their own double-clicks; one that reaches the bar (or the ribbon, a group caption) landed on empty
        space: roll the ribbon up."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.drawer.set_expanded(False)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)
