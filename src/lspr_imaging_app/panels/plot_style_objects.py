"""One pen / brush object per look, for the pens and brushes of pyqtgraph point items. Display only.

**Why.** A `pg.ScatterPlotItem` (also the points of a `pg.PlotDataItem`) keeps the picture of each marker it draws in a store keyed on an id that pyqtgraph stamps on the pen and
brush *objects* (`SymbolAtlas._keys`), not on what they look like. Our plots keep their items between redraws and hand them the look again at every redraw; with a new
`pg.mkPen(...)` / `pg.mkBrush(...)` (or ``None``, which pyqtgraph turns into a new "no pen" object) each time, every item drew its marker again and kept one more picture per
redraw, copying its growing store, until pyqtgraph empties it past 1,000 pictures per item. The same object for the same look finds its picture.

**Use.** For the ``pen`` / ``brush`` of a point item (``symbolPen`` / ``symbolBrush`` of a `PlotDataItem`), call `shared_pen` / `shared_brush` with the arguments of
`pg.mkPen` / `pg.mkBrush`. **Never change a returned object** (``setWidth``, ``setStyle``, ...): it is shared by every item drawn with that look; make a pen of your own for that.
Line pens need none of this (a curve keeps no pictures).

docs/plot_window_line_width_cost_2026-12-28.md (measured: LbL window, Sensorgram, Spectra).
"""

from __future__ import annotations

import pyqtgraph as pg
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QBrush, QPen

MAX_KEPT = 4096  # pens and brushes kept; past it the store starts again (each look then costs its picture once more)

_kept: dict[tuple, QPen | QBrush] = {}


def shared_pen(*args, **kwargs) -> QPen:
    """`pg.mkPen(*args, **kwargs)`, as the one object kept for that look."""
    pen = pg.mkPen(*args, **kwargs)
    key = (
        "pen", pen.color().rgba(), pen.widthF(), pen.style(), tuple(pen.dashPattern()) if pen.style() == Qt.PenStyle.CustomDashLine else (), pen.capStyle(),
        pen.joinStyle(), pen.isCosmetic(), pen.brush().style(),
    )
    return _keep(key, pen)


def shared_brush(*args, **kwargs) -> QBrush:
    """`pg.mkBrush(*args, **kwargs)`, as the one object kept for that look."""
    brush = pg.mkBrush(*args, **kwargs)
    return _keep(("brush", brush.color().rgba(), brush.style()), brush)


def _keep(key: tuple, style: QPen | QBrush):
    if len(_kept) >= MAX_KEPT:
        _kept.clear()
    return _kept.setdefault(key, style)
