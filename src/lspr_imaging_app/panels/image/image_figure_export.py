"""The Image panel's figure export (2026-12-19, maintainer: "export image with overlays, same like plots, in PNG or SVG").

Screen purpose: save the Image plot as it is drawn now (the image, the ROI circles / rings / labels, the selection, the scale bar ...) as a PNG or a layered SVG.
Main user actions: right-click the image > **Export image with overlays...** (`interaction.py`, `roi_context_menu.py`) opens the same "Save figure" dialog as
every plot's export button (`plot_export_button.py`: PNG at twice the screen size, or SVG in named Inkscape layers; the folder and the file type of the last
figure are remembered).
Layout: none of its own. The export is a `PlotExportButton` that is never shown: it holds the dialog, the file writing and the remembered folder, and the
app gives it the same export context as the plots' buttons (`app_rewrite`), so there is one export path and one set of rules. The signal map's Export button draws
the same figure (`ImageFigure`) and adds the map's values as CSV.
Important states: no image on screen = no entry in the menu (the caller checks).
Error messages: the button's own (a failed export says why in a dialog and in the log).

**Why the overlay is drawn plainly** (`overlay_cache.OverlayLayers.drawn_plainly`): while the figure is made the ROI overlay is painted from its items, not
from a kept picture. A kept picture is in the screen view's device pixels, so a PNG at twice the size would place it wrongly and an SVG would hold it as a
bitmap instead of vector circles.

**SVG layers**: the image, the ROIs (sample circles, pixel maps, reference rings, links) and the selection each get a named layer; whatever else is drawn
(labels, scale bar, tints, tool marks) is named by kind (`svg_layers.generic_parts`).
"""

from __future__ import annotations

from collections.abc import Callable

import pyqtgraph as pg
from PyQt6.QtWidgets import QWidget

from ..plot_export_button import ExportData, PlotExportButton
from ..svg_layers import SvgPart
from .roi_overlay import RoiOverlay


def image_svg_parts(image_item: pg.ImageItem, overlay: RoiOverlay) -> list[SvgPart]:
    """The layer and name of every part of the Image plot that the panel knows by name, bottom to top."""
    return [
        SvgPart("Image", "Image", image_item),
        SvgPart("ROIs", "Sample ROIs", overlay.sample_circles),
        SvgPart("ROIs", "Sample ROIs (pixel maps)", overlay.mask_samples),
        SvgPart("ROIs", "Reference fill", overlay.reference_fill),
        SvgPart("ROIs", "Reference rings", overlay.reference_curve),
        SvgPart("ROIs", "Reference ROIs (pixel maps)", overlay.mask_borders),
        SvgPart("ROIs", "Links", overlay.link_curve),
        SvgPart("Selection", "Selected ROIs", overlay.selection_curve),
        SvgPart("Selection", "Selected pixel-map ROIs", overlay.mask_selection),
    ]


class ImageFigure:
    """How the Image plot becomes a figure: the plot, the names of its parts in an SVG, and the overlay drawn plainly. **Every export button of the Image plot is
    made here** (the right-click export, the signal map's Export), never as a bare `PlotExportButton`: the signal map's was, and its PNG had the ROIs shifted and
    at the wrong scale (2026-12-21)."""

    def __init__(self, plot: pg.PlotItem, image_item: pg.ImageItem, overlay: RoiOverlay) -> None:
        self._plot = plot
        self._image_item = image_item
        self._overlay = overlay

    def export_button(self, name: str, parent: QWidget, data: Callable[[], ExportData | None] | None = None) -> PlotExportButton:
        """An export button drawing this figure. ``name``: the start of the file name; ``data``: the table behind "Save data" (None: figures only). ``parent`` owns
        it (a parentless widget would flash a window)."""
        return PlotExportButton(
            name, lambda: self._plot, data, parent,
            svg_parts=lambda: image_svg_parts(self._image_item, self._overlay), figure_scope=self._overlay.layers.drawn_plainly,
        )
