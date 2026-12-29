"""Spectra plot widget - the pyqtgraph-facing half of the Spectra panel (sketch §10 "spectra/panel.py + plot.py").

Draws what it is handed and nothing else: per ROI the measured points (optionally with error bars), the fitted curve and the metric marker,
an optional draggable fit window and a cursor at the current wavelength (a dashed line and, on the x axis, the Wavelength slider's circle in
its colour; dragging the circle or the line, or clicking anywhere else in the plot, emits ``wavelength_dragged``). It computes nothing (no fit, no formula: ``analysis/scan_view.py`` did that on a worker thread) and
reads no module. A spectrum that is out of date is drawn dimmed, not hidden.

**x axis in nm or eV**: a double-click on the x axis label switches between wavelength (nm) and photon energy (eV = 1239.84198 / nm),
display only. Everything the panel hands over and gets back stays in nm (spectra, fit window, cursor, clicks); only what is drawn is converted.
``x_unit_changed`` tells the panel, which remembers the choice.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPen
from PyQt6.QtWidgets import QGraphicsItem, QGraphicsRectItem, QLabel, QVBoxLayout, QWidget

from lspr_ui import get_active_theme

from ...analysis.scan_view import RoiSpectrum
from ...analysis.voigt_fit import HC_EV_NM
from ..axis_cursor import AxisCursor
from ..image.mark_colors import wavelength_color
from ..plot_item_pool import PlotItemPool
from ..plot_style_objects import shared_brush, shared_pen
from ..svg_layers import SvgPart

Y_LABELS = {
    "absorbance": "Absorbance (A)",
    "ratio": "Sample / reference",
    "relative_change": "(Reference - sample) / reference",
    "mod_absorbance": "Modified absorbance (mA)",
}
X_UNITS = ("nm", "ev")
X_LABELS = {"nm": "Wavelength (nm)", "ev": "Photon energy (eV)"}
_LABEL_HIT_MARGIN = 4.0  # pixels around the x axis label that still count as a double-click on it
MAX_LEGEND_ROIS = 6
MERGE_ABOVE_ROIS = 50  # more ROIs than this: the screen draws one item per colour (`SpectraPlot._draw_merged`); never below MAX_LEGEND_ROIS
_DIM_ALPHA = 90
_WINDOW_BRUSH = (120, 160, 255, 40)
LINE_STYLES = ("solid", "dash", "dot", "dashdot")  # the styles of the line that joins the measured points (the View menu's picker)
_PEN_STYLES = {
    "solid": Qt.PenStyle.SolidLine, "dash": Qt.PenStyle.DashLine, "dot": Qt.PenStyle.DotLine, "dashdot": Qt.PenStyle.DashDotLine,
}
# A broken line is drawn 1 px wide with longer dashes and gaps than Qt's own styles (which, at one pixel, read as a faint grey line), in pixels
# on / off. Qt draws a 1 px line pixel by pixel and skips the gaps at no cost; a wider line goes through Qt's general stroker, which turns every
# dash into a small polygon and fills each one: 1,996 ROIs drawn dotted took ~1.6 s at 1.5 px and ~0.05 s at 1 px
# (`docs/spectra_broken_line_cost_2026-12-28.md`). `THICK_BROKEN_WIDTH` keeps the slower 1.5 px look for whoever asks for it (View menu).
THIN_DASH_PATTERNS: dict[str, list[float]] = {"dash": [6.0, 4.0], "dot": [2.0, 3.0], "dashdot": [6.0, 3.0, 2.0, 3.0]}
THICK_BROKEN_WIDTH = 1.5


def _line_pen(color: QColor, style: str, *, thick_broken: bool) -> QPen:
    """The pen of the line joining the measured points: solid 1 px, a broken style 1 px with `THIN_DASH_PATTERNS`, or (``thick_broken``) Qt's
    own broken style at `THICK_BROKEN_WIDTH` px."""
    if style == "solid":
        return pg.mkPen(color, width=1.0)
    if thick_broken:
        return pg.mkPen(color, width=THICK_BROKEN_WIDTH, style=_PEN_STYLES[style])
    pen = pg.mkPen(color, width=1.0)
    pen.setDashPattern(THIN_DASH_PATTERNS[style])  # in pen widths, which at 1 px are pixels; makes the style CustomDashLine
    return pen
FIT_WIDTH = 2.0  # px, the fitted curve while few ROIs are drawn
FIT_WIDE_MAX_ROIS = 10  # with more ROIs the fitted curves are 1 px antialiased: Qt paints only 1 px lines fast (2 px was ~10x slower for 160 ROIs)
DEFAULT_POINT_SIZE = 6
POINT_SIZE_RANGE = (2, 20)


def _fit_width(roi_count: int) -> float:
    return FIT_WIDTH if roi_count <= FIT_WIDE_MAX_ROIS else 1.0


class _ItemsUnder:
    """New items hung from ``container`` (`SpectraPlot.drawn_per_roi`): the ``take`` of `PlotItemPool` for items that live for one export,
    outside pyqtgraph's own lists of the plot (so they leave with their container, in one step)."""

    def __init__(self, container: QGraphicsItem) -> None:
        self._container = container

    def take(self, _kind: str, factory, *, z: float | None = None) -> pg.GraphicsObject:
        item = factory()
        if z is not None:
            item.setZValue(z)
        item.setParentItem(self._container)
        return item


def _end_to_end(curves: Sequence[tuple[np.ndarray, np.ndarray]]) -> tuple[np.ndarray, np.ndarray]:
    """x and y of several curves one after the other with a NaN between two: drawn with ``connect="finite"``, no line joins them."""
    gap = np.array([np.nan])
    xs: list[np.ndarray] = []
    ys: list[np.ndarray] = []
    for x, y in curves:
        if xs:
            xs.append(gap)
            ys.append(gap)
        xs.append(np.asarray(x, dtype=np.float64))
        ys.append(np.asarray(y, dtype=np.float64))
    return (np.concatenate(xs), np.concatenate(ys)) if xs else (np.empty(0), np.empty(0))


def _marker_pens(alphas: list[int]):
    """The white outline of the metric markers, faint where the ROI's spectrum is dimmed; one pen when they are all alike (the usual case). Shared pen objects
    (`plot_style_objects`): the marker item then finds its pictures again at the next redraw."""
    if len(set(alphas)) == 1:
        return shared_pen(255, 255, 255, alphas[0])
    return [shared_pen(255, 255, 255, alpha) for alpha in alphas]


class _NoLeftPanViewBox(pg.ViewBox):
    """Left-drag on empty plot does nothing (a left click sets the wavelength); right-drag zoom, middle-drag pan and the wheel still work."""

    def mouseDragEvent(self, ev, axis=None):
        if ev.button() == Qt.MouseButton.LeftButton:
            ev.ignore()
            return
        super().mouseDragEvent(ev, axis)


def visible_y_range(entries: Sequence[tuple[str, str, RoiSpectrum]], range_nm: tuple[float, float], *, error_bars: bool) -> tuple[float, float] | None:
    """The lowest and highest y drawn for wavelengths inside `range_nm`, over all `entries` (points with their error bars when those are drawn,
    and the fitted curves); None when nothing lies inside. Reads the same arrays `show_spectra` draws."""
    low_nm, high_nm = range_nm
    lows: list[float] = []
    highs: list[float] = []
    for _name, _color, spectrum in entries:
        parts = [(spectrum.wavelengths_nm, spectrum.values, spectrum.errors if error_bars else None)]
        if spectrum.fit_values is not None:
            parts.append((spectrum.fit_wavelengths_nm, spectrum.fit_values, None))
        for wavelengths, values, errors in parts:
            wavelengths, values = np.asarray(wavelengths, dtype=np.float64), np.asarray(values, dtype=np.float64)
            keep = (wavelengths >= low_nm) & (wavelengths <= high_nm) & np.isfinite(values)
            if not keep.any():
                continue
            spread = np.zeros(int(keep.sum())) if errors is None else np.where(np.isfinite(np.asarray(errors, dtype=np.float64)[keep]), np.asarray(errors, dtype=np.float64)[keep], 0.0)
            lows.append(float(np.min(values[keep] - spread)))
            highs.append(float(np.max(values[keep] + spread)))
    if not lows:
        return None
    low, high = min(lows), max(highs)
    return (low, high) if high > low else (low - 0.5, high + 0.5)


class SpectraPlot(QWidget):
    """One plot of several ROIs' spectra. ``fit_window_changed(low, high)`` is emitted when the user lets go of the dragged window."""

    fit_window_changed = pyqtSignal(float, float)
    wavelength_dragged = pyqtSignal(float)  # nm under the pointer while the cursor circle is dragged (the panel snaps it to a scanned wavelength)
    x_unit_changed = pyqtSignal(str)  # "nm" | "ev", after a double-click on the x axis label
    roi_clicked = pyqtSignal(int, bool)  # ROI id, additive (Ctrl / Shift): a click on that ROI's metric marker

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._widget = pg.PlotWidget(parent=self, viewBox=_NoLeftPanViewBox())
        self._widget.setMinimumHeight(100)
        self._item = self._widget.getPlotItem()
        self._item.showGrid(x=True, y=True, alpha=0.15)
        self._unit = "nm"
        self._item.setLabel("bottom", X_LABELS["nm"])
        self._item.getAxis("bottom").setToolTip("Double-click the label to switch between wavelength (nm) and photon energy (eV).")
        self._last_draw: tuple | None = None  # (entries, error_bars, dimmed) of the last show_spectra: drawn again on a unit switch
        self._window_nm: tuple[float, float] | None = None
        self._range_nm: tuple[float, float] | None = None  # the Range's wavelengths (the Image panel's Range): the view opens on them
        self._cursor_nm: float | None = None
        self._item.setLabel("left", Y_LABELS["absorbance"])
        self._legend: pg.LegendItem | None = None
        self._pool = PlotItemPool(self._item)
        self._merged = False  # the last draw put one item per colour (more than MERGE_ABOVE_ROIS ROIs), not one per ROI
        self._marker: pg.ScatterPlotItem | None = None  # the item with every metric marker, while one is drawn
        self._show_points, self._point_size = True, DEFAULT_POINT_SIZE
        self._show_lines, self._line_style, self._thick_broken = True, "solid", False
        self._window = pg.LinearRegionItem(values=(0.0, 1.0), brush=pg.mkBrush(*_WINDOW_BRUSH), pen=pg.mkPen(120, 160, 255, 160), movable=True)
        self._window.setZValue(-5)
        self._window.sigRegionChangeFinished.connect(self._on_window_finished)
        self._window_in_scene = False
        self._setting_window = False
        self._note = QLabel("", self._widget)  # why a ROI shows nothing: the status row is hidden, so the reason is written on the plot itself
        self._note.setWordWrap(True)
        self._note.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._note.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._note.hide()
        self._axis_cursor = AxisCursor(self._item, wavelength_color(), self)
        self._axis_cursor.dragged.connect(lambda x: self.wavelength_dragged.emit(self._to_nm(x)))
        self._item.scene().sigMouseClicked.connect(self._on_scene_clicked)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._widget)
        for name in ("bottom", "left"):  # kept as pictures by Qt: the moving wavelength cursor no longer repaints the axes' text
            self._item.getAxis(name).setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)
        self.refresh_theme()

    # -- theme -----------------------------------------------------------------------------------------------------------------

    def export_parts(self) -> list[SvgPart]:
        """What each drawn item is, for a layered SVG (`svg_layers.py`): per ROI its spectrum, error bars and fitted curve (inside
        `drawn_per_roi`, which the SVG export opens; per colour outside it above `MERGE_ABOVE_ROIS` ROIs); the metric markers, the fit window and
        the wavelength cursor. Axes and legend are named there."""
        parts = list(getattr(self, "_svg_parts", []))
        parts += [SvgPart("Cursor", "Wavelength cursor line", self._axis_cursor.line), SvgPart("Cursor", "Wavelength cursor handle", self._axis_cursor.handle)]
        if self._window_in_scene:
            parts.append(SvgPart("Fit window", "Fit window", self._window))
        return parts

    def plot_item(self) -> pg.PlotItem:
        """The pyqtgraph plot (for the export button: figures are drawn from it)."""
        return self._item

    def refresh_theme(self) -> None:
        """pyqtgraph draws its own canvas and ignores Qt stylesheets: called at construction and on every live theme switch."""
        theme = get_active_theme()
        self._widget.setBackground(theme.toolbar_bg)
        self._axis_cursor.set_color(wavelength_color())
        self._note.setStyleSheet(f"color: {theme.text_muted}; background: transparent;")
        for name in ("bottom", "left"):
            axis = self._item.getAxis(name)
            axis.setPen(pg.mkPen(theme.text_muted))
            axis.setTextPen(pg.mkPen(theme.text_muted))

    # -- drawing -----------------------------------------------------------------------------------------------------------------

    @property
    def _items(self) -> list[pg.GraphicsObject]:
        """The items drawn now: per ROI (per colour above `MERGE_ABOVE_ROIS` ROIs) the points (and line), the error bars and the fitted curve
        (each when drawn), then one item with every metric marker."""
        return self._pool.drawn

    # -- the x unit ------------------------------------------------------------------------------------------------------------------

    def x_unit(self) -> str:
        return self._unit

    def set_x_unit(self, unit: str) -> None:
        """Draw the x axis in ``unit`` ("nm" or "ev"; anything else is nm). Redraws what is shown; emits nothing."""
        unit = unit if unit in X_UNITS else "nm"
        if unit == self._unit:
            return
        self._unit = unit
        self._item.setLabel("bottom", X_LABELS[unit])
        if self._last_draw is not None:
            self.show_spectra(self._last_draw[0], error_bars=self._last_draw[1], dimmed=self._last_draw[2])
        self.set_fit_window(self._window_nm)
        self.set_current_wavelength(self._cursor_nm)

    def set_view_range_nm(self, bounds: tuple[float, float] | None) -> None:
        """Open the view on these wavelengths (the Image panel's Range; None = everything). Display only: nothing drawn or computed changes, and the
        mouse can zoom and pan on from there. The y axis then fits the points inside (what you cannot see should not squash what you can)."""
        self._range_nm = bounds
        self._autoscale()

    def _autoscale(self) -> None:
        """The full view, or the Range's wavelengths while one is set and something is drawn."""
        view_box = self._item.getViewBox()
        view_box.autoRange()
        if self._range_nm is None or self._last_draw is None:
            return
        edges = np.asarray(self._axis(np.asarray(self._range_nm, dtype=np.float64)), dtype=np.float64)
        if edges.shape != (2,) or not np.all(np.isfinite(edges)):  # a range ending at 0 nm has no photon energy
            return
        low, high = float(edges.min()), float(edges.max())
        view_box.setXRange(low, high, padding=0.02)
        entries, error_bars, _dimmed = self._last_draw
        inside = visible_y_range(entries, self._range_nm, error_bars=error_bars)
        if inside is not None:
            view_box.setYRange(*inside, padding=0.06)

    def _axis(self, wavelength_nm):
        """nm -> what the x axis shows (array in, array out)."""
        values = np.asarray(wavelength_nm, dtype=np.float64)
        if self._unit == "ev":
            with np.errstate(divide="ignore"):
                return HC_EV_NM / values
        return values

    def _to_nm(self, x: float) -> float:
        """What the x axis shows -> nm (the same formula: the conversion is its own inverse)."""
        return float(HC_EV_NM / x) if self._unit == "ev" and x != 0.0 else float(x)

    def _on_x_label(self, scene_pos) -> bool:
        label = self._item.getAxis("bottom").label
        rect = label.sceneBoundingRect().adjusted(-_LABEL_HIT_MARGIN, -_LABEL_HIT_MARGIN, _LABEL_HIT_MARGIN, _LABEL_HIT_MARGIN)
        return rect.contains(scene_pos)

    def toggle_x_unit(self) -> None:
        """nm <-> eV, as the double-click on the axis label does: redraw, show the whole range, tell the panel."""
        self.set_x_unit("ev" if self._unit == "nm" else "nm")
        self._autoscale()
        self.x_unit_changed.emit(self._unit)

    # -- drawing (continued) -------------------------------------------------------------------------------------------------------

    def set_note(self, text: str) -> None:
        """A few lines of grey text in the top left of the plot (empty: none). Used to say why a ROI has no spectrum."""
        self._note.setText(text)
        self._place_note()

    def note(self) -> str:
        return self._note.text()

    def _place_note(self) -> None:
        if not self._note.text():
            self._note.hide()
            return
        self._note.setFixedWidth(max(80, self._widget.width() - 90))
        self._note.adjustSize()
        self._note.move(76, 14)  # right of the left axis, below the top edge
        self._note.show()
        self._note.raise_()

    def resizeEvent(self, event) -> None:  # (Qt name)
        super().resizeEvent(event)
        self._place_note()

    def clear(self) -> None:
        self._last_draw = None
        self.set_note("")
        self._pool.clear()
        if self._legend is not None:
            self._legend.clear()

    def set_formula(self, formula_key: str) -> None:
        self._item.setLabel("left", Y_LABELS.get(formula_key, formula_key))

    def set_display(self, *, points: bool, point_size: int, lines: bool, line_style: str, thick_broken: bool = False) -> None:
        """How the measured points are drawn at the next ``show_spectra``: the dots (and their size in px) and the line that joins them (and its style, one of ``LINE_STYLES``;
        a broken style is 1 px unless ``thick_broken``, see `_line_pen`). Display only; the fitted curve, the metric marker and the error bars are not affected. Nothing is
        redrawn here."""
        self._show_points = bool(points)
        self._point_size = int(min(max(point_size, POINT_SIZE_RANGE[0]), POINT_SIZE_RANGE[1]))
        self._show_lines = bool(lines)
        self._line_style = line_style if line_style in _PEN_STYLES else "solid"
        self._thick_broken = bool(thick_broken)

    def show_spectra(
        self, entries: Sequence[tuple[str, str, RoiSpectrum]], *, error_bars: bool, dimmed: Collection[int] = frozenset()
    ) -> None:
        """``entries``: (legend name, colour hex, spectrum) per ROI. ``dimmed``: the ROI ids whose results are out of date (drawn faint, still
        readable). The view then fits what is drawn.

        The items are reused between redraws (`PlotItemPool`): creating and adding ~4 items per ROI took ~2 s on the GUI thread for 160 ROIs
        (``docs/spectra_sensorgram_draw_cost_2026-11-02.md``). With more than `MERGE_ABOVE_ROIS` ROIs the screen draws one item per colour
        instead (`_draw_merged`); an export draws one item per ROI again (`drawn_per_roi`)."""
        self._last_draw = (entries, error_bars, dimmed)
        self._draw(merged=len(entries) > MERGE_ABOVE_ROIS)
        self._autoscale()

    @contextmanager
    def drawn_per_roi(self) -> Iterator[None]:
        """Around an SVG export (`PlotExportButton` ``svg_scope``): inside it every ROI is drawn by its own items, so the layered SVG holds
        one named object per ROI (in the shared "Spectra" / "Fits" / "Error bars" layers); afterwards the screen's drawing comes back. The
        view is not touched: the figure shows what the screen showed. The per-ROI items exist only inside: they hang from one container item,
        taken out of the plot in one step at the end (one by one, pyqtgraph took ~15 s for 2,000 ROIs, and hidden items left in the plot slow
        every zoom). Making them takes ~5 s for 2,000 ROIs. A PNG or a copy draws what the screen draws."""
        if not self._merged or self._last_draw is None:
            yield
            return
        entries, error_bars, dimmed = self._last_draw
        screen_items = [item for item in self._pool.drawn if item is not self._marker]  # the per-colour items (the markers stay as they are)
        screen_parts = self._svg_parts
        container = QGraphicsRectItem()  # draws nothing itself; stacked where the per-colour items are
        container.setFlag(QGraphicsItem.GraphicsItemFlag.ItemHasNoContents, True)
        container.setParentItem(self._item.getViewBox().childGroup)
        if screen_items:
            container.stackBefore(screen_items[0])
        try:
            for item in screen_items:
                item.setVisible(False)
            self._svg_parts = []
            self._draw_per_roi(entries, error_bars, dimmed, _fit_width(len(entries)), [], _ItemsUnder(container))
            self._svg_parts += [part for part in screen_parts if part.layer == "Metric markers"]
            yield
        finally:
            scene = container.scene()
            if scene is not None:
                scene.removeItem(container)
            for item in screen_items:
                item.setVisible(True)
            self._svg_parts = screen_parts

    def _draw(self, *, merged: bool) -> None:
        """Draw `_last_draw` (one item per ROI, or per colour when `merged`) without touching the view."""
        assert self._last_draw is not None
        entries, error_bars, dimmed = self._last_draw
        self._merged = merged
        self._svg_parts: list[SvgPart] = []  # names for a layered SVG export (svg_layers.py)
        pool = self._pool
        pool.begin()
        if self._legend is not None:
            self._legend.clear()
        fit_width = _fit_width(len(entries))
        markers: list[tuple[float, float, object, int, int]] = []  # (x, y, brush, alpha, ROI id)
        if merged:
            self._draw_merged(entries, error_bars, dimmed, fit_width, markers)
        else:
            self._draw_per_roi(entries, error_bars, dimmed, fit_width, markers, pool)
        self._marker = None
        if markers:  # one item for every ROI's marker, on top (one item per ROI cost ~0.4 ms each in pyqtgraph's bookkeeping)
            marker = self._marker = pool.take("marker", self._new_marker_item, z=1.0)
            self._svg_parts.append(SvgPart("Metric markers", "Markers", marker))
            marker.setData(
                [m[0] for m in markers], [m[1] for m in markers], symbol="d", size=11, brush=[m[2] for m in markers],
                pen=_marker_pens([m[3] for m in markers]), data=[m[4] for m in markers],  # each point remembers its ROI: a click selects it
            )
        pool.end()

    def _draw_per_roi(self, entries, error_bars: bool, dimmed: Collection[int], fit_width: float, markers: list, pool) -> None:
        """Per ROI: the points (and the line joining them), the error bars and the fitted curve, each its own item taken from ``pool`` (the
        plot's `PlotItemPool`, or `_ItemsUnder` for an export), with a legend up to `MAX_LEGEND_ROIS` ROIs."""
        if len(entries) <= MAX_LEGEND_ROIS and self._legend is None:
            self._legend = self._item.addLegend(offset=(8, 8))
        for name, color_hex, spectrum in entries:
            if spectrum.values.size == 0:
                continue
            alpha = _DIM_ALPHA if spectrum.roi_id in dimmed else 255
            color = QColor(color_hex)
            color.setAlpha(alpha)
            line = QColor(color)
            line.setAlpha(min(alpha, 150))
            legend_name = name if len(entries) <= MAX_LEGEND_ROIS else None
            data_drawn = self._show_points or self._show_lines  # with both off the legend entry belongs to the fitted curve (below)
            pen = _line_pen(line, self._line_style, thick_broken=self._thick_broken) if self._show_lines else pg.mkPen(None)
            points = pool.take("points", pg.PlotDataItem)
            points.setData(
                self._axis(spectrum.wavelengths_nm), spectrum.values, pen=pen,
                symbol="o" if self._show_points else None, symbolSize=self._point_size, symbolBrush=shared_brush(color), symbolPen=shared_pen(None),
                name=legend_name if data_drawn else None,
            )
            self._svg_parts.append(SvgPart("Spectra", name, points))
            if legend_name is not None and data_drawn:
                self._legend.addItem(points, legend_name)
            if error_bars:
                errors = np.where(np.isfinite(spectrum.errors), spectrum.errors, 0.0)
                bars = pool.take("bars", lambda: pg.ErrorBarItem(x=np.empty(0), y=np.empty(0), beam=0.0))
                self._svg_parts.append(SvgPart("Error bars", name, bars))
                bars.setData(x=self._axis(spectrum.wavelengths_nm), y=spectrum.values, height=2.0 * errors, beam=0.0, pen=pg.mkPen(color, width=1))
            if spectrum.fit_values is not None:
                fit = pool.take("fit", pg.PlotCurveItem)
                self._svg_parts.append(SvgPart("Fits", name, fit))
                fit.setData(
                    self._axis(spectrum.fit_wavelengths_nm), spectrum.fit_values, pen=pg.mkPen(color, width=fit_width), antialias=fit_width <= 1.0,
                    name=None if data_drawn else legend_name,
                )
                if legend_name is not None and not data_drawn:
                    self._legend.addItem(fit, legend_name)
            if spectrum.metric_wavelength_nm is not None and spectrum.metric_value is not None:
                markers.append((float(self._axis(spectrum.metric_wavelength_nm)), spectrum.metric_value, shared_brush(color), alpha, int(spectrum.roi_id)))

    def _draw_merged(self, entries, error_bars: bool, dimmed: Collection[int], fit_width: float, markers: list) -> None:
        """One item per colour (and dimming) for the points and lines, one for the error bars and one for the fitted curves, instead of one per
        ROI: 2,000 ROIs took ~12 s on the GUI thread to show the first time and ~2.5 s per redraw, ~0.55 s and ~0.33 s this way
        (`docs/spectra_merged_drawing_2026-12-27.md`). Every ROI keeps its colour, points and curve; the ROIs of one colour are put end to end
        with a NaN between two, and ``connect="finite"`` leaves the gap undrawn (as it does at a missing value inside one spectrum, which is
        what pyqtgraph's own "auto" does for a single ROI). What differs from `_draw_per_roi`: where lines cross, the order is by colour, not
        by ROI. No legend (it is shown up to `MAX_LEGEND_ROIS` ROIs only)."""
        pool = self._pool
        groups: dict[tuple[str, int], list[RoiSpectrum]] = {}  # (colour, alpha) -> its ROIs, in the order given
        brushes: dict[tuple[str, int], object] = {}  # one brush per colour: the marker item then styles its points by colour, not by ROI
        for _name, color_hex, spectrum in entries:
            if spectrum.values.size == 0:
                continue
            alpha = _DIM_ALPHA if spectrum.roi_id in dimmed else 255
            groups.setdefault((color_hex, alpha), []).append(spectrum)
            if spectrum.metric_wavelength_nm is not None and spectrum.metric_value is not None:
                brush = brushes.get((color_hex, alpha))
                if brush is None:
                    color = QColor(color_hex)
                    color.setAlpha(alpha)
                    brush = brushes[(color_hex, alpha)] = shared_brush(color)
                markers.append((float(self._axis(spectrum.metric_wavelength_nm)), spectrum.metric_value, brush, alpha, int(spectrum.roi_id)))
        for (color_hex, alpha), spectra in groups.items():
            color = QColor(color_hex)
            color.setAlpha(alpha)
            line = QColor(color)
            line.setAlpha(min(alpha, 150))
            name = f"{len(spectra)} ROIs in {color_hex}" + (" (out of date)" if alpha != 255 else "")
            if self._show_points or self._show_lines:
                x, y = _end_to_end([(s.wavelengths_nm, s.values) for s in spectra])
                pen = _line_pen(line, self._line_style, thick_broken=self._thick_broken) if self._show_lines else pg.mkPen(None)
                points = pool.take("points of a colour", pg.PlotDataItem)
                points.setData(
                    self._axis(x), y, connect="finite", pen=pen, symbol="o" if self._show_points else None, symbolSize=self._point_size,
                    symbolBrush=shared_brush(color), symbolPen=shared_pen(None),
                )
                self._svg_parts.append(SvgPart("Spectra", name, points))
            if error_bars:
                x = np.concatenate([np.asarray(s.wavelengths_nm, dtype=np.float64) for s in spectra])
                y = np.concatenate([np.asarray(s.values, dtype=np.float64) for s in spectra])
                errors = np.concatenate([np.asarray(s.errors, dtype=np.float64) for s in spectra])
                bars = pool.take("error bars of a colour", lambda: pg.ErrorBarItem(x=np.empty(0), y=np.empty(0), beam=0.0))
                bars.setData(x=self._axis(x), y=y, height=2.0 * np.where(np.isfinite(errors), errors, 0.0), beam=0.0, pen=pg.mkPen(color, width=1))
                self._svg_parts.append(SvgPart("Error bars", name, bars))
            fitted = [(s.fit_wavelengths_nm, s.fit_values) for s in spectra if s.fit_values is not None]
            if fitted:
                x, y = _end_to_end(fitted)
                fit = pool.take("fits of a colour", pg.PlotCurveItem)
                fit.setData(self._axis(x), y, connect="finite", pen=pg.mkPen(color, width=fit_width), antialias=fit_width <= 1.0)
                self._svg_parts.append(SvgPart("Fits", name, fit))

    def _new_marker_item(self) -> pg.ScatterPlotItem:
        """The one item that draws every metric marker; made once (the pool reuses it), so the click is connected once."""
        item = pg.ScatterPlotItem()
        item.sigClicked.connect(self._on_marker_clicked)
        return item

    def _on_marker_clicked(self, _item, points, event) -> None:
        """A click on a metric marker names its ROI (``roi_clicked``; ``additive`` = Ctrl or Shift held). Only the marker on top when several
        overlap. The event is accepted by the marker, so the click does not also move the wavelength cursor."""
        if not points:
            return
        roi_id = points[-1].data()
        if roi_id is None:
            return
        additive = bool(event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier))
        self.roi_clicked.emit(int(roi_id), additive)

    # -- the cursor and the fit window ---------------------------------------------------------------------------------------------------------

    def set_current_wavelength(self, wavelength_nm: float | None) -> None:
        """The dashed line and the slider-style circle at the wavelength shown on the Image panel (None hides them)."""
        self._cursor_nm = wavelength_nm
        self._axis_cursor.set_x(None if wavelength_nm is None else float(self._axis(wavelength_nm)))

    def set_fit_window(self, window: tuple[float, float] | None) -> None:
        """Show the window (low, high) in nm, or hide it (None). Setting it here never emits ``fit_window_changed``."""
        self._window_nm = None if window is None else (float(window[0]), float(window[1]))
        if window is None:
            if self._window_in_scene:
                self._item.removeItem(self._window)
                self._window_in_scene = False
            return
        if not self._window_in_scene:
            self._item.addItem(self._window, ignoreBounds=True)
            self._window_in_scene = True
        self._setting_window = True
        try:
            low, high = sorted(float(v) for v in self._axis(np.asarray(window, dtype=np.float64)))  # in eV the order turns round
            self._window.setRegion((low, high))
        finally:
            self._setting_window = False

    def fit_window(self) -> tuple[float, float] | None:
        """The window as shown, in nm (low, high)."""
        if not self._window_in_scene:
            return None
        low, high = sorted(self._to_nm(float(v)) for v in self._window.getRegion())
        return low, high

    def x_range(self) -> tuple[float, float]:
        """The visible x range, in nm (low, high)."""
        low, high = sorted(self._to_nm(float(v)) for v in self._item.getViewBox().viewRange()[0])
        return low, high

    def _on_scene_clicked(self, event) -> None:
        """A plain left click on the plot area puts the cursor there; a double-click on the x axis label switches nm / eV. Clicks another item
        handled (the fit window, the cursor) are not ours."""
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if event.double():
            if self._on_x_label(event.scenePos()):
                self.toggle_x_unit()
            return
        if event.isAccepted():
            return
        view_box = self._item.getViewBox()
        if view_box.sceneBoundingRect().contains(event.scenePos()):
            self.wavelength_dragged.emit(self._to_nm(float(view_box.mapSceneToView(event.scenePos()).x())))

    def _on_window_finished(self) -> None:
        if self._setting_window:
            return
        low, high = self.fit_window()
        self._window_nm = (low, high)
        self.fit_window_changed.emit(low, high)
