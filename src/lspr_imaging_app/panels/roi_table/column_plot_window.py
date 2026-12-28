"""The column plot: a floating window that graphs the columns selected in the ROI / Groups table, as points / lines or as a histogram.

Screen purpose: look at any column of the table across the ROIs (or groups) without exporting it: which ROIs stand out, how a quantity is spread.

Main user actions: click column headers in the table (the window follows); pick Type, Rows and Colour (the Plot menu); click a point or bar to select its ROIs (the image and
the table follow); set axes (with the histogram's bins) / guides per panel; save the figure or the numbers.

Layout (one row of icon menus)::

    [Plot: type, rows, colour]  |  [Points & lines] [Uncertainty] [Legend]  |  [Shift (nm) v] [Axes] [Guides] [save]
    +----------------------------------------------------------------------------------------+
    |   points over the rows in table order, or a histogram of the values                    |   one panel per quantity (columns of one
    |   (histogram: a line of n / mean / median / SD above the plot)                         |   quantity share it; never two y axes)
    +----------------------------------------------------------------------------------------+
    |   Size (px) ...                                                                        |
    +----------------------------------------------------------------------------------------+
    status: how many rows, values missing (blank in the table), out of date                    [Calculate]

Axes, Guides and save act on one panel. With several panels the pick button in front of them names it (pick there, or click in a plot); with one it is not shown.

Important states: no column selected, or no ROI selected with Rows = Selected (a sentence in the middle says what to do); numbers missing or out of date (left out / drawn
hollow, counted, "Calculate" offered); more than `MAX_COLUMNS` columns (the first ones, said).

Display only: the numbers are collected by `column_plot_data.py`; the owner (`column_plot_link.py`) hands them over (`set_table`) and acts on `rows_clicked` /
`calculate_requested`. Points & lines, Legend and Uncertainty are the shared menus of `plot_look.py` with this window's own values; axis and guide options are the session's
(`PlotAxesModule`, per panel through its axis titles). The histogram's bins are a row of the panel's Axes menu, one value per quantity, remembered by the app (UI state, not the session).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QByteArray, QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QSpinBox, QSplitter, QStackedWidget, QToolButton, QVBoxLayout, QWidget

from lspr_ui import get_active_theme

from ...analysis.export_tables import Table
from ...selection.plot_axes_module import PLOT_COLUMNS, PlotAxesModule
from ...selection.plot_line_order_module import PlotLineOrderModule
from ..plot_export_button import ExportData, PlotExportButton
from ..sensorgram.axis_apply import AxisStyler
from ..sensorgram.axis_controls import AxisControls
from ..sensorgram.draw_order import roughness
from ..sensorgram.broken_axis import BrokenAxisItem
from ..sensorgram.bulk_plot import _separator
from ..sensorgram.group_menu import GroupMenuButton, segment_stylesheet, segmented_buttons
from ..sensorgram.guide_controls import GuideControls
from ..sensorgram.guide_items import GuideGestures, GuideLines, GuideViewBox
from ..sensorgram.plot_look import WINDOW_LOOK_DEFAULTS, PlotLookControls, PlotLookKeys, UncertaintyControls, UncertaintyKeys, press, pressed, tabler
from ..sensorgram.plot_window_draw import LegendEntry, add_band, legend_name, make_legend, ordered_entries, rows_of, segment_mode, stack_lines, style_legend
from ..sensorgram.view_settings import UNCERTAINTY_BAND, SensorgramViewSettings, UncertaintyLook
from ..super_highlight import SUPER_HIGHLIGHT_COLOR
from ..ui_state import UiStateStore
from .column_plot_data import (
    AUTO_BINS,
    COLOUR_COLUMNS,
    COLOUR_GROUPS,
    COLOUR_MODES,
    ERROR_NONE,
    MAX_COLUMNS,
    ROW_MODES,
    ROWS_ALL,
    ROWS_GROUPS,
    ROWS_SELECTED,
    SYMBOLS,
    PlotTable,
    Series,
    bin_edges,
    bin_index,
    column_color,
    series_of,
    summary,
)

TYPE_POINTS, TYPE_HISTOGRAM = "points", "histogram"
TYPES = (TYPE_POINTS, TYPE_HISTOGRAM)
KEY_PREFIX = "roi_table/column_plot"
GEOMETRY_KEY = f"{KEY_PREFIX}_geometry"
TYPE_KEY = f"{KEY_PREFIX}_type"
ROWS_KEY = f"{KEY_PREFIX}_rows"
COLOUR_KEY = f"{KEY_PREFIX}_colour"
BINS_KEY = f"{KEY_PREFIX}_bins"
MAX_BINS = 200
BINS_TIP = (
    "Number of histogram bins of this quantity. Auto: the Freedman-Diaconis rule (from the spread of the middle half of the values), 5 to 60 bins. "
    "Each quantity keeps its own number; Reset to default puts it back to auto."
)
PLOT_MENU_TIP = "What to plot: points or histogram, which rows, how they are coloured."
PICK_TIP = "The plot that Axes, Guides and export act on. Pick it here, or click in a plot."
HINT_NO_COLUMN = "Click a column header in the ROI / Groups table to plot it. Ctrl or Shift selects several."
HINT_NO_SELECTION = "Select ROIs in the table or on the image, or switch Rows to All."

_TYPE_LABELS = {TYPE_POINTS: "Points", TYPE_HISTOGRAM: "Histogram"}
_TYPE_ICONS = {TYPE_POINTS: "chart-line", TYPE_HISTOGRAM: "chart-histogram"}
_TYPE_TIPS = {
    TYPE_POINTS: "Points: one point per ROI (or group), in the order the table lists them; sort the table to sort the plot. Points and lines: the Points & lines menu.",
    TYPE_HISTOGRAM: "Histogram: how often each value occurs among the ROIs (or groups) shown.",
}
_ROW_LABELS = {ROWS_SELECTED: "Selected", ROWS_ALL: "All", ROWS_GROUPS: "Groups"}
_ROW_TIPS = {
    ROWS_SELECTED: "Rows: the ROIs selected in the table or on the image.",
    ROWS_ALL: "Rows: all ROIs; the selected ones are ringed in yellow.",
    ROWS_GROUPS: "Rows: one per ROI group, with the numbers of the table's group rows.",
}
_COLOUR_LABELS = {COLOUR_GROUPS: "Groups", COLOUR_COLUMNS: "Columns"}
_COLOUR_TIPS = {
    COLOUR_GROUPS: "Colour by group (a ROI in no group: its own colour). The point shape tells the columns apart.",
    COLOUR_COLUMNS: "Colour by column (a step column keeps its colour on the Sensorgram's plan bar).",
}
# The pictures of the Plot menu's other options, beside their words: Selected / All / Groups wear the app's own selecting, ROI-array and group icons, Columns the table columns'.
_ROW_ICONS = {ROWS_SELECTED: "select-all-area", ROWS_ALL: "grid-dots", ROWS_GROUPS: "group-rois"}
_COLOUR_ICONS = {COLOUR_GROUPS: "group-rois", COLOUR_COLUMNS: "layout-columns"}
_OPTION_ICON_PX = 18
_HISTOGRAM_PATTERNS = (
    Qt.BrushStyle.SolidPattern, Qt.BrushStyle.BDiagPattern, Qt.BrushStyle.FDiagPattern, Qt.BrushStyle.DiagCrossPattern, Qt.BrushStyle.Dense4Pattern,
    Qt.BrushStyle.HorPattern, Qt.BrushStyle.VerPattern, Qt.BrushStyle.CrossPattern, Qt.BrushStyle.Dense5Pattern, Qt.BrushStyle.Dense6Pattern,
    Qt.BrushStyle.Dense3Pattern, Qt.BrushStyle.Dense2Pattern,
)
_OVERLAY_Z = 1.0e6  # the selection outline of the histogram lies over every bar
_RING_Z = -1.0  # the selection ring lies behind its point (it is larger, so it shows round it)
_TICK_NAME_CHARS = 16


@dataclass(frozen=True)
class _Point:
    """What a drawn point carries: its hover text and the ROIs a click on it selects."""

    tip: str
    members: tuple[int, ...]


@dataclass(frozen=True)
class _Bar:
    """One drawn bar: its rectangle (data coordinates) and the ROIs counted in it."""

    x0: float
    x1: float
    y0: float
    y1: float
    members: tuple[int, ...]


class _RowAxis(BrokenAxisItem):
    """The bottom axis: with row names set, a tick at row position n (1, 2, ...) reads the n-th row's name (its ROI number or group name) and other ticks read nothing;
    without (the histogram) it is an ordinary number axis."""

    def __init__(self) -> None:
        super().__init__("bottom")
        self._names: tuple[str, ...] = ()

    def set_names(self, names: Sequence[str]) -> None:
        short = tuple(n if len(n) <= _TICK_NAME_CHARS else n[: _TICK_NAME_CHARS - 1] + "…" for n in names)
        if short != self._names:
            self._names = short
            self.picture = None
            self.update()

    def tickStrings(self, values, scale, spacing):
        if not self._names:
            return super().tickStrings(values, scale, spacing)
        out = []
        for value in values:
            place = round(float(value))
            out.append(self._names[place - 1] if abs(value - place) < 1e-6 and 1 <= place <= len(self._names) else "")
        return out


class _Panel(QWidget):
    """One quantity: its own plot, axis and guide options, legend and export."""

    clicked = pyqtSignal(object, bool)  # (ROI ids, toggle)

    def __init__(self, window: ColumnPlotWindow, plot_axes: PlotAxesModule | None, quantity: str) -> None:
        super().__init__(window)
        self._window = window
        self.quantity = quantity
        self.entries: list[LegendEntry] = []
        self.bars: list[_Bar] = []
        self._labels = ("", "")
        self._drawing = False
        self._positions: list[int] = []  # the columns of the table drawn here
        self._table: PlotTable | None = None
        self._series: list[Series] = []
        self._shape: tuple = ()  # what the places on the axes stand for; another shape ranges the plot again
        self.axis = _RowAxis()
        self.plot = pg.PlotWidget(parent=self, viewBox=GuideViewBox(), axisItems={"bottom": self.axis})
        self.plot.showGrid(x=True, y=True, alpha=0.15)
        item = self.plot.getPlotItem()
        self.styler = AxisStyler(item)
        self.bins_field = QSpinBox(self)
        self.bins_field.setObjectName("column_plot_bins")
        self.bins_field.setRange(AUTO_BINS, MAX_BINS)
        self.bins_field.setSpecialValueText("auto")
        self.bins_field.setKeyboardTracking(False)
        self.bins_field.setToolTip(BINS_TIP)
        self.bins_field.setValue(window.bins(quantity))
        self.axes = AxisControls(
            self, plot_axes, PLOT_COLUMNS, lambda: self._labels, self._visible_range, object_prefix="column_plot_axes", x_rows=(("Bins", self.bins_field),)
        )
        self._bins_shown = True
        self.guides = GuideControls(self, self.axes.module, PLOT_COLUMNS, lambda: self._labels, object_prefix="column_plot_guides", view_middle=lambda: self.guide_lines.view_middle())
        self.guide_lines = GuideLines(item)
        self.guide_lines.label_moved.connect(self.guides.move_label)
        self.guide_lines.moved.connect(self.guides.move_guide)
        self._gestures = GuideGestures(item, self.guide_lines, self.guides, window.say)
        self.legend = make_legend(item)
        self.title = QLabel("", self)
        self.title.setWordWrap(True)
        self.export_button = PlotExportButton("table_columns", lambda: self.plot.getPlotItem(), self.export_data, self)
        self.tools = QWidget(window)  # this panel's own icons: the window shows them in its one row of controls while this panel is the picked one
        tools = QHBoxLayout(self.tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(6)
        for button in (self.axes.menu, self.guides.menu, self.export_button):
            tools.addWidget(button)
        self.tools.setVisible(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.title)
        layout.addWidget(self.plot, 1)
        self.setMinimumHeight(150)
        self.axes.axes_changed.connect(self._axes_changed)
        self.axes.was_reset.connect(lambda: self.bins_field.setValue(AUTO_BINS))
        self.bins_field.valueChanged.connect(lambda value: window.set_bins(self.quantity, value))
        self.plot.scene().sigMouseClicked.connect(self._scene_clicked)
        self.plot.scene().sigMouseClicked.connect(lambda _event: window.pick_panel(self.quantity))

    def _visible_range(self) -> tuple[tuple[float, float], tuple[float, float]]:
        (x_low, x_high), (y_low, y_high) = self.plot.getPlotItem().getViewBox().viewRange()
        return (float(x_low), float(x_high)), (float(y_low), float(y_high))

    def _axes_changed(self) -> None:
        new = self.axes.axes()
        old = self.styler.axes()
        only_guides, redraw_needed = old.only_guides_differ(new), old.needs_redraw(new)
        self.styler.set_axes(new)
        if only_guides:
            self.guide_lines.set_guides(new.y.guides, new.y.guide_decimals)
        elif redraw_needed and not self._drawing and self._table is not None:
            self.draw(self.quantity, self._table, self._positions)

    # -- drawing --------------------------------------------------------------------------------------------------------------------

    def draw(self, quantity: str, table: PlotTable, positions: Sequence[int]) -> None:
        window = self._window
        view, unc = window.look.settings(), window.uncertainty.settings()
        histogram = window.plot_type() == TYPE_HISTOGRAM
        self.quantity, self._table, self._positions = quantity, table, list(positions)
        item = self.plot.getPlotItem()
        shape = (histogram, window.bins(quantity) if histogram else 0, tuple(row.members for row in table.rows), tuple(table.columns[p].key for p in positions))
        if shape != self._shape:  # other rows or columns: a zoom made for the old ones could hide them all
            self._shape = shape
            item.enableAutoRange()
        self.styler.release_unpinned()
        item.clear()
        self.legend.clear()
        style_legend(self.legend, view)
        self.bars = []
        noun = "groups" if table.mode == ROWS_GROUPS else "ROIs"
        if histogram:
            item.setLabel("bottom", quantity)
            item.setLabel("left", f"Number of {noun}")
            self.axis.set_names(())
        else:
            item.setLabel("bottom", f"{'Groups' if noun == 'groups' else 'ROIs'} in table order")
            item.setLabel("left", quantity)
            self.axis.set_names([row.tick for row in table.rows])
        self._drawing, self._labels = True, (self.axis.labelText, item.getAxis("left").labelText)
        self.axes.labels_changed()
        self.guides.labels_changed()
        self._drawing = False
        split = table.mode != ROWS_GROUPS or histogram
        self._series = series_of(table, positions, window.colour_mode(), split_groups=split)
        groups: dict[int, list] = {}
        entries: list[LegendEntry] = []
        samples: dict[int, tuple[str, str]] = {}  # entry index -> (colour, point shape) of its legend sample
        if histogram:
            self._draw_histogram(item, table, view, entries, groups, samples)
        else:
            self._draw_points(item, table, view, unc, entries, groups, samples)
        self.entries = entries
        ordered = ordered_entries(entries, view, step_known=False)
        self.legend.add_entries([(_sample(*samples[e.index], view.line_width), e.text) for e in ordered])
        stack_lines(groups, entries, view, window.look.manual_order(), step_known=False)
        self.title.setText(self._title_text(table, positions) if histogram else "")  # the points plot names its quantity on its y axis
        self.title.setVisible(histogram)
        self._show_bins(histogram)
        self.guide_lines.set_guides(self.axes.axes().y.guides, self.axes.axes().y.guide_decimals)
        self.styler.pin_ranges(autoscale_first=True)

    def _show_bins(self, shown: bool) -> None:
        if shown != self._bins_shown:
            self._bins_shown = shown
            self.axes.menu.set_row_visible(self.bins_field, shown)
            self.axes.menu.relayout()

    def _title_text(self, table: PlotTable, positions: Sequence[int]) -> str:
        parts = []
        for position in positions:
            column = table.columns[position]
            n, mean, median, sd = summary(column.y)
            parts.append(f"{column.title}: n {n}" + (f", mean {mean:.4g}, median {median:.4g}" if n else "") + (f", SD {sd:.3g}" if n > 1 else ""))
        return "   |   ".join(parts)

    def _legend_entry(self, series: Series, view: SensorgramViewSettings, values: np.ndarray, index: int) -> LegendEntry:
        finite = values[np.isfinite(values)]
        with_count = f"{series.label} (n={series.count})"
        return LegendEntry(
            index, series.label, legend_name(with_count, series.label, view), series.color or get_active_theme().text_muted, view.line_width,
            mean=float(finite.mean()) if finite.size else math.nan, key=series.key, rough=roughness(finite),
        )

    def _draw_points(
        self, item: pg.PlotItem, table: PlotTable, view: SensorgramViewSettings, unc: UncertaintyLook, entries: list[LegendEntry], groups: dict[int, list], samples: dict
    ) -> None:
        theme = get_active_theme()
        for series in self._series:
            column = table.columns[series.column]
            x = np.array(series.rows, dtype=np.float64) + 1.0
            y = column.y[list(series.rows)]
            finite = np.isfinite(y)
            line = series.color or theme.text_muted
            symbol = SYMBOLS[series.column % len(SYMBOLS)]
            first = len(item.items)
            if view.show_lines and int(finite.sum()) > 1:
                pen = pg.mkPen(line, width=view.line_width)
                curve = pg.PlotCurveItem(x, y, pen=pen, antialias=True, connect="finite")
                curve.setSegmentedLineMode(segment_mode(pen))  # a wide line in segments: faster to draw
                item.addItem(curve)
            errors = column.uncertainty(unc.kind)
            if unc.show and errors is not None:
                e = np.nan_to_num(errors[list(series.rows)][finite], nan=0.0, posinf=0.0, neginf=0.0)
                if unc.style == UNCERTAINTY_BAND:
                    add_band(item, x[finite], y[finite] - e, y[finite] + e, line)
                else:
                    item.addItem(pg.ErrorBarItem(x=x[finite], y=y[finite], height=2 * e, beam=0.0, pen=pg.mkPen(line, width=1.0)))
            spots, ringed = [], []
            for place, i in enumerate(series.rows):
                if not finite[place]:
                    continue
                row = table.rows[i]
                tip = f"{row.label}\n{column.title}: {y[place]:.4g}"
                if errors is not None and math.isfinite(errors[i]):
                    tip += f" ± {errors[i]:.3g}" + (f" ({unc.kind.upper()})" if column.error == "spread" else " (u)")
                if not column.current[i]:
                    tip += "\nout of date"
                colour = series.point_colors[place]
                spot = {
                    "pos": (float(x[place]), float(y[place])), "pen": pg.mkPen(colour, width=1.6),
                    "brush": pg.mkBrush(colour) if column.current[i] else pg.mkBrush(None), "data": _Point(tip, row.members),
                }
                spots.append(spot)
                if row.selected and table.mode != ROWS_SELECTED:
                    ringed.append(spot)
            if view.show_points and spots:
                scatter = pg.ScatterPlotItem(size=view.point_size, symbol=symbol, hoverable=True, tip=lambda x, y, data: data.tip)
                scatter.addPoints(spots)
                scatter.sigClicked.connect(self._points_clicked)
                item.addItem(scatter)
            index = len(entries)
            entries.append(self._legend_entry(series, view, y, index))
            samples[index] = (line, symbol)
            groups[index] = list(item.items[first:])
            if ringed:  # (after the series' items were noted: the draw order must not lift the ring over its point)
                ring = pg.ScatterPlotItem(size=view.point_size + 7, symbol="o", pen=pg.mkPen(SUPER_HIGHLIGHT_COLOR, width=2.0), brush=pg.mkBrush(None))
                ring.addPoints([{"pos": s["pos"], "data": s["data"]} for s in ringed])
                ring.setZValue(_RING_Z)
                ring.sigClicked.connect(self._points_clicked)
                item.addItem(ring)

    def _draw_histogram(
        self, item: pg.PlotItem, table: PlotTable, view: SensorgramViewSettings, entries: list[LegendEntry], groups: dict[int, list], samples: dict
    ) -> None:
        """Bars of one column stack by group; the bars of several columns lie over each other, translucent and with a fill pattern each."""
        window = self._window
        values = np.concatenate([table.columns[p].y for p in self._positions]) if self._positions else np.empty(0)
        edges = bin_edges(values, window.bins(self.quantity))
        if edges is None:
            return
        bins = len(edges) - 1
        several = len(self._positions) > 1
        base = {p: np.zeros(bins) for p in self._positions}
        chosen = {p: np.zeros(bins) for p in self._positions}
        for series in self._series:
            column = table.columns[series.column]
            y = column.y[list(series.rows)]
            index = bin_index(y, edges)
            counts = np.bincount(index[index >= 0], minlength=bins).astype(np.float64)
            colour = series.color or column_color(column, series.column)
            fill = pg.mkColor(colour)
            fill.setAlpha(150 if several else 220)
            brush = pg.mkBrush(fill)
            brush.setStyle(_HISTOGRAM_PATTERNS[self._positions.index(series.column) % len(_HISTOGRAM_PATTERNS)])
            filled = np.flatnonzero(counts)
            y0 = base[series.column]
            bar = pg.BarGraphItem(x0=edges[:-1][filled], x1=edges[1:][filled], y0=y0[filled], height=counts[filled], brush=brush, pen=pg.mkPen(colour, width=1.0))
            first = len(item.items)
            item.addItem(bar)
            for b in filled:
                inside = [series.rows[k] for k in np.flatnonzero(index == b)]
                members = tuple(sorted({m for i in inside for m in table.rows[i].members}))
                self.bars.append(_Bar(float(edges[b]), float(edges[b + 1]), float(y0[b]), float(y0[b] + counts[b]), members))
                chosen[series.column][b] += sum(1 for i in inside if table.rows[i].selected)
            base[series.column] = y0 + counts
            i = len(entries)
            entries.append(self._legend_entry(series, view, y, i))
            samples[i] = (colour, "s")
            groups[i] = list(item.items[first:])
        if table.mode != ROWS_SELECTED:
            for position in self._positions:
                filled = np.flatnonzero(chosen[position])
                if filled.size:
                    outline = pg.BarGraphItem(
                        x0=edges[:-1][filled], x1=edges[1:][filled], y0=0.0, height=chosen[position][filled], brush=pg.mkBrush(None), pen=pg.mkPen(SUPER_HIGHLIGHT_COLOR, width=2.0)
                    )
                    outline.setZValue(_OVERLAY_Z)
                    item.addItem(outline)

    # -- clicks ---------------------------------------------------------------------------------------------------------------------

    def _points_clicked(self, _scatter, points, event) -> None:
        if len(points):
            event.accept()
            self.clicked.emit(points[0].data().members, bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))

    def members_at(self, x: float, y: float) -> tuple[int, ...]:
        """The ROIs of every bar that covers the data point (x, y) (bars of several columns lie over each other)."""
        return tuple(sorted({m for bar in self.bars if bar.x0 <= x <= bar.x1 and bar.y0 <= y <= bar.y1 for m in bar.members}))

    def _scene_clicked(self, event) -> None:
        if not self.bars or event.isAccepted() or event.button() != Qt.MouseButton.LeftButton:
            return
        view_box = self.plot.getPlotItem().getViewBox()
        if not view_box.sceneBoundingRect().contains(event.scenePos()):
            return
        place = view_box.mapSceneToView(event.scenePos())
        members = self.members_at(float(place.x()), float(place.y()))
        if members:
            event.accept()
            self.clicked.emit(members, bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))

    # -- export ---------------------------------------------------------------------------------------------------------------------

    def export_data(self) -> ExportData | None:
        table = self._table
        if table is None or not self._positions or not table.rows:
            raise ValueError("Nothing to export: the plot is empty.")
        kind = "group" if table.mode == ROWS_GROUPS else "roi"
        unc = self._window.uncertainty.settings().kind
        header = ["row", "name", "group", "roi_ids"]
        columns = [table.columns[p] for p in self._positions]
        for column in columns:
            header.append(column.export_label)
            if column.error != ERROR_NONE:
                header.append(f"{column.export_label} {unc if column.error == 'spread' else 'u'}")
            header.append(f"{column.export_label} up_to_date")
        rows = []
        for i, row in enumerate(table.rows):
            cells: list[object] = [kind, row.label, row.group_name, " ".join(str(m) for m in row.members)]
            for column in columns:
                cells.append(float(column.y[i]))
                if column.error != ERROR_NONE:
                    cells.append(float(column.uncertainty(unc)[i]))
                cells.append("" if not math.isfinite(column.y[i]) else ("yes" if column.current[i] else "no"))
            rows.append(tuple(cells))
        tables = {"column_values": Table(tuple(header), tuple(rows))}
        histogram = self._window.plot_type() == TYPE_HISTOGRAM
        if histogram:
            edges = bin_edges(np.concatenate([c.y for c in columns]), self._window.bins(self.quantity))
            if edges is not None:
                bins = []
                for series in self._series:
                    index = bin_index(table.columns[series.column].y[list(series.rows)], edges)
                    counts = np.bincount(index[index >= 0], minlength=len(edges) - 1)
                    bins.extend((series.key, float(edges[b]), float(edges[b + 1]), int(n)) for b, n in enumerate(counts))
                tables["histogram_bins"] = Table(("series", "bin_low", "bin_high", "count"), tuple(bins))
        info = {"quantity": self.quantity, "type": self._window.plot_type(), "rows_shown": table.mode, "colour": self._window.colour_mode(), "uncertainty": unc}
        return ExportData(tables, info)

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        self.plot.setBackground(theme.toolbar_bg)
        item = self.plot.getPlotItem()
        for name in ("bottom", "left"):
            axis = item.getAxis(name)
            axis.setPen(pg.mkPen(theme.text_muted))
            axis.setTextPen(pg.mkPen(theme.text_muted))
        self.axis.set_background(pg.mkColor(theme.toolbar_bg))
        self.export_button.refresh_theme()
        self.guide_lines.refresh_theme()
        self.guides.refresh_theme()
        self.axes.refresh_theme()


def _sample(color: str, symbol: str, width: float) -> pg.PlotDataItem:
    """A legend sample showing the series' colour and point shape (a curve of its own, not an item of the plot)."""
    return pg.PlotDataItem(pen=pg.mkPen(color, width=width), symbol=symbol, symbolBrush=pg.mkBrush(color), symbolPen=pg.mkPen(color), symbolSize=9)


class ColumnPlotWindow(QWidget):
    """The floating column plot; see the module docstring."""

    rows_clicked = pyqtSignal(object, bool)  # (ROI ids, Ctrl held)
    calculate_requested = pyqtSignal()
    rows_mode_changed = pyqtSignal()  # other rows are wanted: the owner collects the numbers again
    shown = pyqtSignal()
    closed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None, line_order: PlotLineOrderModule | None = None, plot_axes: PlotAxesModule | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Table columns")
        self.resize(760, 480)
        self.look = PlotLookControls(self, PlotLookKeys.with_prefix(f"{KEY_PREFIX}_look"), WINDOW_LOOK_DEFAULTS, object_prefix="column_plot", joined=False)
        self.uncertainty = UncertaintyControls(self, UncertaintyKeys.with_prefix(f"{KEY_PREFIX}_look"), object_prefix="column_plot")
        self.look.show_cursor.setEnabled(False)
        self.look.show_cursor.setToolTip("This plot has no step cursor.")
        self._plot_axes = plot_axes if plot_axes is not None else PlotAxesModule()
        self._store: UiStateStore | None = None
        self._export_context: tuple = ()
        self._table = PlotTable(ROWS_SELECTED, (), ())
        self._has_columns = False
        self._panels: dict[str, _Panel] = {}
        self._bins: dict[str, int] = {}  # quantity -> histogram bins typed for it (not listed: auto)
        self._shown_panels: list[_Panel] = []
        self._picked = ""  # the quantity whose panel Axes / Guides / export act on
        self.look.attach_line_order(line_order, PLOT_COLUMNS, "Table columns", lambda: rows_of(self._all_entries()))

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)
        bar = QHBoxLayout()
        bar.setSpacing(6)
        type_holder, self._type_group, self._type_buttons = segmented_buttons(self, TYPES, _TYPE_LABELS, _TYPE_TIPS, "column_plot_type")
        rows_holder, self._rows_group, self._row_buttons = segmented_buttons(self, ROW_MODES, _ROW_LABELS, _ROW_TIPS, "column_plot_rows")
        colour_holder, self._colour_group, self._colour_buttons = segmented_buttons(self, COLOUR_MODES, _COLOUR_LABELS, _COLOUR_TIPS, "column_plot_colour")
        self.plot_menu = GroupMenuButton(
            lambda color: tabler(_TYPE_ICONS[self.plot_type()])(color), PLOT_MENU_TIP, (("Type", type_holder), ("Rows", rows_holder), ("Colour", colour_holder)), self
        )
        self.plot_menu.setObjectName("column_plot_menu")
        bar.addWidget(self.plot_menu)
        bar.addWidget(_separator(self))
        for menu in (self.look.lines_menu, self.uncertainty.menu, self.look.legend_menu):
            bar.addWidget(menu)
        bar.addWidget(_separator(self))
        self.pick_button = QToolButton(self)
        self.pick_button.setObjectName("column_plot_pick")
        self.pick_button.setToolTip(PICK_TIP)
        self.pick_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.pick_button.setMenu(QMenu(self.pick_button))
        self.pick_button.setVisible(False)
        bar.addWidget(self.pick_button)
        self._tools_bar = QHBoxLayout()  # every panel's own icons; the picked panel's are the visible ones
        self._tools_bar.setContentsMargins(0, 0, 0, 0)
        bar.addLayout(self._tools_bar)
        bar.addStretch(1)
        outer.addLayout(bar)

        self._stack = QStackedWidget(self)
        self.hint = QLabel(HINT_NO_COLUMN, self._stack)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setWordWrap(True)
        self._splitter = QSplitter(Qt.Orientation.Vertical, self._stack)
        self._splitter.setChildrenCollapsible(False)
        self._stack.addWidget(self.hint)
        self._stack.addWidget(self._splitter)
        outer.addWidget(self._stack, 1)

        bottom = QHBoxLayout()
        self.status = QLabel("", self)
        self.status.setWordWrap(True)
        self.calculate_button = QPushButton("Calculate", self)
        self.calculate_button.setToolTip("Step numbers of these rows are missing or out of date: calculate them, as the table's refresh button does.")
        self.calculate_button.setVisible(False)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.calculate_button)
        outer.addLayout(bottom)

        self.calculate_button.clicked.connect(lambda _checked=False: self.calculate_requested.emit())
        self._type_group.buttonClicked.connect(lambda _b: self._option_picked(TYPE_KEY, self.plot_type()))
        self._colour_group.buttonClicked.connect(lambda _b: self._option_picked(COLOUR_KEY, self.colour_mode()))
        self._rows_group.buttonClicked.connect(lambda _b: self._rows_picked())
        self.look.settings_changed.connect(self.redraw)
        self.uncertainty.settings_changed.connect(self.redraw)
        self._sync_options()
        self.refresh_theme()

    # -- options --------------------------------------------------------------------------------------------------------------------

    def plot_type(self) -> str:
        return pressed(self._type_buttons) or TYPE_POINTS

    def rows_mode(self) -> str:
        return pressed(self._row_buttons) or ROWS_SELECTED

    def colour_mode(self) -> str:
        return pressed(self._colour_buttons) or COLOUR_GROUPS

    def bins(self, quantity: str) -> int:
        """The histogram bins of a quantity (`AUTO_BINS`: auto)."""
        return self._bins.get(quantity, AUTO_BINS)

    def set_bins(self, quantity: str, bins: int) -> None:
        if bins == self.bins(quantity):
            return
        if bins == AUTO_BINS:
            self._bins.pop(quantity, None)
        else:
            self._bins[quantity] = bins
        self._remember(BINS_KEY, dict(self._bins))  # a copy: the store compares with what it holds
        self.redraw()

    def _remember(self, key: str, value: object) -> None:
        if self._store is not None:
            self._store.set(key, value)

    def _option_picked(self, key: str, value: str) -> None:
        self._remember(key, value)
        self._sync_options()
        self.redraw()

    def _rows_picked(self) -> None:
        self._remember(ROWS_KEY, self.rows_mode())
        self._sync_options()
        self.rows_mode_changed.emit()

    def _sync_options(self) -> None:
        """The Plot menu's icon and tool tip say what is picked; the menus of the other type are not shown (they would do nothing)."""
        histogram = self.plot_type() == TYPE_HISTOGRAM
        self.look.lines_menu.setVisible(not histogram)
        self.uncertainty.menu.setVisible(not histogram)
        self.plot_menu.refresh_theme()
        self.plot_menu.setToolTip(
            f"{PLOT_MENU_TIP}\nNow: {_TYPE_LABELS[self.plot_type()]} · rows: {_ROW_LABELS[self.rows_mode()]} · colour: {_COLOUR_LABELS[self.colour_mode()]}"
        )

    # -- what it shows --------------------------------------------------------------------------------------------------------------

    def set_export_context(self, *context: object) -> None:
        """What every panel's export button is given (`PlotExportButton.set_context`): panels made later get it too."""
        self._export_context = context
        for panel in self._panels.values():
            panel.export_button.set_context(*context)

    def set_table(self, table: PlotTable, *, has_columns: bool) -> None:
        """New numbers. `has_columns`: columns are selected in the table (also ones that hold nothing to plot)."""
        self._table, self._has_columns = table, has_columns
        self.redraw()

    def table(self) -> PlotTable:
        return self._table

    def panels(self) -> list[_Panel]:
        """The panels drawn now, top to bottom."""
        return list(self._shown_panels)

    def say(self, text: str) -> None:
        self.status.setText(text)

    def _all_entries(self) -> list[LegendEntry]:
        seen: dict[str, LegendEntry] = {}
        for panel in self._shown_panels:
            for entry in panel.entries:
                seen.setdefault(entry.key, entry)
        return [LegendEntry(i, e.name, e.text, e.color, e.width, key=e.key) for i, e in enumerate(seen.values())]

    def _empty_hint(self) -> str:
        table = self._table
        if not self._has_columns:
            return HINT_NO_COLUMN
        if not table.columns:
            return " ".join(table.notes) or HINT_NO_COLUMN
        if table.mode == ROWS_SELECTED:
            return HINT_NO_SELECTION
        return " ".join(table.notes) or "There are no ROIs."

    def redraw(self) -> None:
        table = self._table
        positions = list(range(len(table.columns)))[:MAX_COLUMNS]
        wanted: dict[str, list[int]] = {}
        if table.rows:
            for position in positions:
                wanted.setdefault(table.columns[position].quantity, []).append(position)
        self._shown_panels = []
        for place, quantity in enumerate(wanted):
            panel = self._panels.get(quantity)
            if panel is None:
                panel = self._panels[quantity] = _Panel(self, self._plot_axes, quantity)
                panel.clicked.connect(self.rows_clicked)
                self._tools_bar.addWidget(panel.tools)
                panel.refresh_theme()
                if self._export_context:
                    panel.export_button.set_context(*self._export_context)
            if self._splitter.indexOf(panel) != place:
                self._splitter.insertWidget(place, panel)
            self._shown_panels.append(panel)
        for panel in self._panels.values():
            panel.setVisible(panel in self._shown_panels)
        for panel, (quantity, columns) in zip(self._shown_panels, wanted.items()):
            panel.draw(quantity, table, columns)
        self._sync_pick()
        self.look.lines_changed()
        needs_step = self.look.settings().legend_order().needs_step()
        self.look.set_order_note("This plot has no step cursor: order by the mean value instead." if needs_step else "")
        if self._shown_panels:
            self._stack.setCurrentWidget(self._splitter)
        else:
            self.hint.setText(self._empty_hint())
            self._stack.setCurrentWidget(self.hint)
        self.calculate_button.setVisible(table.needs_calculation())
        self.status.setText(self._status_text(positions))

    # -- the panel the row's Axes / Guides / export act on ----------------------------------------------------------------------------

    def picked_panel(self) -> _Panel | None:
        return next((panel for panel in self._shown_panels if panel.quantity == self._picked), None)

    def pick_panel(self, quantity: str) -> None:
        if quantity != self._picked and any(panel.quantity == quantity for panel in self._shown_panels):
            self._picked = quantity
            self._sync_pick()

    def _sync_pick(self) -> None:
        """Show the picked panel's icons (a picked quantity that is not drawn: the first panel); the pick button only where there is a choice."""
        if self._shown_panels and self.picked_panel() is None:
            self._picked = self._shown_panels[0].quantity
        picked = self.picked_panel()
        for panel in self._panels.values():
            panel.tools.setVisible(panel is picked)
        menu = self.pick_button.menu()
        menu.clear()
        for panel in self._shown_panels:
            action = menu.addAction(panel.quantity.replace("&", "&&"))
            action.setCheckable(True)
            action.setChecked(panel is picked)
            action.triggered.connect(lambda _checked=False, quantity=panel.quantity: self.pick_panel(quantity))
        self.pick_button.setText("" if picked is None else f"{picked.quantity} ▾".replace("&", "&&"))
        self.pick_button.setVisible(len(self._shown_panels) > 1)

    def _status_text(self, positions: Sequence[int]) -> str:
        table = self._table
        if not self._shown_panels:
            return ""
        noun = "group" if table.mode == ROWS_GROUPS else "ROI"
        n = len(table.rows)
        parts = [f"{n} {noun}{'' if n == 1 else 's'}"]
        missing = sum(table.columns[p].missing() for p in positions)
        if missing:
            parts.append(f"{missing} value{'' if missing == 1 else 's'} missing (blank in the table), left out")
        stale = sum(int(np.count_nonzero(~table.columns[p].current & np.isfinite(table.columns[p].y))) for p in positions)
        if stale:
            how = "included" if self.plot_type() == TYPE_HISTOGRAM else "drawn hollow"
            parts.append(f"{stale} out of date, {how}")
        text = " · ".join(parts) + "."
        if len(table.columns) > MAX_COLUMNS:
            text += f" Showing the first {MAX_COLUMNS} of {len(table.columns)} selected columns."
        if table.notes:
            text += " " + " ".join(table.notes)
        return text

    # -- window ---------------------------------------------------------------------------------------------------------------------

    def refresh_theme(self) -> None:
        self.look.refresh_theme()
        self.uncertainty.refresh_theme()
        self.plot_menu.refresh_theme()
        sheet = segment_stylesheet()
        self.pick_button.setStyleSheet(sheet + " QToolButton::menu-indicator { image: none; width: 0px; }")
        for buttons, icons in ((self._type_buttons, _TYPE_ICONS), (self._row_buttons, _ROW_ICONS), (self._colour_buttons, _COLOUR_ICONS)):
            for key, button in buttons.items():
                button.setStyleSheet(sheet)
                button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                button.setIconSize(QSize(_OPTION_ICON_PX, _OPTION_ICON_PX))
                button.setIcon(tabler(icons[key])(get_active_theme().text_primary))
        for panel in self._panels.values():
            panel.refresh_theme()
        if self.isVisible():
            self.redraw()

    def restore_ui_state(self, store: UiStateStore) -> None:
        self._store = store
        self.look.restore_ui_state(store)
        self.uncertainty.restore_ui_state(store)
        for key, buttons in ((TYPE_KEY, self._type_buttons), (ROWS_KEY, self._row_buttons), (COLOUR_KEY, self._colour_buttons)):
            value = store.get(key)
            if isinstance(value, str):
                press(buttons, value)
        saved = store.get(BINS_KEY)
        if isinstance(saved, dict):
            self._bins = {str(q): n for q, n in saved.items() if isinstance(n, int) and not isinstance(n, bool) and AUTO_BINS < n <= MAX_BINS}
        for quantity, panel in self._panels.items():
            panel.bins_field.setValue(self.bins(quantity))
        self._sync_options()
        geometry = store.get(GEOMETRY_KEY)
        if isinstance(geometry, str) and geometry:
            try:
                self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))
            except (ValueError, UnicodeError):  # a damaged value: the default size and place
                pass

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.shown.emit()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._remember(GEOMETRY_KEY, bytes(self.saveGeometry().toBase64()).decode("ascii"))
        super().closeEvent(event)
        self.closed.emit()
