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

**Image frame only** (2026-12-22, maintainer: "add option to export only frame area"; decided: the whole image at every zoom, a remembered switch in the export
menus): `frame_area` shows the whole image for the time of the drawing (the view range set to the image's rectangle, nothing repainted on screen, the range put
back after), places the scale bar and the legend inside the image (`movable_decoration.MovableDecoration.set_frame_only`) and gives the image's rectangle in
scene coordinates; the figure keeps only that rectangle (no axes, no empty space beside the image). The PNG is `FIGURE_SCALE` times the image's size on
screen at that moment, like the whole-plot figure. One setting for every export button of the Image plot (`set_frame_only`), remembered
(`IMAGE_EXPORT_FRAME_ONLY`); the right-click menus show it too.

**SVG layers**: the image, the ROIs (sample circles, pixel maps, reference rings, links) and the selection each get a named layer; whatever else is drawn
(labels, scale bar, tints, tool marks) is named by kind (`svg_layers.generic_parts`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager

import pyqtgraph as pg
from PyQt6 import sip
from PyQt6.QtCore import QRectF
from PyQt6.QtWidgets import QWidget

from ...storage.ui_state_keys import IMAGE_EXPORT_FRAME_ONLY, read
from ..plot_export_button import ExportData, PlotExportButton
from ..svg_layers import SvgPart
from ..ui_state import UiStateStore
from .movable_decoration import MovableDecoration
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

    def __init__(self, plot: pg.PlotItem, image_item: pg.ImageItem, overlay: RoiOverlay, decorations: Sequence[MovableDecoration] = ()) -> None:
        """``decorations``: the objects placed on the plot (scale bar, signal map legend), moved inside the image for a frame export."""
        self._plot = plot
        self._image_item = image_item
        self._overlay = overlay
        self._decorations = tuple(decorations)
        self._buttons: list[PlotExportButton] = []
        self._frame_only = False
        self._store: UiStateStore | None = None

    # -- the "Image frame only" setting -----------------------------------------------------------------------------------------

    def frame_only(self) -> bool:
        return self._frame_only

    def set_frame_only(self, on: bool) -> None:
        """Every export button of the Image plot draws the image frame only (``on``) or the whole plot; remembered."""
        self._frame_only = bool(on)
        self._buttons = [b for b in self._buttons if not sip.isdeleted(b)]  # (a button Qt has deleted with its parent)
        for button in self._buttons:
            button.set_frame_only(self._frame_only)
        if self._store is not None:
            self._store.set(IMAGE_EXPORT_FRAME_ONLY.key, self._frame_only)

    def bind_ui_state(self, store: UiStateStore) -> None:
        self.set_frame_only(read(store, IMAGE_EXPORT_FRAME_ONLY) is True)
        self._store = store

    @contextmanager
    def frame_area(self) -> Iterator[QRectF]:
        """The whole image shown for the time of a drawing (module docstring); gives the image's rectangle in scene coordinates. Raises ``ValueError``
        without an image."""
        image = self._image_item.boundingRect()
        if self._image_item.image is None or image.isEmpty():
            raise ValueError("There is no image to export.")
        vb = self._plot.vb
        x_range, y_range = (list(r) for r in vb.viewRange())
        auto = list(vb.state["autoRange"])
        for item in self._decorations:
            item.set_frame_only(True)
        try:
            vb.setRange(rect=self._image_item.mapRectToView(image), padding=0.0)
            vb.prepareForPaint()  # the new range now (pyqtgraph applies it at the next paint): the image's place and the scale bar follow it
            for item in self._decorations:
                item.refresh_place()  # placed in the image where it is now
            yield self._image_item.sceneBoundingRect().intersected(vb.sceneBoundingRect())
        finally:
            for item in self._decorations:
                item.set_frame_only(False)
            vb.setRange(xRange=x_range, yRange=y_range, padding=0.0)
            if any(auto):
                vb.enableAutoRange(x=auto[0], y=auto[1])
            vb.prepareForPaint()
            for item in self._decorations:
                item.refresh_place()

    def export_button(self, name: str, parent: QWidget, data: Callable[[], ExportData | None] | None = None) -> PlotExportButton:
        """An export button drawing this figure. ``name``: the start of the file name; ``data``: the table behind "Save data" (None: figures only). ``parent`` owns
        it (a parentless widget would flash a window)."""
        button = PlotExportButton(
            name, lambda: self._plot, data, parent,
            svg_parts=lambda: image_svg_parts(self._image_item, self._overlay), figure_scope=self._overlay.layers.drawn_plainly, frame_area=self.frame_area,
        )
        button.set_frame_only(self._frame_only)
        button.frame_only_toggled.connect(self.set_frame_only)
        self._buttons.append(button)
        return button
