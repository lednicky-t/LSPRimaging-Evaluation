# Movable scale bar and signal map legend (2026-12-21)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Maintainer: "make scale bar and color legend in the image area movable, so user can arrange them within picture for export", fixed to the nearest corner of the image, with a reset in the right-click menu; double-click on the scale bar switches the units; a length of its own (+/-, reset) that does not follow the zoom.

## What it does
- **Drag** the scale bar or the legend with the left button, whatever tool or tab is active. **Right-click > Reset position** (offered once it was moved).
- **Scale bar, double-click**: pixels <-> micrometers. Without a calibration the status bar says so. (This never existed in the rewrite: the units were only in the ribbon icon's right-click.)
- **Scale bar, right-click**: Length - / + (1, 2, 5, 10 ...), Automatic length, Show in pixels / micrometers, Colour, Reset position, Hide.
- A saved or copied figure shows them where they stand on screen.

## Decisions
- **"The image" is the part of it on screen.** Tied to the corner of the whole image, an object would leave the view (and the exported figure) on zooming in. Zoomed out it is the image's own corner. The same corner of the object is kept, at a distance in screen pixels, so it grows away from its corner.
- An object can be dropped beside the image, never outside the plot.
- **A fixed length is kept per unit** (px and um): a length set to 20 um is not converted into an odd number of pixels.
- Zooming in on a fixed length can make the bar wider than the plot; it is then cut off, not silently changed. + stops at the plot's width, - at 12 screen pixels.
- Place, length and colour are UI state, the same for every dataset (`image/scale_bar_place`, `image/scale_bar_length_px` / `_um`, `signal_map/legend_place`). Not undoable: there is a reset.

## Where
- `panels/image/movable_decoration.py`: `Anchor` geometry and `MovableDecoration`, the base of `ScaleBarItem` and `SignalMapLegendItem`. **A new object that should be movable is a subclass.** Its box is cached and changed only in `refresh_place()` (Qt has to be told first).
- `panels/image/scale_bar_actions.py`: menu, double-click, remembering. `DecorationOverlays.draw_scale_bar` keeps both in place on zoom, resize and a new image.
- Tests: `tests/integration/test_lspri_movable_decorations.py` (drag and double-click with real mouse events).

Unseen by eye.
