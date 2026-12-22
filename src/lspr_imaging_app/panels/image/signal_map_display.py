"""The Image panel's side of the signal map (2026-11-10; numbers and colours: ``selection/signal_map_module.py``, ``analysis/signal_map.py``).

A drawing and nothing else, kept out of ``panel.py`` (its size budget). It is handed a ready-made `SignalMapView` and:

* gives the ROI overlay one colour per ROI instead of the ROIs' own (`colors`; the panel passes them to `RoiOverlay.draw` and puts `revision` in its redraw key,
  so a new map redraws the circles once and an unchanged one costs nothing);
* draws the legend, a colour bar with its range and title in the top-right corner of the image. The unit stands at the right end of the title's row (2026-12-20), so
  the numbers under the bar have the whole width; their decimals are the user's (`set_legend_decimals`). It is a child of the plot's ViewBox (like the scale bar), so it is
  in a saved or copied figure of the Image plot;
* shows the value of the ROI under the cursor as a tooltip (`hover`, called from the panel's mouse-move handler). It **stays** while the cursor is on that ROI
  (2026-12-22: it vanished after about a second). Two things hid it: Qt's own tooltip request when the mouse rests (the scene answers it with the tooltip of an
  item under the cursor, and with an *empty* text over a ROI, since only the legend and the scale bar have one: an empty text hides any tooltip), and Qt's
  automatic hide after ~10 s. `_HoverTipKeeper` answers that request with the value instead while one is shown, and the tip is shown for `HOVER_TIP_MS`. It still
  goes when the cursor leaves the ROI or the image, on a click or on the wheel.

The legend and the hover text each have an on / off switch on the ribbon (`set_legend_visible`, `set_hover_enabled`); neither changes the colours.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping

import pyqtgraph as pg
from PyQt6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QHelpEvent, QLinearGradient, QPainter, QPen
from PyQt6.QtWidgets import QToolTip, QWidget

from ...analysis.signal_map import LEGEND_DECIMALS_DEFAULT, SignalMapView, fade, legend_decimals, scheme
from .movable_decoration import MovableDecoration

_MARGIN = 12.0
_BAR_W, _BAR_H = 150.0, 10.0  # the bar's least width: it grows to the title's row and to the three numbers, so nothing overlaps
_PAD = 6.0
_UNIT_GAP = 10.0  # between the end of the title and the unit
HOVER_TIP_MS = 60 * 60 * 1000
"""How long the hover value stays without a mouse move (Qt's default is ~10 s): an hour, i.e. until the cursor leaves the ROI."""


def _number(value: float, decimals: int) -> str:
    return "–" if not math.isfinite(value) else f"{value:.{decimals}f}"


class SignalMapLegendItem(MovableDecoration):
    """The colour bar: title (the unit at the right end of its row), gradient, and the values at its ends and middle, on a translucent chip in the top-right corner,
    or where the user dragged it (`movable_decoration.py`).
    Screen pixels (a child of the ViewBox): the same size at every zoom.

    It is also a shortcut to the map's settings (2026-11-10). It only says where it was clicked (screen coordinates); the ribbon group owns the menus:

    * left click on the title or the colour bar: `scheme_clicked` (pick a colour scheme);
    * left click on the low or high number: `bound_clicked("low" | "high", ...)` (type a value: the range becomes Fixed);
    * right click anywhere on it: `context_requested` (auto scale, range, colours, what is shown, ...).
    """

    scheme_clicked = pyqtSignal(QPoint)
    bound_clicked = pyqtSignal(str, QPoint)

    def __init__(self, view_box: pg.ViewBox) -> None:
        super().__init__(view_box, Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Drag: move it. Click: colour scheme. Click a number: type a fixed range. Right-click: more.")
        self._view: SignalMapView | None = None
        self._decimals = LEGEND_DECIMALS_DEFAULT
        self._font = QFont()
        self._font.setPointSizeF(8.5)
        self._title_font = QFont(self._font)
        self._title_font.setBold(True)
        view_box.sigResized.connect(self._on_resized)  # a bound method, not a lambda: the connection ends with the item
        self.setVisible(False)

    def _on_resized(self, *_args: object) -> None:
        self.refresh_place()

    def set_view(self, view: SignalMapView | None, visible: bool) -> None:
        self._view = view
        self.refresh_place()
        self.setVisible(bool(visible and view is not None and math.isfinite(view.low)))
        self.update()

    def set_decimals(self, decimals: int) -> None:
        """The decimals of the three numbers (the user's choice, kept inside the allowed range)."""
        decimals = legend_decimals(decimals)
        if decimals == self._decimals:
            return
        self._decimals = decimals
        self.refresh_place()  # the numbers' widths set the chip's width
        self.update()

    def labels(self) -> tuple[str, str, str, str]:
        """(title, low, middle, high) as drawn, without the unit (`unit`)."""
        view = self._view
        if view is None:
            return "", "", "", ""
        d = self._decimals
        title = view.title + (" (out of date)" if view.stale else "")
        return title, _number(view.low, d), _number((view.low + view.high) / 2.0, d), _number(view.high, d)

    def unit(self) -> str:
        """The unit, drawn at the right end of the title's row ("" when the map has none)."""
        return self._view.unit if self._view is not None else ""

    def _default_box(self) -> QRectF:
        """The chip in the plot's top-right corner (empty without a map). It is as wide as the content: the title and the unit side by side, and the three numbers
        with room between them."""
        if self._view is None:
            return QRectF()
        title, low, mid, high = self.labels()
        unit = self.unit()
        metrics, title_metrics = QFontMetricsF(self._font), QFontMetricsF(self._title_font)
        low_w, mid_w, high_w = (metrics.horizontalAdvance(text) for text in (low, mid, high))
        title_row_w = title_metrics.horizontalAdvance(title) + (_UNIT_GAP + metrics.horizontalAdvance(unit) if unit else 0.0)
        numbers_w = 2.0 * max(low_w, high_w) + mid_w + 2 * _PAD  # the middle number is centred: both ends must clear it
        width = max(_BAR_W, title_row_w, numbers_w) + 2 * _PAD
        height = title_metrics.height() + _BAR_H + metrics.height() + 4 * _PAD
        rect = self.plot_rect()
        return QRectF(rect.right() - _MARGIN - width, rect.top() + _MARGIN, width, height)

    def _layout(self) -> dict[str, QRectF]:
        """Where everything is, in the item's (= the ViewBox's) coordinates: chip, title row, unit (the right end of the title row), bar, and the low / high numbers as
        drawn (for clicks). Empty without a map."""
        if self._view is None:
            return {}
        _title, low, _mid, high = self.labels()
        unit = self.unit()
        metrics, title_metrics = QFontMetricsF(self._font), QFontMetricsF(self._title_font)
        low_w, high_w = metrics.horizontalAdvance(low), metrics.horizontalAdvance(high)
        unit_w = metrics.horizontalAdvance(unit) if unit else 0.0
        chip = QRectF(self._box)
        inner = chip.width() - 2 * _PAD
        title_rect = QRectF(chip.left() + _PAD, chip.top() + _PAD, inner, title_metrics.height())
        unit_rect = QRectF(title_rect.right() - unit_w, title_rect.top(), unit_w, title_rect.height())
        bar = QRectF(chip.left() + _PAD, title_rect.bottom() + _PAD, inner, _BAR_H)
        text_top, text_h = bar.bottom() + _PAD / 2.0, metrics.height()
        return {
            "chip": chip, "title": title_rect, "unit": unit_rect, "bar": bar, "text": QRectF(bar.left(), text_top, inner, text_h),
            "low": QRectF(bar.left() - _PAD / 2.0, text_top, low_w + _PAD, text_h + _PAD / 2.0),
            "high": QRectF(bar.right() - high_w - _PAD / 2.0, text_top, high_w + _PAD, text_h + _PAD / 2.0),
        }

    def part_at(self, pos: QPointF) -> str | None:
        """What a point (item coordinates) is over: "low", "high", "scheme" (anywhere else on the chip) or None."""
        layout = self._layout()
        if not layout or not layout["chip"].contains(pos):
            return None
        for part in ("low", "high"):
            if layout[part].contains(pos):
                return part
        return "scheme"

    def mouseClickEvent(self, ev: object) -> None:
        part = self.part_at(ev.pos())  # type: ignore[attr-defined]
        if part is None:
            return
        ev.accept()  # type: ignore[attr-defined]
        where = ev.screenPos().toPoint()  # type: ignore[attr-defined]
        if ev.button() == Qt.MouseButton.RightButton:  # type: ignore[attr-defined]
            self.context_requested.emit(where)
        elif part == "scheme":
            self.scheme_clicked.emit(where)
        else:
            self.bound_clicked.emit(part, where)

    def paint(self, painter: QPainter, *_args: object) -> None:
        view = self._view
        layout = self._layout()
        if view is None or not layout:
            return
        title, low, mid, high = self.labels()
        chip, title_rect, bar, text_rect = layout["chip"], layout["title"], layout["bar"], layout["text"]
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 150))
        painter.drawRoundedRect(chip, 4.0, 4.0)
        painter.setPen(QPen(QColor(255, 255, 255)))
        painter.setFont(self._title_font)
        painter.drawText(title_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        if self.unit():
            painter.setFont(self._font)
            painter.setPen(QPen(QColor(255, 255, 255, 215)))  # a little quieter than the title
            painter.drawText(layout["unit"], Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self.unit())
            painter.setPen(QPen(QColor(255, 255, 255)))
        gradient = QLinearGradient(QPointF(bar.left(), 0.0), QPointF(bar.right(), 0.0))
        for position, rgb in scheme(view.scheme).stops:
            r, g, b = (int(c) for c in (fade([rgb])[0] if view.stale else rgb))
            gradient.setColorAt(position, QColor(r, g, b))
        painter.setBrush(gradient)
        painter.setPen(QPen(QColor(255, 255, 255, 180), 1.0))
        painter.drawRect(bar)
        painter.setFont(self._font)
        painter.setPen(QPen(QColor(255, 255, 255)))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft, low)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignHCenter, mid)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignRight, high)


class _HoverTipKeeper(QObject):
    """Watches the image view's viewport (module docstring): answers Qt's tooltip request with the hover value while one is shown, and forgets the ROI under the
    cursor when the cursor leaves the image (Qt hides the tip then), so coming back to the same ROI shows its value again."""

    def __init__(self, display: SignalMapDisplay, parent: QObject) -> None:
        super().__init__(parent)
        self._display = display

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.ToolTip and self._display.hover_text():
            assert isinstance(event, QHelpEvent)
            self._display.show_hover_tip(event.globalPos())
            return True  # not to the scene, whose empty answer would hide the value
        if kind == QEvent.Type.Leave:
            self._display.forget_hover()
        return False


class SignalMapDisplay:
    """See the module docstring. ``redraw()``: the panel's forced ROI-overlay redraw. ``roi_at(x, y)``: the ROI whose sample aperture contains a display point.
    ``in_view(scene_pos)``: the point is over the image (not the axes)."""

    def __init__(
        self, plot: pg.PlotItem, widget: QWidget, redraw: Callable[[], None], roi_at: Callable[[float, float], int | None],
    ) -> None:
        self._plot = plot
        self._widget = widget
        self._redraw = redraw
        self._roi_at = roi_at
        self._view: SignalMapView | None = None
        self._legend_visible = True
        self._hover_enabled = True
        self._hovered: int | None = None
        self._hover_text = ""
        self._watched: set[int] = set()  # ids of the viewports `_HoverTipKeeper` watches
        self.legend = SignalMapLegendItem(plot.vb)

    # -- what the panel reads -------------------------------------------------------------------------------------------------

    def view(self) -> SignalMapView | None:
        return self._view

    def colors(self) -> Mapping[int, str] | None:
        """The colour of every ROI while the map is shown, else None (the ROIs' own colours)."""
        return self._view.colors if self._view is not None else None

    def revision(self) -> int | None:
        return self._view.revision if self._view is not None else None

    # -- driven by the owner --------------------------------------------------------------------------------------------------

    def set_view(self, view: SignalMapView | None) -> None:
        if view is self._view:
            return
        self._view = view
        self.legend.set_view(view, self._legend_visible)
        self.forget_hover()
        self._redraw()

    def set_legend_decimals(self, decimals: int) -> None:
        self.legend.set_decimals(decimals)

    def set_legend_visible(self, on: bool) -> None:
        self._legend_visible = bool(on)
        self.legend.set_view(self._view, self._legend_visible)

    def set_hover_enabled(self, on: bool) -> None:
        self._hover_enabled = bool(on)
        if not on and self._hovered is not None:
            self.forget_hover()
            QToolTip.hideText()

    # -- the hover text ---------------------------------------------------------------------------------------------------------

    def hover_text(self) -> str:
        """The value shown for the ROI under the cursor ("" when none is shown)."""
        return self._hover_text

    def forget_hover(self) -> None:
        """No ROI is under the cursor any more (the cursor left the image, or the map changed)."""
        self._hovered = None
        self._hover_text = ""

    def show_hover_tip(self, where: QPoint) -> None:
        QToolTip.showText(where, self._hover_text, self._widget, QRect(), HOVER_TIP_MS)

    def _watch_viewports(self) -> None:
        """Put `_HoverTipKeeper` on every view of the plot's scene (once each; the view exists only after the panel is built, hence here and not in __init__)."""
        scene = self._plot.scene()
        for view in scene.views() if scene is not None else ():
            viewport = view.viewport()
            if viewport is not None and id(viewport) not in self._watched:
                self._watched.add(id(viewport))
                viewport.installEventFilter(_HoverTipKeeper(self, viewport))

    def hover(self, scene_pos: object) -> None:
        """The cursor moved over the plot (scene coordinates): show the value of the ROI under it, once per ROI entered."""
        if self._view is None or not self._hover_enabled:
            return
        self._watch_viewports()
        vb = self._plot.vb
        roi_id = None
        over_legend = self.legend.isVisible() and self.legend.sceneBoundingRect().contains(scene_pos)  # type: ignore[arg-type]
        if not over_legend and vb.sceneBoundingRect().contains(scene_pos):  # type: ignore[arg-type]
            point = vb.mapSceneToView(scene_pos)
            roi_id = self._roi_at(float(point.x()), float(point.y()))
        if roi_id == self._hovered:
            return
        self._hovered = roi_id
        self._hover_text = self._view.describe(roi_id) if roi_id is not None else ""
        if self._hover_text:
            self.show_hover_tip(QCursor.pos())
        else:
            QToolTip.hideText()
