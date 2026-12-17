"""The slider ribbon's "Range" section (2026-12-04, maintainer request): a From - To for the cubes and for the wavelengths.

The icon opens a menu with the four boxes; each box has the whole dataset to choose from, an "all" icon clears its row, and entering a box
or changing it moves the slider to that position, so the image shows what the range starts or ends with. The sliders' own right-click menu
sets a start or an end to the position shown. The range itself is `SelectionModule`'s (`selection/frame_range.py`): the sliders then show
only that stretch, Play stays inside it, and the OME-Zarr tab can follow it. An explicit jump outside (a click in a plot, "Go to reference")
still works: the slider reaches there while the selection is there. Not saved; another dataset starts with everything. The scan follows the
cube range only when ticked to (Analysis > Update menu).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QValidator
from PyQt6.QtWidgets import QGridLayout, QLabel, QMenu, QSpinBox, QToolButton, QWidget, QWidgetAction

from lspr_ui import get_active_theme, load_tabler_icon, transparent_icon_button_stylesheet

from ...selection.frame_range import Bounds, in_bounds, index_limits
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


def limit_slider(slider: DataAxisSlider, values: Sequence[float], bounds: Bounds | None) -> None:
    """Make `slider`, whose ticks are `values`, show only those inside `bounds`."""
    slider.axis_window().set_limits(index_limits(values, bounds))


class ValueSpin(QSpinBox):
    """A box that steps through a list of values (cube numbers, wavelengths) and shows the value, not its position."""

    entered = pyqtSignal()  # the box got the keyboard focus

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._values: list[float] = []
        self.setKeyboardTracking(False)

    def set_values(self, values: Sequence[float], current: float | None) -> None:
        """Offer `values` (ascending) and show the one nearest to `current`, without announcing it."""
        self._values = list(values)
        blocked = self.blockSignals(True)
        self.setRange(0, max(len(self._values) - 1, 0))
        if self._values and current is not None:
            self.setValue(self._nearest(current))
        self.blockSignals(blocked)
        self.lineEdit().setText(self.textFromValue(self.value()))  # the same position may now stand for another value

    def chosen(self) -> float | None:
        return self._values[self.value()] if self._values else None

    def _nearest(self, value: float) -> int:
        return min(range(len(self._values)), key=lambda i: abs(self._values[i] - value))

    def textFromValue(self, index: int) -> str:  # Qt override
        return f"{self._values[index]:g}" if 0 <= index < len(self._values) else ""

    def valueFromText(self, text: str) -> int:  # Qt override
        try:
            return self._nearest(float(text.replace(",", "."))) if self._values else 0
        except ValueError:
            return self.value()

    def validate(self, text: str, position: int):  # Qt override
        stripped = text.strip().replace(",", ".")
        if not stripped:
            return QValidator.State.Intermediate, text, position
        try:
            float(stripped)
        except ValueError:
            return QValidator.State.Invalid, text, position
        return QValidator.State.Acceptable, text, position

    def focusInEvent(self, event) -> None:  # Qt override
        super().focusInEvent(event)
        self.entered.emit()


class RangeRow:
    """One axis of the range panel: From, To and the "all" icon, in a grid row."""

    def __init__(self, panel: RangePanel, grid: QGridLayout, row: int, title: str, noun: str, edited: Callable[[object, object], None]) -> None:
        self._edited = edited
        self._values: list[float] = []
        self.low, self.high = ValueSpin(panel), ValueSpin(panel)
        for spin, end in ((self.low, "First"), (self.high, "Last")):
            spin.setToolTip(f"{end} {noun} of the range. The slider moves to it.")
            style_ribbon_number_field(spin, "00000.0")
        self.low.valueChanged.connect(lambda _i: self._changed(self.low))
        self.high.valueChanged.connect(lambda _i: self._changed(self.high))
        for spin in (self.low, self.high):
            spin.entered.connect(lambda s=spin: self._edited(self.bounds(), s.chosen()))
        self.all_button = QToolButton(panel)
        self.all_button.setAutoRaise(True)
        self.all_button.setIconSize(QSize(_ICON_SIZE, _ICON_SIZE))
        self.all_button.setFixedSize(_BUTTON_SIZE, _BUTTON_SIZE)
        self.all_button.setToolTip(f"All {noun}s.")
        self.all_button.clicked.connect(self._take_all)
        for column, widget in enumerate((QLabel(title, panel), self.low, QLabel("to", panel), self.high, self.all_button)):
            grid.addWidget(widget, row, column)

    def set_state(self, values: Sequence[float], bounds: Bounds | None) -> None:
        self._values = list(values)
        low, high = bounds if bounds is not None else ((self._values[0], self._values[-1]) if self._values else (None, None))
        self.low.set_values(self._values, low)
        self.high.set_values(self._values, high)
        for widget in (self.low, self.high):
            widget.setEnabled(bool(self._values))
        self.all_button.setEnabled(bounds is not None)

    def bounds(self) -> Bounds | None:
        """What the two boxes say; None when that is everything."""
        if not self._values or (self.low.value() == 0 and self.high.value() == len(self._values) - 1):
            return None
        return self.low.chosen(), self.high.chosen()

    def _changed(self, spin: ValueSpin) -> None:
        other = self.high if spin is self.low else self.low
        if (spin is self.low) == (spin.value() > other.value()) and spin.value() != other.value():  # From passed To: it takes it along
            blocked = other.blockSignals(True)
            other.setValue(spin.value())
            other.blockSignals(blocked)
        self.all_button.setEnabled(self.bounds() is not None)
        self._edited(self.bounds(), spin.chosen())

    def _take_all(self) -> None:
        self.set_state(self._values, None)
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
        self.cubes = RangeRow(self, grid, 0, "Cube #", "cube", lambda b, v: self.cubes_edited.emit(b, v))
        self.wavelengths = RangeRow(self, grid, 1, "λ (nm)", "wavelength", lambda b, v: self.wavelengths_edited.emit(b, v))
        self.refresh_theme()

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        for row in (self.cubes, self.wavelengths):
            row.all_button.setStyleSheet(transparent_icon_button_stylesheet(hover=theme.control_bg_hover))
            row.all_button.setIcon(load_tabler_icon("arrow-autofit-width", color=theme.text_primary, size=_ICON_SIZE * 2))


class RangeButton(QToolButton):
    """The Range section's icon: opens the menu with the boxes; blue while a range is set."""

    opening = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAutoRaise(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setIconSize(QSize(_ICON_SIZE, _ICON_SIZE))
        self.setFixedSize(_BUTTON_SIZE, _BUTTON_SIZE)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._active = False
        self._menu = QMenu(self)
        self.panel = RangePanel(self._menu)
        holder = QWidgetAction(self._menu)
        holder.setDefaultWidget(self.panel)
        self._menu.addAction(holder)
        self._menu.aboutToShow.connect(self.opening)
        self.setMenu(self._menu)
        self.set_summary(False, "")
        self.refresh_theme()

    def is_active(self) -> bool:
        return self._active

    def set_summary(self, active: bool, text: str) -> None:
        self._active = active
        head = "Range: limit the sliders and Play to a stretch of cubes and wavelengths (the OME-Zarr tab can follow it)."
        self.setToolTip(f"{head}\n{text}" if active else f"{head}\nNo range set: everything.")
        self._refresh_icon()

    def _refresh_icon(self) -> None:
        self.setIcon(range_icon(_ACTIVE_COLOR if self._active else get_active_theme().text_primary))

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        self.setStyleSheet(transparent_icon_button_stylesheet(hover=theme.control_bg_hover) + "QToolButton::menu-indicator { image: none; width: 0px; }")
        self.panel.refresh_theme()
        self._refresh_icon()


class RangeLink(QObject):
    """Connects the ribbon's Range menu, the two sliders and the dataset. A child of the panel with methods as slots, so Qt drops the
    connections with the panel (the modules outlive it). Reads `_cube_slider`, `_wavelength_slider`, `_slider_ribbon`, `_dataset`,
    `_selection`; calls `_current_cube`."""

    def __init__(self, panel: ImagePanel) -> None:
        super().__init__(panel)
        self._panel = panel
        self._button = panel._slider_ribbon.range_button
        self._folder = ""  # of the dataset the range belongs to
        self._button.opening.connect(self._show_boxes)
        self._button.panel.cubes_edited.connect(self._cubes_edited)
        self._button.panel.wavelengths_edited.connect(self._wavelengths_edited)
        panel._selection.range_changed.connect(self._apply)
        panel._dataset.dataset_loaded.connect(self._dataset_loaded)
        panel._dataset.dataset_cleared.connect(self._dataset_cleared)

    def _axes(self) -> tuple[list[int], list[float]]:
        return list(self._panel._dataset.spectral_cubes()), list(self._panel._dataset.wavelengths())

    def _show_boxes(self) -> None:
        cubes, wavelengths = self._axes()
        self._button.panel.cubes.set_state(cubes, self._panel._selection.cube_range())
        self._button.panel.wavelengths.set_state(wavelengths, self._panel._selection.wavelength_range())

    def _apply(self) -> None:
        panel, selection = self._panel, self._panel._selection
        cubes, wavelengths = self._axes()
        cube_bounds, wavelength_bounds = selection.cube_range(), selection.wavelength_range()
        limit_slider(panel._cube_slider, cubes, cube_bounds)
        limit_slider(panel._wavelength_slider, list(panel._dataset.wavelengths_for_cube(panel._current_cube())), wavelength_bounds)
        active = cube_bounds is not None or wavelength_bounds is not None
        inside_cubes = [c for c in cubes if in_bounds(c, cube_bounds)]
        inside_wavelengths = [w for w in wavelengths if in_bounds(w, wavelength_bounds)]
        self._button.set_summary(active, range_text(inside_cubes, inside_wavelengths, cubes, wavelengths) if active else "")

    def _cubes_edited(self, bounds: object, value: object) -> None:
        self._panel._selection.set_cube_range(bounds)
        if value is not None:
            self._panel._selection.set_cube(int(value))

    def _wavelengths_edited(self, bounds: object, value: object) -> None:
        self._panel._selection.set_wavelength_range(bounds)
        if value is not None:
            self._panel._selection.set_wavelength(float(value))

    def _dataset_loaded(self, dataset: object) -> None:
        folder = str(getattr(dataset, "folder", ""))
        if folder != self._folder:  # the same dataset opened again keeps its range
            self._folder = folder
            self._panel._selection.clear_ranges()
        self._apply()

    def _dataset_cleared(self) -> None:
        self._folder = ""
        self._panel._selection.clear_ranges()
        self._apply()


def add_range_actions(menu: QMenu, panel: ImagePanel, slider: DataAxisSlider) -> None:
    """The slider right-click menu's range entries: start or end the range at the position shown, or take everything again. Only entries
    that would change something are offered."""
    selection, dataset = panel._selection, panel._dataset
    if slider is panel._cube_slider:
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
    menu.addSeparator()
    if start != bounds:
        give_icon(menu.addAction(f"Range starts here ({shown})"), "range_start").triggered.connect(lambda: store(start))
    if end != bounds:
        give_icon(menu.addAction(f"Range ends here ({shown})"), "range_end").triggered.connect(lambda: store(end))
    if bounds is not None:
        give_icon(menu.addAction(everything), "range_all").triggered.connect(lambda: store(None))
