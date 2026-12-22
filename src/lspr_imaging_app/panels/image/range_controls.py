"""The slider ribbon's "Range" section (2026-12-04, maintainer request): a From - To for the cubes and for the wavelengths.

The icon opens a small floating panel (not a menu: a menu closes on any click outside it, and the sliders must stay usable) with the four
boxes. Each box has the whole dataset to choose from and an "all" icon clears its row. **Entering a box makes it the active one** (blue) and
moves the slider to its value; from then on **moving the slider on that axis writes its position into the box** (2026-12-19). The panel
closes with its tick button, Esc, or the Range icon again. While it is open both sliders show the range with a margin on each side
(`padded_bounds`: a start can still be dragged past the range it is meant to widen), rescale when the range changes (once the mouse button
is up, never under the pointer: `AxisWindow.set_limits`) and go back to the range when it closes. The Cube row is in the unit the Cube
axis shows: cube numbers, or the cubes' start times (H:MM:SS, typed the same way) in Time mode.

The range itself is `SelectionModule`'s (`selection/frame_range.py`): the sliders then show only that stretch, Play stays inside it, the
OME-Zarr tab can follow it, and the Sensorgram / Spectra open their view on it (`SensorgramPlot._follow_view_x`, `SpectraPlot._autoscale`: view only, no number changes). The
sliders' own right-click menu sets a start or an end to the position shown. An explicit jump outside (a click in a plot, "Go to
reference") still works: the slider reaches there while the selection is there. Not saved; another dataset starts with everything. The
scan follows the cube range only when ticked to (Analysis > Update menu).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QPoint, QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QValidator
from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QSpinBox, QToolButton, QVBoxLayout, QWidget

from lspr_ui import get_active_theme, load_tabler_icon, transparent_icon_button_stylesheet

from ...selection.cube_display_module import MODE_TIME, parse_elapsed_seconds
from ...selection.frame_range import Bounds, in_bounds, index_limits
from ...shortcuts import matches
from ..menu_icons import give_icon
from ..ribbon_fields import style_ribbon_number_field
from .canvas_tools import _BUTTON_SIZE, _ICON_SIZE

if TYPE_CHECKING:
    from .data_axis_slider import DataAxisSlider
    from .panel import ImagePanel

_ACTIVE_COLOR = "#38bdf8"  # the ribbon's tool blue


def range_icon(color: str, size: int = _ICON_SIZE * 2, ends: str = "both") -> QIcon:
    """A rail with ticks and a thick stretch of it held between two brackets: the Range, here and on the OME-Zarr tab. `ends` = "start" /
    "end" draws that bracket alone (the menu entries that set one end)."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24.0, size / 24.0)  # drawn on the Tabler icons' 24-unit grid
    faint = QColor(color)
    faint.setAlphaF(0.45)
    painter.setPen(QPen(faint, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawLine(2, 12, 4, 12)
    painter.drawLine(20, 12, 22, 12)
    for x in (2, 22):
        painter.drawLine(x, 17, x, 19)
    pen = QPen(QColor(color), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    if ends != "end":
        painter.drawPolyline(*(QPointF(x, y) for x, y in ((9, 5), (6, 5), (6, 19), (9, 19))))
    if ends != "start":
        painter.drawPolyline(*(QPointF(x, y) for x, y in ((15, 5), (18, 5), (18, 19), (15, 19))))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawRoundedRect(QRectF(8.5, 10.2, 7.0, 3.6), 1.2, 1.2)
    painter.end()
    return QIcon(pixmap)


def range_text(cubes: Sequence[int], wavelengths: Sequence[float], all_cubes: Sequence[int], all_wavelengths: Sequence[float]) -> str:
    return f"{len(cubes)} of {len(all_cubes)} cubes, {len(wavelengths)} of {len(all_wavelengths)} wavelengths."


PAD_FRACTION = 0.15  # the margin of the sliders while the Range panel is open: this share of the range's ticks ...
PAD_MIN_TICKS = 2  # ... but at least this many


def padded_bounds(values: Sequence[float], bounds: Bounds | None) -> Bounds | None:
    """`bounds` widened by a margin of ticks on each side (not past the first and last of the ascending `values`); None stays None."""
    limits = index_limits(values, bounds)
    if limits is None:
        return bounds
    pad = max(PAD_MIN_TICKS, round(PAD_FRACTION * (limits[1] - limits[0] + 1)))
    return values[max(limits[0] - pad, 0)], values[min(limits[1] + pad, len(values) - 1)]


def limit_slider(slider: DataAxisSlider, values: Sequence[float], bounds: Bounds | None) -> None:
    """Make `slider`, whose ticks are `values`, show only those inside `bounds`."""
    slider.axis_window().set_limits(index_limits(values, bounds))


def check_icon(color: str, size: int = _ICON_SIZE * 2) -> QIcon:
    """Tabler's "check" (a tick), drawn here: the Range panel's close button."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24.0, size / 24.0)
    painter.setPen(QPen(QColor(color), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawPolyline(*(QPointF(x, y) for x, y in ((5, 12), (10, 17), (20, 7))))
    painter.end()
    return QIcon(pixmap)


class ValueSpin(QSpinBox):
    """A box that steps through a list of values (cube numbers, wavelengths) and shows the value, not its position.

    `labels` is the text shown for each value (the cubes' start times in Time mode) and `keys` the number a typed text is matched to
    (the start seconds then); `parse` turns typed text into such a number (None = not a number). By default the label is the value and
    the key is the value itself."""

    entered = pyqtSignal()  # the box got the keyboard focus

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._values: list[float] = []
        self._labels: list[str] = []
        self._keys: list[float] = []
        self._parse: Callable[[str], float | None] = self._parse_number
        self._allowed = set("0123456789.,-")
        self.setKeyboardTracking(False)

    @staticmethod
    def _parse_number(text: str) -> float | None:
        try:
            return float(text.strip().replace(",", "."))
        except ValueError:
            return None

    def set_values(
        self, values: Sequence[float], current: float | None, labels: Sequence[str] | None = None, keys: Sequence[float | None] | None = None,
        parse: Callable[[str], float | None] | None = None,
    ) -> None:
        """Offer `values` (ascending) and show the one nearest to `current`, without announcing it."""
        self._values = list(values)
        self._labels = list(labels) if labels is not None else [f"{value:g}" for value in self._values]
        self._keys = [math.nan if key is None else float(key) for key in keys] if keys is not None else [float(value) for value in self._values]
        self._parse = parse if parse is not None else self._parse_number
        self._allowed = set("0123456789.,:-") if parse is not None else set("0123456789.,-")
        blocked = self.blockSignals(True)
        self.setRange(0, max(len(self._values) - 1, 0))
        if self._values and current is not None:
            self.setValue(self.index_near(current))
        self.blockSignals(blocked)
        self.lineEdit().setText(self.textFromValue(self.value()))  # the same position may now stand for another value

    def chosen(self) -> float | None:
        return self._values[self.value()] if self._values else None

    def index_near(self, value: float) -> int:
        """The position of the offered value nearest to `value` (a value in the offered units, not a key)."""
        return min(range(len(self._values)), key=lambda i: abs(self._values[i] - value))

    def _index_of_key(self, key: float) -> int:
        usable = [i for i, candidate in enumerate(self._keys) if not math.isnan(candidate)]
        return min(usable, key=lambda i: abs(self._keys[i] - key)) if usable else self.value()

    def textFromValue(self, index: int) -> str:  # Qt override
        return self._labels[index] if 0 <= index < len(self._labels) else ""

    def valueFromText(self, text: str) -> int:  # Qt override
        key = self._parse(text) if self._values else None
        return self.value() if key is None else self._index_of_key(key)

    def validate(self, text: str, position: int):  # Qt override
        stripped = text.strip()
        if not stripped:
            return QValidator.State.Intermediate, text, position
        if any(character not in self._allowed for character in stripped):
            return QValidator.State.Invalid, text, position
        return QValidator.State.Acceptable, text, position

    def focusInEvent(self, event) -> None:  # Qt override
        super().focusInEvent(event)
        self.entered.emit()


_ACTIVE_FIELD_RULE = " QAbstractSpinBox { background: rgba(56, 189, 248, 70); }"  # the field the slider writes into (the tool blue, `_ACTIVE_COLOR`)


class RangeRow:
    """One axis of the range panel: From, To and the "all" icon, in a grid row."""

    def __init__(
        self, panel: RangePanel, grid: QGridLayout, row: int, title: str, noun: str, widest: str, edited: Callable[[object, object], None],
    ) -> None:
        self._edited = edited
        self._panel = panel
        self._values: list[float] = []
        self._unit: tuple[Sequence[str] | None, Sequence[float | None] | None, Callable[[str], float | None] | None] = (None, None, None)
        self._following = False  # a slider move is being written into a box: do not move the slider back
        self.title = QLabel(title, panel)
        self.low, self.high = ValueSpin(panel), ValueSpin(panel)
        self._plain_style: dict[ValueSpin, str] = {}
        for spin, end in ((self.low, "First"), (self.high, "Last")):
            spin.setToolTip(f"{end} {noun} of the range. Click it, then move the slider to set it.")
            style_ribbon_number_field(spin, widest)
            self._plain_style[spin] = spin.styleSheet()
        self.low.valueChanged.connect(lambda _i: self._changed(self.low))
        self.high.valueChanged.connect(lambda _i: self._changed(self.high))
        for spin in (self.low, self.high):
            spin.entered.connect(lambda s=spin: self._entered(s))
        self.all_button = QToolButton(panel)
        self.all_button.setAutoRaise(True)
        self.all_button.setIconSize(QSize(_ICON_SIZE, _ICON_SIZE))
        self.all_button.setFixedSize(_BUTTON_SIZE, _BUTTON_SIZE)
        self.all_button.setToolTip(f"All {noun}s.")
        self.all_button.clicked.connect(self._take_all)
        for column, widget in enumerate((self.title, self.low, QLabel("to", panel), self.high, self.all_button)):
            grid.addWidget(widget, row, column)

    def set_state(
        self, values: Sequence[float], bounds: Bounds | None, labels: Sequence[str] | None = None, keys: Sequence[float | None] | None = None,
        parse: Callable[[str], float | None] | None = None,
    ) -> None:
        self._values = list(values)
        self._unit = (labels, keys, parse)  # kept for "all", which shows the same boxes with no range
        low, high = bounds if bounds is not None else ((self._values[0], self._values[-1]) if self._values else (None, None))
        self.low.set_values(self._values, low, labels, keys, parse)
        self.high.set_values(self._values, high, labels, keys, parse)
        for widget in (self.low, self.high):
            widget.setEnabled(bool(self._values))
        self.all_button.setEnabled(bounds is not None)

    def bounds(self) -> Bounds | None:
        """What the two boxes say; None when that is everything."""
        if not self._values or (self.low.value() == 0 and self.high.value() == len(self._values) - 1):
            return None
        return self.low.chosen(), self.high.chosen()

    def mark_active(self, spin: ValueSpin | None) -> None:
        """Colour `spin` as the box the slider writes into (None: neither of this row's boxes is)."""
        for box in (self.low, self.high):
            box.setStyleSheet(self._plain_style[box] + (_ACTIVE_FIELD_RULE if box is spin else ""))

    def follow(self, spin: ValueSpin, value: float) -> None:
        """The slider moved to `value`: `spin` takes it (and the range with it). The slider is not moved again."""
        if not self._values:
            return
        index = spin.index_near(value)
        if index == spin.value():
            return
        self._following = True
        try:
            spin.setValue(index)
        finally:
            self._following = False

    def _entered(self, spin: ValueSpin) -> None:
        self._panel.set_active(self, spin)
        self._edited(self.bounds(), spin.chosen())

    def _changed(self, spin: ValueSpin) -> None:
        other = self.high if spin is self.low else self.low
        if (spin is self.low) == (spin.value() > other.value()) and spin.value() != other.value():  # From passed To: it takes it along
            blocked = other.blockSignals(True)
            other.setValue(spin.value())
            other.blockSignals(blocked)
        self.all_button.setEnabled(self.bounds() is not None)
        self._edited(self.bounds(), None if self._following else spin.chosen())

    def _take_all(self) -> None:
        self.set_state(self._values, None, *self._unit)
        self._edited(None, None)


class RangePanel(QWidget):
    cubes_edited = pyqtSignal(object, object)  # (bounds | None, the value to show | None)
    wavelengths_edited = pyqtSignal(object, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(8, 6, 8, 6)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)
        self.cubes = RangeRow(self, grid, 0, "Cube (#)", "cube", "00:00:00", lambda b, v: self.cubes_edited.emit(b, v))
        self.wavelengths = RangeRow(self, grid, 1, "λ (nm)", "wavelength", "00000.0", lambda b, v: self.wavelengths_edited.emit(b, v))
        self._active: tuple[RangeRow, ValueSpin] | None = None
        self.refresh_theme()

    def active(self) -> tuple[RangeRow, ValueSpin] | None:
        """The box the slider writes into: the one entered last (None before one was entered, and after the panel closed)."""
        return self._active

    def set_active(self, row: RangeRow | None, spin: ValueSpin | None) -> None:
        self._active = None if row is None or spin is None else (row, spin)
        for each in (self.cubes, self.wavelengths):
            each.mark_active(spin if each is row else None)

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        for row in (self.cubes, self.wavelengths):
            row.all_button.setStyleSheet(transparent_icon_button_stylesheet(hover=theme.control_bg_hover))
            row.all_button.setIcon(load_tabler_icon("arrow-autofit-width", color=theme.text_primary, size=_ICON_SIZE * 2))


class RangeWindow(QFrame):
    """The floating panel: the boxes, a one-line hint and the tick button that closes it. A window of its own (a tool window owned by the
    Range button, so no phantom top-level), not a menu: clicks on the sliders must not close it."""

    shown = pyqtSignal()
    closed = pyqtSignal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("RangeWindow")
        self.panel = RangePanel(self)
        self._hint = QLabel("Click a box, then move the slider to set it.", self)
        self.ok_button = QToolButton(self)
        self.ok_button.setAutoRaise(True)
        self.ok_button.setIconSize(QSize(_ICON_SIZE, _ICON_SIZE))
        self.ok_button.setFixedSize(_BUTTON_SIZE, _BUTTON_SIZE)
        self.ok_button.setToolTip("Done: close the panel (Esc).")
        self.ok_button.clicked.connect(self.hide)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(8, 0, 8, 6)
        bottom.addWidget(self._hint, 1)
        bottom.addWidget(self.ok_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.panel)
        layout.addLayout(bottom)
        self.refresh_theme()

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        self.setStyleSheet(f"QFrame#RangeWindow {{ background: {theme.window_bg}; border: 1px solid {theme.control_border}; }}")
        self._hint.setStyleSheet(f"color: {theme.text_dim};")
        self.ok_button.setStyleSheet(transparent_icon_button_stylesheet(hover=theme.control_bg_hover))
        self.ok_button.setIcon(check_icon(theme.accent_green))
        self.panel.refresh_theme()

    def showEvent(self, event) -> None:  # Qt override
        super().showEvent(event)
        self.ok_button.setFocus()  # a box must not take the focus by itself: that would count as entering it
        self.shown.emit()

    def hideEvent(self, event) -> None:  # Qt override
        super().hideEvent(event)
        self.panel.set_active(None, None)
        self.closed.emit()

    def keyPressEvent(self, event) -> None:  # Qt override
        if matches(event, "range_panel.close"):
            self.hide()
            return
        super().keyPressEvent(event)


class RangeButton(QToolButton):
    """The Range section's icon: opens the floating panel with the boxes; blue while a range is set."""

    opening = pyqtSignal()  # the panel is about to show its boxes: fill them
    closed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAutoRaise(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setIconSize(QSize(_ICON_SIZE, _ICON_SIZE))
        self.setFixedSize(_BUTTON_SIZE, _BUTTON_SIZE)
        self._active = False
        self._window = RangeWindow(self)
        self.panel = self._window.panel
        self._window.shown.connect(self.opening)
        self._window.closed.connect(self.closed)
        self.clicked.connect(self._toggle)
        self.set_summary(False, "")
        self.refresh_theme()

    def is_active(self) -> bool:
        return self._active

    def is_open(self) -> bool:
        return self._window.isVisible()

    def close_panel(self) -> None:
        self._window.hide()

    def _toggle(self) -> None:
        if self._window.isVisible():
            self._window.hide()
            return
        self._window.adjustSize()
        origin = self.mapToGlobal(QPoint(0, 0))
        area = self.screen().availableGeometry()
        x = max(area.left(), min(origin.x(), area.right() - self._window.width()))
        y = origin.y() - self._window.height() - 4  # above the button (the ribbon sits at the bottom); below it when there is no room
        if y < area.top():
            y = origin.y() + self.height() + 4
        self._window.move(x, y)
        self._window.show()

    def set_summary(self, active: bool, text: str) -> None:
        self._active = active
        head = "Range: limit the sliders and Play to a stretch of cubes and wavelengths (the OME-Zarr tab, Sensorgram and Spectra can follow it)."
        self.setToolTip(f"{head}\n{text}" if active else f"{head}\nNo range set: everything.")
        self._refresh_icon()

    def _refresh_icon(self) -> None:
        self.setIcon(range_icon(_ACTIVE_COLOR if self._active else get_active_theme().text_primary))

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        self.setStyleSheet(transparent_icon_button_stylesheet(hover=theme.control_bg_hover))
        self._window.refresh_theme()
        self._refresh_icon()


class RangeLink(QObject):
    """Connects the ribbon's Range panel, the two sliders and the dataset. A child of the panel with methods as slots, so Qt drops the
    connections with the panel (the modules outlive it). Reads `_cube_slider`, `_wavelength_slider`, `_slider_ribbon`, `_dataset`,
    `_selection`, `_cube_display`; calls `_current_cube`."""

    def __init__(self, panel: ImagePanel) -> None:
        super().__init__(panel)
        self._panel = panel
        self._button = panel.navigation.slider_ribbon.range_button
        self._folder = ""  # of the dataset the range belongs to
        self._from_panel = False  # the range change in progress comes from the boxes: they already show it
        self._button.opening.connect(self._opened)
        self._button.closed.connect(self._closed)
        self._button.panel.cubes_edited.connect(self._cubes_edited)
        self._button.panel.wavelengths_edited.connect(self._wavelengths_edited)
        panel._selection.range_changed.connect(self._apply)
        panel._selection.cube_changed.connect(self._cube_moved)
        panel._selection.wavelength_changed.connect(self._wavelength_moved)
        panel._cube_display.mode_changed.connect(self._unit_changed)
        panel._dataset.dataset_loaded.connect(self._dataset_loaded)
        panel._dataset.dataset_cleared.connect(self._dataset_cleared)

    def slider_bounds(self, axis: str) -> Bounds | None:
        """What a slider limits itself to: the range; while the Range panel is open the range with a margin (`padded_bounds`), so the axis follows the
        range and a start or an end can still be dragged past it."""
        selection, dataset = self._panel._selection, self._panel._dataset
        if axis == "cube":
            bounds, values = selection.cube_range(), list(dataset.spectral_cubes())
        else:
            bounds, values = selection.wavelength_range(), list(dataset.wavelengths_for_cube(self._panel._current_cube()))
        return padded_bounds(values, bounds) if self._button.is_open() else bounds

    def _axes(self) -> tuple[list[int], list[float]]:
        return list(self._panel._dataset.spectral_cubes()), list(self._panel._dataset.wavelengths())

    def _opened(self) -> None:
        self._panel._selection.set_range_suspended(True)  # the slider gestures may leave the range while it is edited
        self._show_boxes()
        self._apply()  # both sliders show the range with its margin now

    def _closed(self) -> None:
        self._panel._selection.set_range_suspended(False)
        self._apply()  # the sliders show the range again

    def _show_boxes(self) -> None:
        """Fill the boxes: the cubes in the unit the Cube axis shows (numbers, or start times in Time mode)."""
        cubes, wavelengths = self._axes()
        selection, display, dataset = self._panel._selection, self._panel._cube_display, self._panel._dataset
        timed = display.effective_mode() == MODE_TIME
        labels = [display.label_for(cube) for cube in cubes]
        keys = [dataset.cube_start_seconds(cube) for cube in cubes] if timed else None
        panel = self._button.panel
        panel.cubes.title.setText(display.axis_title())
        panel.cubes.set_state(cubes, selection.cube_range(), labels, keys, parse_elapsed_seconds if timed else None)
        panel.wavelengths.set_state(wavelengths, selection.wavelength_range())

    def _unit_changed(self, _mode: str) -> None:
        if self._button.is_open():
            self._show_boxes()

    def _apply(self) -> None:
        panel, selection = self._panel, self._panel._selection
        cubes, wavelengths = self._axes()
        cube_bounds, wavelength_bounds = selection.cube_range(), selection.wavelength_range()
        limit_slider(panel.navigation.cube_slider, cubes, self.slider_bounds("cube"))
        limit_slider(panel.navigation.wavelength_slider, list(panel._dataset.wavelengths_for_cube(panel._current_cube())), self.slider_bounds("wavelength"))
        active = cube_bounds is not None or wavelength_bounds is not None
        inside_cubes = [c for c in cubes if in_bounds(c, cube_bounds)]
        inside_wavelengths = [w for w in wavelengths if in_bounds(w, wavelength_bounds)]
        self._button.set_summary(active, range_text(inside_cubes, inside_wavelengths, cubes, wavelengths) if active else "")
        if self._button.is_open() and not self._from_panel:  # changed elsewhere (the slider's right-click menu): the boxes follow
            self._show_boxes()

    def _cube_moved(self, cube: int) -> None:
        active = self._button.panel.active() if self._button.is_open() else None
        if active is not None and active[0] is self._button.panel.cubes:
            active[0].follow(active[1], cube)

    def _wavelength_moved(self, wavelength: float) -> None:
        active = self._button.panel.active() if self._button.is_open() else None
        if active is not None and active[0] is self._button.panel.wavelengths:
            active[0].follow(active[1], wavelength)

    def _cubes_edited(self, bounds: object, value: object) -> None:
        self._from_panel = True
        try:
            self._panel._selection.set_cube_range(bounds)
        finally:
            self._from_panel = False
        if value is not None:
            self._panel._selection.set_cube(int(value))

    def _wavelengths_edited(self, bounds: object, value: object) -> None:
        self._from_panel = True
        try:
            self._panel._selection.set_wavelength_range(bounds)
        finally:
            self._from_panel = False
        if value is not None:
            self._panel._selection.set_wavelength(float(value))

    def _dataset_loaded(self, dataset: object) -> None:
        folder = str(getattr(dataset, "folder", ""))
        if folder != self._folder:  # the same dataset opened again keeps its range
            self._folder = folder
            self._panel._selection.clear_ranges()
        self._apply()
        if self._button.is_open():
            self._show_boxes()

    def _dataset_cleared(self) -> None:
        self._folder = ""
        self._panel._selection.clear_ranges()
        self._apply()


def add_range_actions(menu: QMenu, panel: ImagePanel, slider: DataAxisSlider) -> None:
    """The slider right-click menu's "Range" submenu: start or end the range at the position shown, or take everything again. Only entries
    that would change something are offered; with none, no submenu."""
    selection, dataset = panel._selection, panel._dataset
    if slider is panel.navigation.cube_slider:
        values, current, bounds, store = list(dataset.spectral_cubes()), selection.current_cube(), selection.cube_range(), selection.set_cube_range
        label = panel._cube_display.label_for(current)  # in the unit the Cube axis shows (number or start time)
        shown, everything = (f"cube {current}" if label == str(current) else label), "All cubes in the range"
    else:
        values, current, bounds = list(dataset.wavelengths()), selection.current_wavelength(), selection.wavelength_range()
        store, shown, everything = selection.set_wavelength_range, f"{current:g} nm", "All wavelengths in the range"
    if not values:
        return
    low, high = bounds if bounds is not None else (values[0], values[-1])

    def whole(pair: tuple) -> tuple | None:
        return None if pair[0] <= values[0] and pair[1] >= values[-1] else pair

    start = whole((current, high if high >= current else values[-1]))
    end = whole((low if low <= current else values[0], current))
    entries: list[tuple[str, str, Callable[[], None]]] = []
    if start != bounds:
        entries.append((f"Start here ({shown})", "range_start", lambda: store(start)))
    if end != bounds:
        entries.append((f"End here ({shown})", "range_end", lambda: store(end)))
    if bounds is not None:
        entries.append((everything, "range_all", lambda: store(None)))
    if not entries:
        return
    menu.addSeparator()
    submenu = QMenu("Range", menu)  # one entry in the slider's menu, the three commands under it
    give_icon(menu.addMenu(submenu), "range_follow")
    for text, icon, action in entries:
        give_icon(submenu.addAction(text), icon).triggered.connect(action)
