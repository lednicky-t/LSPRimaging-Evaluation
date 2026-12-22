# Export image with overlays (2026-12-19)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Maintainer request: the Image canvas's right-click menu gets an entry that exports the image with its overlays as PNG or SVG, "same like plots".

## What it does
Right-click on the image > **Export image with overlays...** opens the same *Save figure* dialog as every plot's export button (`panels/plot_export_button.py`): PNG at twice the screen size, or SVG in named Inkscape layers; folder and file type of the last figure are remembered and shared with the plots.

- Offered in: the ROIs tab's menu (last entry), and the plain / Mask / selection-tool menus (`interaction._context_menu`, before Exit tool). Not in Crop / Rotate / Measure menus (their overlays are tool aids).
- Needs an image on screen and the pointer over it; otherwise left out.
- Behaviour change: a right-click on the image with no tool armed, on any tab, now opens a menu (it holds at least this entry). Before, it opened only over a selection / mask pixel / on the Mask tab / on the ROIs tab.

## How
- `panels/image/image_figure_export.py`: a never-shown `PlotExportButton("image", ...)` owned by the panel (`ImagePanel.image_export`), so there is one export path. `app_rewrite` gives it the export context with the other buttons.
- SVG layers: Image, ROIs (sample circles, pixel maps, reference rings, links), Selection; everything else by kind (`svg_layers.generic_parts`).
- **ROI overlay drawn plainly** (`overlay_cache.OverlayLayers.drawn_plainly`, via `PlotExportButton(figure_scope=...)`): the layer cache keeps a picture in the screen view's device pixels; in a 2x PNG it lands wrongly and in an SVG it would be a bitmap. Pinned by `tests/integration/test_lspri_image_figure_export.py` (export through the scope == painting without the cache; without the scope it differs).

## One figure for every export of the Image plot (2026-12-21)
Maintainer: the signal map's Export gave ROIs shifted and at another scale than on screen. Its button was a bare `PlotExportButton` without `figure_scope`, so the 2x PNG got the overlay's kept 1x screen picture (and an SVG a bitmap, without named layers). `ImageFigure` now holds the plot, the SVG parts and the scope, and `ImageFigure.export_button(name, parent, data)` makes every export button of this plot: the right-click export and the signal map's (which adds its CSV). A test refuses a bare `PlotExportButton(...)` in `panels/image/` or `app_rewrite.py`.

## Not done / open
- The PNG is 2x the *screen* size of the view (like the plots), not the image's native pixels.
- Hover aids (cursor crosshair, hover text) that are on screen at the time are exported too ("as drawn").
- Export runs on the GUI thread, like the plots; the layered SVG renders each part once (the Image plot has ~10 items), not per ROI. Not timed on a 1,000-ROI dataset.
- Unseen by eye.
