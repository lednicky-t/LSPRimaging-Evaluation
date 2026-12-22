"""Histogram plot widget - the pyqtgraph-facing half of the Histogram panel
(sketch §10 "histogram/panel.py + plot.py", following Spectra/Sensorgram's
own panel.py + plot.py split). Owns no computation - every curve is handed
already-binned `(edges, values)` pairs; see `panel.py`/`compute.py` for
where those come from (`SpectraPlot`'s "reads an already-computed value,
never computes one itself" convention, applied here too).

**Native pyqtgraph right-click menu is left enabled - a deliberate, named
exception** (maintainer's explicit choice, 2026-09-29). Every other plot in
this app disables it (`setMenuEnabled(False)`, an app-wide convention in the
stable app, carried forward here) because none of them offer a replacement
worth keeping visible. This one does: pyqtgraph's built-in Export
(PNG/SVG/CSV/...) and the View-All/mouse-mode controls are exactly what the
maintainer asked for, and building a themed substitute for them would be
pure duplication for no benefit.

**Floating `QWidget` overlays, all parented to the plot viewport**
(maintainer's spec, 2026-09-29 - "similar to cropping ones", referring to
`panels/image/crop_size_controls.py`'s technique): a gear icon and a cursor-
crosshair toggle, both fixed to the top-right corner (the gear opens
`HistogramPlotSettingsDialog`, built by `panel.py` since it needs panel-
level state), and a "[min, max]" Highlight-range readout centered under the
region near the x-axis, live during a drag.

**X is zoomable/pannable, bounded to `[0, 65535]`** (revised 2026-09-30 -
X was originally locked entirely; the maintainer asked for real zoom/pan
instead). `ViewBox.setLimits(xMin=..., xMax=..., maxXRange=...)` still
bounds every range-changing path (button, right-click menu, wheel, drag,
any future caller) at pyqtgraph's own choke point, but only caps how far
out you can zoom/pan - `minXRange` is deliberately *not* pinned to the
full span anymore, so zooming in actually works. `setMouseEnabled(x=True,
y=True)` lets wheel/drag move X like any ordinary plot axis.

**The corner "A" (auto-range) button is native pyqtgraph, not hidden** -
`hideButtons()` was removed for the same reason: with X actually zoomable,
"jump back to seeing everything" is a real, needed action again.
pyqtgraph's own `PlotItem.updateButtons()` already shows/hides it exactly
when needed (hidden while the current view already matches auto-range on
both axes, shown on hover once it doesn't) - no code here has to track
that state itself.

**But "auto-range" for X does not mean pyqtgraph's default "fit to
whatever data happens to be on screen"** - X is a 16-bit sensor's fixed
possible value range (`compute.DEFAULT_INTENSITY_MIN`/`MAX`), not an
arbitrary data-dependent quantity, so both the corner "A" button *and* the
right-click menu's "View All"/"Auto" actions reset X to the full
`[0, 65535]` range specifically, while Y keeps pyqtgraph's normal
fit-to-data behavior. One implementation, reached by both doors: `__init__`
wraps this `ViewBox` instance's own `autoRange()` bound method (not the
`ViewBox` class, which would affect every other plot in the app) -
`ViewBoxMenu.autoRange` calls `self.view().autoRange()` directly, and
`_on_auto_button_clicked` (replacing `PlotItem.autoBtnClicked`'s default
`enableAutoRange()` call) calls the same wrapped method. Matches this
exact plot's own prior fix history: an earlier 2026-09-29 bug report found
that hiding the "A" button alone missed the right-click menu reaching the
same underlying range change by a different door - the same two-doors
shape recurs here, so both are wired through one implementation this time
rather than patched separately.
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QPointF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QResizeEvent
from PyQt6.QtWidgets import QToolButton, QVBoxLayout, QWidget

from lspr_ui import get_active_theme, load_tabler_icon, tint_tabler_icon

from ...analysis.export_tables import histogram_table
from ..cursor_overlay import CursorOverlay
from ..image.canvas_tools import style_bar_icon_button
from ..image.mask_edit_tool_icons import histogram_reset_icon
from ..plot_export_button import ExportData, PlotExportButton
from ..svg_layers import SvgPart
from . import compute
from .curve_style_menu import DEFAULT_FILL_ALPHA, pen_style, show_curve_style_menu
from .highlight_range_controls import HighlightRangeReadout
from .step_decimation import decimate_steps

# Sample/Reference match `ImagePanel`'s own overlay colors exactly (image/
# panel.py's `_DEFAULT_SAMPLE_COLOR`/`_DEFAULT_REFERENCE_COLOR`) so the same
# population reads as the same color in both places.
_SAMPLE_COLOR = "#f59e0b"
_REFERENCE_COLOR = "#38bdf8"
_IGNORE_MASK_COLOR = "#ef4444"
# "Everything" view: the area selection wears the selection's own colour on the image (pink by default, the user can change it:
# `set_region_colors`), the lock its amber border (`panels/image/lock_layer.BORDER_COLOR`, handed in by the panel).
_SELECTION_COLOR = "#f472b6"
_LOCK_COLOR = "#f59e0b"
_REGION_CURVES = (("selection", "Selection"), ("lock", "Lock"))
_HIGHLIGHT_BRUSH = (56, 189, 248, 35)
_HIGHLIGHT_LINE = (56, 189, 248, 160)
_VALUE_TICK_COLOR = "#facc15"
_VALUE_TICK_SPAN = 0.06
_CORNER_MARGIN_PX = 6
DEFAULT_LINE_WIDTH = 1.5  # px, a curve without a width of its own (its legend menu sets one); the settings dialog no longer has one (2026-12-16)


class HistogramPlot(QWidget):
    """Draws the histogram curves, the draggable Highlight region, and the
    floating overlays (settings gear, cursor toggle, range readout).
    Percent-vs-counts and linear-vs-log are independent controls (unlike
    the stable app, where log mode silently switched the Y-axis to counts
    too)."""

    # Emitted on every *user* drag tick, not just when the drag finishes
    # (2026-10-02, maintainer request - "when moving histogram highlight it
    # will automatically update, not just when it is set"; previously only
    # `sigRegionChangeFinished` fired this, deliberately debounced to avoid
    # "a flood of in-progress values" for a then-hypothetical future Mask/
    # ROI-detection subscriber - see `_on_region_changed_live`'s docstring
    # for why that reasoning no longer applies). Never fired for a
    # programmatic `set_highlight_range` call, which would otherwise create
    # a feedback loop with whatever set it - see `set_highlight_range`.
    highlight_dragged = pyqtSignal(float, float)
    # Raw, not-yet-crossed-checked edits from the floating readout fields -
    # `HistogramPanel` resolves them against `HighlightRangeModule`'s
    # current state, same as `HighlightRangeReadout`'s own docstring notes.
    min_edited = pyqtSignal(float)
    max_edited = pyqtSignal(float)
    settings_requested = pyqtSignal()
    # Icon-row button: put the Highlight range back to the frame's own min-max
    # (2026-11-22). Reported only; `HistogramPanel` owns the meaning.
    reset_range_requested = pyqtSignal()
    # Icon-row toggle (2026-11-23): False = the plot narrows to the area selection (the original behaviour), True = the whole
    # frame stays and the selection / lock are drawn as curves of their own. Reported only; `HistogramPlot` draws the icon.
    show_everything_toggled = pyqtSignal(bool)
    # Double-clicking the left (Y) axis - maintainer's spec, 2026-09-30:
    # "can y axis be switchable also by double clicking on it." `panel.py`
    # owns what "switchable" means (cycling `Y_MODES`); this plot only
    # reports the gesture, same query/command split as `settings_requested`.
    y_axis_double_clicked = pyqtSignal()
    # Per-curve style overrides (legend right-click menu), as {curve key: style dict}
    # - see `curve_style_menu.py`. Carries the whole table so the panel can save it as one value.
    curve_styles_changed = pyqtSignal(dict)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._log_y = False
        self._curve_keys: dict[pg.PlotDataItem, str] = {}
        self._default_colors: dict[str, str] = {}
        self._dashed_keys: set[str] = set()
        self._styles: dict[str, dict] = {}
        self._listed: dict[str, bool] = {}  # region curves: whether their legend entry is there now
        # The exact (edges, values) of each curve with data: what is drawn may be thinned (`_draw_curve`); export and the
        # cursor readout read these.
        self._exact: dict[pg.PlotDataItem, tuple[np.ndarray, np.ndarray]] = {}

        self._build_plot()

        self._build_curves()

        self._build_region_and_tick()

        self._build_corner_controls()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._plot_widget)

        self.refresh_theme()
        self._reposition_settings_button()
        self._reposition_cursor_overlay()

    def _build_plot(self) -> None:
        """The plot, its x limits and its autoscale (X: the sensor's full range, Y: fits the data)."""
        self._plot_widget = pg.PlotWidget(parent=self)
        self._plot_widget.setMinimumHeight(100)
        self._plot_item = self._plot_widget.getPlotItem()
        self._excluded_text: str | None = None
        self._title_color = "#999999"
        self._title_shown: tuple[str | None, str] | None = None  # (text, colour) the title shows now: `set_excluded_text`
        self._plot_item.showGrid(x=False, y=True, alpha=0.15)
        self._plot_item.setLabel("bottom", "Intensity (DN)")
        self._plot_item.setXRange(compute.DEFAULT_INTENSITY_MIN, compute.DEFAULT_INTENSITY_MAX, padding=0.0)
        self._legend = self._plot_item.addLegend(offset=(8, 8))

        # `AxisItem` has no built-in double-click signal of its own (unlike
        # a `QWidget`) - overriding the bound method on this one axis
        # instance, not the `AxisItem` class, is the same one-instance-only
        # monkeypatch technique already used below for `view_box.autoRange`.
        left_axis = self._plot_item.getAxis("left")
        left_axis.mouseDoubleClickEvent = self._on_y_axis_double_clicked

        view_box = self._plot_item.getViewBox()
        # `setLimits` is pyqtgraph's own mechanism for exactly this - it
        # clips every range-changing path (button, right-click menu, wheel,
        # drag, any future caller) at one shared choke point (`ViewBox.
        # updateViewRange`), verified directly against the installed
        # pyqtgraph source rather than assumed. Only bounds *how far* X can
        # zoom/pan (can't go outside the sensor's real range, can't zoom out
        # past seeing all of it) - `minXRange` is deliberately left at
        # pyqtgraph's own default (effectively unbounded) so zooming in
        # keeps working right down to a single bin.
        view_box.setLimits(
            xMin=compute.DEFAULT_INTENSITY_MIN,
            xMax=compute.DEFAULT_INTENSITY_MAX,
            maxXRange=compute.DEFAULT_INTENSITY_MAX - compute.DEFAULT_INTENSITY_MIN,
        )
        view_box.setMouseEnabled(x=True, y=True)
        view_box.sigXRangeChanged.connect(lambda *_args: self._redraw_thinned())  # zoom / pan: thin again for the new range
        # `ViewBox.autoRange()` is the one implementation *both* doors that
        # can trigger an "autoscale" reach: the corner "A" button
        # (`_on_auto_button_clicked` below calls it directly) and the
        # right-click menu's "View All"/"Auto" actions (`ViewBoxMenu.
        # autoRange` calls `self.view().autoRange()` - confirmed against the
        # installed pyqtgraph source). Wrapping the bound method on this one
        # `ViewBox` instance (not overriding the class, which would affect
        # every other plot in the app) means both doors land on "X goes back
        # to the full sensor range, Y fits the data" from one implementation,
        # not two kept in sync by hand.
        _native_auto_range = view_box.autoRange

        def _auto_range_full_x(padding=None, items=None, item=None) -> None:
            _native_auto_range(padding=padding, items=items, item=item)
            view_box.setXRange(compute.DEFAULT_INTENSITY_MIN, compute.DEFAULT_INTENSITY_MAX, padding=0.0)

        view_box.autoRange = _auto_range_full_x
        # Replaces `PlotItem.autoBtnClicked`'s default `enableAutoRange()`
        # call (continuous auto-tracking mode) with a one-shot call to the
        # wrapped `autoRange()` above - see module docstring for why X's
        # "auto-range" means something more specific here (the sensor's
        # fixed full range, not a data-dependent one). The button itself
        # (show/hide on hover vs. auto-range state) stays 100% native
        # pyqtgraph - only what a click *does* changes.
        self._plot_item.autoBtn.clicked.disconnect()
        self._plot_item.autoBtn.clicked.connect(self._on_auto_button_clicked)

    def _build_curves(self) -> None:
        """One curve per population, in the legend's order."""
        self._all_pixels_curve = self._add_curve("all", get_active_theme().text_primary, "All pixels")
        self._sample_curve = self._add_curve("sample", _SAMPLE_COLOR, "Sample ROI")
        self._reference_curve = self._add_curve("reference", _REFERENCE_COLOR, "Reference ROI")
        self._ignore_mask_curve = self._add_curve("ignore", _IGNORE_MASK_COLOR, "Ignore mask")
        # The "Everything" view's extra curves: the pixels inside the area selection / the lock, over the whole frame's curve. They are in
        # the legend only while they have data (`set_region_curves`).
        self._selection_curve = self._add_curve("selection", _SELECTION_COLOR, "Selection")
        self._lock_curve = self._add_curve("lock", _LOCK_COLOR, "Lock")
        for key, _name in _REGION_CURVES:
            self._listed[key] = True
            self._set_listed(key, False)
        # Selected ROIs only (ROI table selection): dashed, same hue as the
        # whole-population curves, each drawn at its own scale (panel.py).
        self._selected_sample_curve = self._add_curve("sel_sample", _SAMPLE_COLOR, "Selected sample (own scale)", dashed=True)
        self._selected_reference_curve = self._add_curve(
            "sel_reference", _REFERENCE_COLOR, "Selected reference (own scale)", dashed=True
        )

    def _build_region_and_tick(self) -> None:
        """The highlight range and the value tick."""
        self._region = pg.LinearRegionItem(
            values=(0, 1), brush=pg.mkBrush(*_HIGHLIGHT_BRUSH), pen=pg.mkPen(_HIGHLIGHT_LINE, width=1)
        )
        self._region.setZValue(10)
        self._region.hide()
        self._region.sigRegionChanged.connect(self._on_region_changed_live)
        self._region.sigRegionChangeFinished.connect(self._on_region_drag_finished)
        self._plot_item.addItem(self._region)

        # Short yellow tick on the x axis marking the pixel intensity under
        # the Image panel's cursor (2026-10-03). `span` is the fraction of
        # the view height it covers, measured up from the axis.
        self._value_tick = pg.InfiniteLine(
            angle=90, movable=False, pen=pg.mkPen(_VALUE_TICK_COLOR, width=2), span=(0.0, _VALUE_TICK_SPAN)
        )
        self._value_tick.setZValue(20)
        self._value_tick.hide()
        self._plot_item.addItem(self._value_tick, ignoreBounds=True)

    def _build_corner_controls(self) -> None:
        """The buttons, range readout and cursor readout over the plot's corners."""
        viewport = self._plot_widget.viewport()

        theme = get_active_theme()

        self._settings_button = QToolButton(viewport)
        self._settings_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        # Sized to match the Image panel's own overlay icons (2026-09-30,
        # maintainer request - "change cursor and setting icon size to
        # match size of icons in image panel"), not this class's previous
        # `theme.compact_icon_inner/outer` default (22/26px): that token is
        # used elsewhere in the app for toolbar-row buttons with room to
        # spare, but the Image panel's own floating-overlay icons (crop's
        # apply checkmark, the cursor/"i" icons - see
        # `style_bar_icon_button`'s own docstring) are deliberately smaller
        # (16/22px) to read as compact corner chrome, not a second toolbar.
        # `style_bar_icon_button` is that one shared place the Image panel
        # already funnels its own cursor-icon override through - reusing it
        # here instead of copying its four numbers keeps both panels'
        # corner icons from drifting apart again.
        style_bar_icon_button(self._settings_button, fixed_width=True)
        self._settings_button.setToolTip("Histogram plot settings")
        self._settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._settings_button.clicked.connect(self.settings_requested)
        # Save / copy the figure and save the curves as drawn (2026-11-03, the shared export control of every plot area).
        self.export_button = PlotExportButton(
            "histogram", lambda: self._plot_item, self._export_data, viewport, style=lambda b: style_bar_icon_button(b, fixed_width=True),
            svg_parts=lambda: [SvgPart("Highlight range", "Range", self._region), SvgPart("Value tick", "Tick", self._value_tick)],
        )
        self.export_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._reset_range_button = QToolButton(viewport)
        self._reset_range_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        style_bar_icon_button(self._reset_range_button, fixed_width=True)
        self._reset_range_button.setToolTip("Reset the highlight range to this frame's min and max")
        self._reset_range_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._reset_range_button.clicked.connect(self.reset_range_requested)

        # Whole frame vs the selection only (2026-11-23). Its icon shows what the plot is doing now.
        self._scope_button = QToolButton(viewport)
        self._scope_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        style_bar_icon_button(self._scope_button, fixed_width=True)
        self._scope_button.setCheckable(True)
        self._scope_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._scope_button.toggled.connect(self._on_scope_toggled)

        self._range_readout = HighlightRangeReadout(
            viewport,
            theme,
            value_min=compute.DEFAULT_INTENSITY_MIN,
            value_max=compute.DEFAULT_INTENSITY_MAX,
        )
        self._range_readout.setVisible(False)
        self._range_readout.min_edited.connect(self.min_edited)
        self._range_readout.max_edited.connect(self.max_edited)

        self._cursor_overlay = CursorOverlay(
            scene_view=self._plot_widget,
            plot_item=self._plot_item,
            overlay_parent=viewport,
            value_at=self._cursor_value_at,
            theme=theme,
            on_changed=self._reposition_cursor_overlay,
        )
        # Overrides `CursorOverlay`'s own default sizing (`theme.compact_
        # icon_inner`, tuned for this plot's *previous* settings-gear size)
        # with the Image panel's shared look - same override `image/panel.
        # py` applies to its own `CursorOverlay` instance, for the same
        # reason (see the settings-button comment above). `fixed_width=
        # False`: this button must still grow to show live text (e.g.
        # "42345 DN, 12.3") once toggled on; only the height/icon size need
        # to match.
        style_bar_icon_button(self._cursor_overlay.icon_label, fixed_width=False)

    def _add_curve(self, key: str, color_hex: str, name: str, *, dashed: bool = False) -> pg.PlotDataItem:
        curve = self._plot_item.plot(name=name, stepMode="center")
        self._curve_keys[curve] = key
        self._default_colors[key] = color_hex
        if dashed:
            self._dashed_keys.add(key)
        self._apply_curve_style(curve)
        self._hook_legend_entry(curve)
        return curve

    def _hook_legend_entry(self, curve: pg.PlotDataItem) -> None:
        """Right-click on this curve's legend entry (the last one added) opens its style popup. Left-click
        (show/hide the line) stays pyqtgraph's own: only the right button is intercepted."""
        sample, label = self._legend.items[-1]
        for target in (sample, label):
            native = getattr(target, "mouseClickEvent", None)  # the label has none of its own

            def _click(event, native=native, curve=curve) -> None:
                if event.button() == Qt.MouseButton.RightButton:
                    event.accept()
                    self._open_style_menu(curve, event.screenPos())
                elif native is not None:
                    native(event)

            target.mouseClickEvent = _click

    def _set_listed(self, key: str, listed: bool) -> None:
        """Put the legend entry of region curve `key` in or out (the entry is built anew, so its right-click style menu is hooked again)."""
        if self._listed.get(key) == listed:
            return
        self._listed[key] = listed
        curve = {"selection": self._selection_curve, "lock": self._lock_curve}[key]
        if not listed:
            self._legend.removeItem(curve)
            return
        self._legend.addItem(curve, dict(_REGION_CURVES)[key])
        self._hook_legend_entry(curve)

    def _default_line(self, key: str) -> str:
        return "dash" if key in self._dashed_keys else "solid"

    def _apply_curve_style(self, curve: pg.PlotDataItem) -> None:
        key = self._curve_keys[curve]
        style = self._styles.get(key, {})
        color = style.get("color", self._default_colors[key])
        pen = pg.mkPen(QColor(color), width=style.get("width", DEFAULT_LINE_WIDTH))
        pen.setStyle(pen_style(style.get("line", self._default_line(key))))
        curve.setPen(pen)
        # The fill is skipped in log mode: a bar down to 0 is not a finite log value.
        if style.get("fill") and not self._log_y:
            fill = QColor(color)
            fill.setAlphaF(int(style.get("alpha", DEFAULT_FILL_ALPHA)) / 100.0)
            curve.setFillLevel(0.0)
            curve.setFillBrush(pg.mkBrush(fill))
        else:
            curve.setFillLevel(None)

    def _open_style_menu(self, curve: pg.PlotDataItem, screen_pos) -> None:
        key = self._curve_keys[curve]

        def _changed(style: dict) -> None:
            if style:
                self._styles[key] = style
            else:
                self._styles.pop(key, None)
            self._apply_curve_style(curve)
            self._refresh_legend()
            self.curve_styles_changed.emit(self.curve_styles())

        show_curve_style_menu(
            screen_pos.toPoint(), self, self._styles.get(key, {}), self._default_colors[key],
            DEFAULT_LINE_WIDTH, self._default_line(key), _changed,
        )

    def _refresh_legend(self) -> None:
        for sample, _label in self._legend.items:
            sample.update()

    def curve_styles(self) -> dict[str, dict]:
        return {k: dict(v) for k, v in self._styles.items()}

    def set_curve_styles(self, styles: dict) -> None:
        """Restore saved overrides; unknown curve keys and non-dict values are ignored."""
        self._styles = {k: dict(v) for k, v in styles.items() if k in self._default_colors and isinstance(v, dict)}
        self._apply_curve_pens()

    def _on_auto_button_clicked(self) -> None:
        """Replaces `PlotItem.autoBtnClicked`'s default `enableAutoRange()`
        call - see the `__init__` comment above `view_box.autoRange =
        _auto_range_full_x` for why this goes through the wrapped
        `autoRange()` (X back to the full `[0, 65535]` sensor range, Y fit
        to whatever data is currently on screen) rather than pyqtgraph's
        own continuous auto-tracking mode.

        Mirrors the two other things the native handler does after
        resolving the range, so the button's own show/hide bookkeeping and
        any other `sigRangeChangedManually` listener elsewhere keep working
        identically: hide the button immediately (`updateButtons()` would
        also hide it once the range settles, but not before the next hover/
        range-changed event) and emit the same signal the native click
        does."""
        view_box = self._plot_item.getViewBox()
        view_box.autoRange()
        self._plot_item.autoBtn.hide()
        self._plot_item.sigRangeChangedManually.emit(view_box.mouseEnabled())

    def _on_y_axis_double_clicked(self, event) -> None:
        event.accept()
        self.y_axis_double_clicked.emit()

    # -- theming --------------------------------------------------------------

    def refresh_theme(self) -> None:
        """Pyqtgraph draws its own canvas and ignores Qt stylesheets/palette
        (same caveat `ImagePanel.refresh_theme` documents) - called once at
        construction and again on every live theme switch."""
        theme = get_active_theme()
        self._plot_widget.setBackground(theme.toolbar_bg)
        self._default_colors["all"] = theme.text_primary
        self._refresh_scope_button()
        icon = tint_tabler_icon(load_tabler_icon("settings"), QColor(theme.text_muted))
        self._settings_button.setIcon(icon)
        # The highlight-range icon (as the View ribbon's histogram switch) with circular arrows on it (2026-11-23).
        self._reset_range_button.setIcon(histogram_reset_icon())
        self._range_readout.refresh_theme(theme)
        self._cursor_overlay.refresh_theme(theme)
        if hasattr(self, "export_button"):  # refresh_theme also runs while the plot is being built
            self.export_button.refresh_theme()
        self._apply_curve_pens()
        self._title_color = theme.text_muted
        self.set_excluded_text(self._excluded_text)

    # -- data -------------------------------------------------------------------

    def _draw_curve(self, curve: pg.PlotDataItem, edges: np.ndarray, values: np.ndarray) -> None:
        """Keep the exact bins and draw them, thinned when there are many more bins than pixels (`step_decimation.py`,
        2026-12-16: one repaint took ~420 ms at bin width 1, and every cursor move over the image repaints this plot)."""
        self._exact[curve] = (edges, values)
        view_box = self._plot_item.getViewBox()
        width_px = view_box.width() * self._plot_widget.devicePixelRatioF()
        curve.setData(*decimate_steps(edges, values, view_box.viewRange()[0], width_px))

    def _clear_curve(self, curve: pg.PlotDataItem) -> None:
        self._exact.pop(curve, None)
        curve.clear()

    def _exact_data(self, curve: pg.PlotDataItem) -> tuple[np.ndarray | None, np.ndarray | None]:
        """The curve's exact bins as last set, or `(None, None)` when it has none."""
        return self._exact.get(curve, (None, None))

    def _redraw_thinned(self) -> None:
        """The visible range or the plot width changed: draw each curve again from its exact bins. Costs nothing at the
        usual bin widths, where nothing is thinned (`decimate_steps` hands the arrays back as they are)."""
        for curve, (edges, values) in list(self._exact.items()):
            self._draw_curve(curve, edges, values)

    def set_all_pixels(self, edges: np.ndarray, values: np.ndarray) -> None:
        self._draw_curve(self._all_pixels_curve, edges, values)

    def set_sample(self, edges: np.ndarray, values: np.ndarray) -> None:
        self._draw_curve(self._sample_curve, edges, values)

    def set_reference(self, edges: np.ndarray, values: np.ndarray) -> None:
        self._draw_curve(self._reference_curve, edges, values)

    def set_selected_sample(self, edges: np.ndarray, values: np.ndarray) -> None:
        self._draw_curve(self._selected_sample_curve, edges, values)

    def set_selected_reference(self, edges: np.ndarray, values: np.ndarray) -> None:
        self._draw_curve(self._selected_reference_curve, edges, values)

    def set_region_curves(self, edges: np.ndarray, values: dict[str, np.ndarray]) -> None:
        """The "Everything" view's curves, by key ("selection", "lock"): a key in `values` is drawn and listed in the legend, a key
        left out is emptied and leaves the legend."""
        for key, curve in (("selection", self._selection_curve), ("lock", self._lock_curve)):
            if key in values:
                self._draw_curve(curve, edges, values[key])
            else:
                self._clear_curve(curve)
            self._set_listed(key, key in values)

    def set_region_colors(self, selection: str, lock: str) -> None:
        """The curves' default colours (a colour picked in a curve's own style menu still wins)."""
        if (selection, lock) == (self._default_colors["selection"], self._default_colors["lock"]):
            return
        self._default_colors["selection"] = selection
        self._default_colors["lock"] = lock
        self._apply_curve_pens()

    def set_show_everything(self, everything: bool) -> None:
        """Set the toggle from outside (a saved state); reports nothing."""
        blocked = self._scope_button.blockSignals(True)
        try:
            self._scope_button.setChecked(bool(everything))
        finally:
            self._scope_button.blockSignals(blocked)
        self._refresh_scope_button()

    def _on_scope_toggled(self, everything: bool) -> None:
        self._refresh_scope_button()
        self.show_everything_toggled.emit(bool(everything))

    def _refresh_scope_button(self) -> None:
        everything = self._scope_button.isChecked()
        color = QColor(get_active_theme().text_muted)
        self._scope_button.setIcon(tint_tabler_icon(load_tabler_icon("photo" if everything else "select-rectangle"), color))
        self._scope_button.setToolTip(
            "Showing everything: the whole image, plus the selection and the lock as curves of their own. Click to narrow the plot to the selection."
            if everything
            else "Showing the selection only (the whole image when nothing is selected). Click to show everything, with the selection and the lock as extra curves."
        )

    def set_ignore_mask(self, edges: np.ndarray, values: np.ndarray) -> None:
        self._draw_curve(self._ignore_mask_curve, edges, values)

    def set_excluded_text(self, text: str | None) -> None:
        """One line above the plot saying how many pixels the histogram left
        out because they have no value (NaN). `None`/empty hides it."""
        self._excluded_text = text or None
        # Every redraw sets it, nearly always to the same line: `setTitle` re-lays the plot out, so only a real change goes through (2026-12-16).
        shown = (self._excluded_text, self._title_color)
        if shown == self._title_shown:
            return
        self._title_shown = shown
        if self._excluded_text:
            self._plot_item.setTitle(self._excluded_text, color=self._title_color, size="8pt", justify="left")  # left: the panel's icons sit on the right of this row
        else:
            self._plot_item.setTitle(None)

    def clear(self) -> None:
        for curve in (
            self._all_pixels_curve, self._sample_curve, self._reference_curve, self._ignore_mask_curve,
            self._selected_sample_curve, self._selected_reference_curve,
        ):
            self._clear_curve(curve)
        self.set_region_curves(np.zeros(0), {})
        self.set_excluded_text(None)
        self.set_highlight_range(None)

    # -- axis mode --------------------------------------------------------------

    def set_y_label(self, text: str) -> None:
        self._plot_item.setLabel("left", text)

    def cursor_overlay(self) -> CursorOverlay:
        return self._cursor_overlay

    def set_log_y(self, enabled: bool) -> None:
        """Pyqtgraph's own log-mode transforms whatever data is already on
        the curves for display - callers keep passing linear counts/percent
        to `set_all_pixels`/etc. regardless of this flag, matching pyqtgraph's
        own "log mode is a display transform, not a data transform"
        contract. Simpler than the stable app's manual `log10`/floor-clamp
        approach (`plot_manager.py`'s `apply_histogram_log_mode`), which
        existed only because that app coupled log mode to a Y-axis *unit*
        change (counts) that this rewrite deliberately makes independent."""
        if enabled == self._log_y:
            return
        self._log_y = enabled
        self._apply_curve_pens()  # fills are off in log mode
        view_box = self._plot_item.getViewBox()
        current_x_range = view_box.viewRange()[0]
        self._plot_item.setLogMode(x=False, y=enabled)
        # `setLogMode` -> `PlotItem.updateLogMode()` calls pyqtgraph's own
        # `enableAutoRange()` with no axis argument, which re-enables
        # *continuous* auto-range on X too, not just Y - a pyqtgraph-side
        # effect that has nothing to do with log mode itself, and it would
        # silently undo this class's own X design (X only ever moves via an
        # explicit user/menu action, never by continuously tracking
        # whatever's on screen - see the class docstring) the next time any
        # unrelated item change fires. Re-asserting the current X range
        # right after (a no-op visually) disables continuous auto-range for
        # X again without moving it, closing that gap.
        view_box.setXRange(*current_x_range, padding=0.0)

    def refit_y(self) -> None:
        """One-shot Y-axis fit-to-data, deliberately leaving X untouched -
        used after a bin-size or Y-axis-mode change so the user never has
        to reach for the corner "A" button just to see the new curve's
        actual shape (maintainer's report, 2026-09-30: after changing
        either, "it is stale" until autoscale is invoked by hand - pyqtgraph
        only keeps Y continuously auto-fitting until *anything* sets an
        explicit range, including a previous manual zoom/pan or this same
        wrapped `autoRange()`, after which it stays wherever it was until
        asked again). Not routed through the wrapped `view_box.autoRange()`
        above - that call's whole point is to *also* reset X back to the
        full sensor range, which is the right behavior for "jump back to
        seeing everything" but wrong here: changing how the Y-axis reads
        should never silently move whatever X region the user was already
        looking at."""
        view_box = self._plot_item.getViewBox()
        y_bounds = view_box.childrenBounds()[1]
        if y_bounds is None:
            return
        view_box.setYRange(*y_bounds)

    def _apply_curve_pens(self) -> None:
        for curve in self._curve_keys:
            self._apply_curve_style(curve)
        self._refresh_legend()

    def set_value_tick(self, value: float | None) -> None:
        """Marks *value* (DN) on the x axis; `None` hides the tick."""
        if value is None:
            self._value_tick.hide()
            return
        self._value_tick.setPos(float(value))
        self._value_tick.show()

    # -- highlight range ----------------------------------------------------

    def set_highlight_range(self, range_: tuple[float, float] | None) -> None:
        """Programmatic set (from `HighlightRangeModule.range_changed`, or
        the wand) - never emits `highlight_dragged`, which would otherwise
        loop straight back into whatever just called this."""
        if range_ is None:
            self._region.hide()
            self._range_readout.setVisible(False)
            return
        blocked = self._region.blockSignals(True)
        try:
            self._region.setRegion(range_)
        finally:
            self._region.blockSignals(blocked)
        self._region.show()
        self._range_readout.set_range(*range_)
        self._range_readout.setVisible(True)
        self._reposition_range_readout()

    def _on_region_changed_live(self) -> None:
        """`sigRegionChanged` fires continuously while dragging - keeps the
        readout's displayed numbers in step with the drag AND, as of
        2026-10-02, emits `highlight_dragged` on every tick (maintainer
        request - the Image panel's histogram-highlight overlay should track
        a drag live, not just snap into place on release).

        This used to only touch the readout, deliberately waiting for
        `_on_region_drag_finished` so "a future Mask/ROI-detection
        subscriber sees one final value, not a flood of in-progress ones."
        That reasoning no longer holds as the only consideration: every
        *actual* subscriber today is cheap (`ImagePanel`'s overlay re-tints
        already-in-memory pixels with no new render;
        `MaskHighlightActions._refresh_enabled` just toggles button enabled-
        state) - the same "live, straight to the module" shape this
        codebase already uses for ROI dragging (`ImagePanel._on_drag` calls
        `RoiToolbox.request_move` on every mouse-move tick, not just on
        release). `HighlightRangeModule.set_range` already no-ops when the
        range is unchanged, so this and `_on_region_drag_finished`'s own
        emission coincide harmlessly on the final tick. If a future, genuinely
        expensive reactive subscriber (e.g. the still-open ROI-detection-
        settings wiring, status doc §4 item 2) needs its own debounce, that
        belongs on *that* subscriber, not back here - see that module's own
        docstring before adding one."""
        lo, hi = self._region.getRegion()
        self._range_readout.set_range(float(lo), float(hi))
        self._reposition_range_readout(lo, hi)  # already have lo/hi - skip the reposition's own re-fetch
        self.highlight_dragged.emit(float(lo), float(hi))

    def _on_region_drag_finished(self) -> None:
        """Kept as its own handler even though `_on_region_changed_live` now
        emits the same signal on every tick - guarantees the committed final
        value is reported even if a platform/pyqtgraph quirk ever drops the
        last live tick (e.g. a release that fires `sigRegionChangeFinished`
        without a preceding `sigRegionChanged` for that exact position)."""
        lo, hi = self._region.getRegion()
        self.highlight_dragged.emit(float(lo), float(hi))

    # -- cursor readout -------------------------------------------------------

    def _cursor_value_at(self, view_x: float, view_y: float) -> tuple[float, float, str] | None:
        """Snaps to the nearest bin on the "All pixels" curve - the primary
        reference series, same role `window.spectrum_curve`/`sensorgram_
        curve` play in stable's single-curve snap. `edges` is one longer
        than `values` (`stepMode="center"`'s own contract - `set_all_pixels`
        passes them straight through), so a view-space x maps to bin index
        via `searchsorted` against the edges, then back to that bin's own
        center for where the crosshair actually lands."""
        edges, values = self._exact_data(self._all_pixels_curve)  # the exact bins, not the drawn (possibly thinned) ones
        if edges is None or len(edges) < 2 or values is None or len(values) == 0:
            return None
        bin_index = int(np.clip(np.searchsorted(edges, view_x, side="right") - 1, 0, len(values) - 1))
        x = float((edges[bin_index] + edges[bin_index + 1]) / 2.0)
        y = float(values[bin_index])
        return x, y, f"{x:.0f} DN, {y:.3g}"

    # -- floating overlay positioning -----------------------------------------

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._redraw_thinned()
        self._reposition_settings_button()
        self._reposition_cursor_overlay()
        self._reposition_range_readout()

    def _export_data(self) -> ExportData | None:
        """The curves drawn now (visible, with a legend name), one row per bin; the record notes the axis labels."""
        curves = []
        for item in self._plot_item.listDataItems():
            if not item.isVisible() or not item.name():
                continue
            x, y = self._exact_data(item)  # the exact bins, never the thinned curve drawn at small bin widths
            if x is None or y is None or len(y) == 0:
                continue
            curves.append((str(item.name()), np.asarray(x), np.asarray(y)))
        if not curves:
            return None
        y_label = self._plot_item.getAxis("left").labelText or "value"
        x_label = self._plot_item.getAxis("bottom").labelText or "x"
        return ExportData({"histogram": histogram_table(curves, f"({x_label})", y_label)}, {"x_axis": x_label, "y_axis": y_label})

    def _reposition_settings_button(self) -> None:
        """Fixed to the top-right corner of the viewport - unlike the range
        readout, this does not track plot content, so a resize is the only
        thing that ever needs to move it."""
        viewport = self._plot_widget.viewport()
        x = viewport.width() - self._settings_button.width() - _CORNER_MARGIN_PX
        self._settings_button.move(x, _CORNER_MARGIN_PX)
        self._settings_button.raise_()
        export = self.export_button
        export.move(x - export.width() - _CORNER_MARGIN_PX, _CORNER_MARGIN_PX + (self._settings_button.height() - export.height()) // 2)
        export.raise_()
        reset = self._reset_range_button
        reset.move(export.x() - reset.width() - _CORNER_MARGIN_PX, _CORNER_MARGIN_PX + (self._settings_button.height() - reset.height()) // 2)
        reset.raise_()
        scope = self._scope_button
        scope.move(reset.x() - scope.width() - _CORNER_MARGIN_PX, _CORNER_MARGIN_PX + (self._settings_button.height() - scope.height()) // 2)
        scope.raise_()

    def _reposition_cursor_overlay(self) -> None:
        """Immediately left of the settings gear, same top-right corner row
        stable groups its own cursor+settings icons into (`plot_overlay_
        controller.py`'s "action container"). Also called on every toggle/
        mouse-move (`CursorOverlay`'s `on_changed`), since the label's width
        changes between the small icon and the (usually wider) live text."""
        label = self._cursor_overlay.icon_label
        label.adjustSize()
        x = self._scope_button.x() - label.width() - _CORNER_MARGIN_PX  # left of the scope toggle, reset button, export button and gear
        y = self._settings_button.y() + (self._settings_button.height() - label.height()) // 2
        label.move(x, y)
        label.raise_()

    def _reposition_range_readout(self, lo: float | None = None, hi: float | None = None) -> None:
        """Centered under the region's own midpoint, just above the bottom
        axis - same `ViewBox`-scene-to-viewport mapping technique
        `CropMeasureControls.reposition_crop` and the stable app's
        `plot_corner_overlay.reposition_overlay` both use. `lo`/`hi` let a
        caller that already has the region's current bounds (the live-drag
        path) skip re-querying `self._region.getRegion()` for the same
        values it was just given; callers without them (resize, a
        programmatic `set_highlight_range`) fall back to asking the region
        directly. No `adjustSize()` call - `HighlightRangeReadout` is fixed-
        width once built (`highlight_range_controls.py`), so its size
        cannot have changed since construction; re-deriving it on every
        reposition, including every step of a drag, would be pure waste.

        Nudged down by half the readout's own font height (maintainer's
        spec, 2026-09-30) past where `_CORNER_MARGIN_PX` alone would put it:
        `bottom_y` is the ViewBox's own bottom edge, but the Y=0 gridline
        - where the curve actually touches down - usually sits a little
        *above* that edge (auto-range typically pads a few percent below
        zero), so the margin-only position could still overlap the curve
        right where it meets the baseline. Sized off the font rather than a
        fixed pixel count so it scales if the readout's font ever changes."""
        if not self._range_readout.isVisible():
            return
        view_box = self._plot_item.getViewBox()
        if view_box is None:
            return
        if lo is None or hi is None:
            lo, hi = self._region.getRegion()
        mid_x_scene = view_box.mapViewToScene(QPointF((lo + hi) / 2.0, 0.0)).x()
        mid_x = self._plot_widget.mapFromScene(QPointF(mid_x_scene, 0.0)).x()
        scene_rect = view_box.sceneBoundingRect()
        bottom_y = self._plot_widget.mapFromScene(scene_rect.bottomLeft()).y()
        half_font_px = self._range_readout.fontMetrics().height() / 2.0
        x = int(mid_x - self._range_readout.width() / 2.0)
        y = int(bottom_y - self._range_readout.height() - _CORNER_MARGIN_PX + half_font_px)
        self._range_readout.move(x, y)
        self._range_readout.raise_()
