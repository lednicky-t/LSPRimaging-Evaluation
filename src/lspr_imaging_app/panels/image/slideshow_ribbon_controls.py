"""The two slideshow controls that sit next to Play on the slider ribbon (maintainer request;
before, both lived in the settings pop-out):

- ``SlideshowModeButton``: what the show steps through, a menu of five icons (no cube drawn in them any more: every mode
  steps through cubes) - a cube, a lambda, the ROI display icon, a mask and a warning triangle (the Mask scan's pointers).
  The button's face is the icon of the chosen mode. Each icon wears the colour of what it steps through
  (`mark_colors.py`: the same colour as the slider handle / row marks).
- ``SlideshowSpeedButton``: the pace as plain text, in one of two timings: the measurement time times a multiplier (``1x``,
  ``2x``, ``5x``, ``10x``, ``20x``) or a fixed rate (``5 fps`` ... ``40 fps``). A click goes to the next value of the timing
  shown and from the fastest back to the slowest; the wheel goes faster (up) or slower (down) and stops at both ends. A right
  click opens a menu with both lists: picking an entry there is the way to switch the timing (also in the settings pop-out).

Display only: a choice leaves as a signal; the ribbon stores it in its ``SlideshowSettings`` and announces it.
"""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QIcon
from PyQt6.QtWidgets import QMenu, QToolButton, QWidget

from lspr_ui import get_active_theme, load_tabler_icon, transparent_icon_button_stylesheet

from ..icon_button_style import open_menu_on_right_click
from ..menu_icons import give_persistent_icon
from .canvas_tools import _BUTTON_SIZE, _ICON_SIZE
from .mark_colors import EVENT_COLOR, MASK_COLOR, cube_color, roi_color, wavelength_color
from .roi_icons import display_icon
from .roi_overlay_controls import SAMPLE_ON_COLOR
from .slideshow import (
    FPS_CHOICES,
    MODE_ALL,
    MODE_EVENTS,
    MODE_MASK_STATES,
    MODE_ONE_WAVELENGTH,
    MODE_ROI_STATES,
    SPEEDS,
    TIMING_FPS,
    TIMING_MEASUREMENT,
)

_RENDER = _ICON_SIZE * 2
_WHEEL_NOTCH = 120  # angleDelta units of one wheel notch

# (mode, menu text, what it does) in the menu's order.
MODES = (
    (MODE_ONE_WAVELENGTH, "Cubes", "Step through the cubes on the wavelength shown now."),
    (MODE_ALL, "Wavelengths", "Step through every wavelength of a cube, then the next cube."),
    (
        MODE_ROI_STATES,
        "ROI layout changes",
        "Step through the ROI row's marks (where the ROI layout changes) on the wavelength shown now.",
    ),
    (
        MODE_MASK_STATES,
        "Mask changes",
        "Step through the cubes with a mark on the Mask row (a mask of their own) on the wavelength shown now.",
    ),
    (
        MODE_EVENTS,
        "Scan pointers",
        "Step through the cubes with a pointer of the Mask scan (something dark that crossed the field) on the wavelength shown now.",
    ),
)
_TEXT = {mode: (label, description) for mode, label, description in MODES}


def mode_icon(mode: str) -> QIcon:
    """The icon of a slideshow mode, in the colour of what it steps through."""
    if mode == MODE_ROI_STATES:  # the ROI display menu's icon: a pink circle in a ring, the ring in the ROI row's colour
        return display_icon(SAMPLE_ON_COLOR, roi_color())
    name, color = {
        MODE_ONE_WAVELENGTH: ("cube", cube_color()),
        MODE_ALL: ("lambda", wavelength_color()),
        MODE_MASK_STATES: ("mask", MASK_COLOR),
        MODE_EVENTS: ("alert-triangle", EVENT_COLOR),
    }[mode]
    return load_tabler_icon(name, color=color, size=_RENDER)


class SlideshowModeButton(QToolButton):
    mode_chosen = pyqtSignal(str)  # a click on a menu entry (not a programmatic set_mode)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAutoRaise(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setIconSize(QSize(_ICON_SIZE, _ICON_SIZE))
        self.setFixedSize(_BUTTON_SIZE, _BUTTON_SIZE)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._mode = MODE_ALL
        self._menu = QMenu(self)
        self._menu.setToolTipsVisible(True)
        group = QActionGroup(self)
        group.setExclusive(True)
        self._actions: dict[str, QAction] = {}
        for mode, label, description in MODES:
            action = self._menu.addAction(label)
            action.setCheckable(True)
            action.setToolTip(description)
            group.addAction(action)
            action.triggered.connect(lambda _checked=False, m=mode: self.mode_chosen.emit(m))
            self._actions[mode] = action
        self.setMenu(self._menu)
        open_menu_on_right_click(self)
        self.set_mode(self._mode)

    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        """Show *mode* (does not emit)."""
        if mode not in self._actions:
            return
        self._mode = mode
        self._actions[mode].setChecked(True)
        self.setIcon(mode_icon(mode))
        label, description = _TEXT[mode]
        self.setToolTip(f"Play steps through: {label}. {description} Click to choose.")

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        self.setStyleSheet(
            transparent_icon_button_stylesheet(hover=theme.control_bg_hover)
            + "QToolButton::menu-indicator { image: none; width: 0px; }"
        )
        for mode, action in self._actions.items():
            action.setIcon(mode_icon(mode))
        self.set_mode(self._mode)


def pace_text(timing: str, value: int) -> str:
    """The text of a pace: ``5x`` (times the measurement time) or ``20 fps``."""
    return f"{value} fps" if timing == TIMING_FPS else f"{value}x"


_CHOICES = {TIMING_MEASUREMENT: SPEEDS, TIMING_FPS: FPS_CHOICES}
_TOOLTIPS = {
    TIMING_MEASUREMENT: (
        "Speed, times the measurement time. 1x is the experiment's own time: in the Wavelengths mode the average time between "
        "two wavelengths, in the other modes (a step is a cube) the time one cube's wavelengths took. Without timing data "
        "a step lasts 0.5 s."
    ),
    TIMING_FPS: (
        "Speed, in frames (steps) per second, the same for every mode and dataset. A slow image shows fewer, never a backlog."
    ),
}
_HOW = " Click: the next speed, from the fastest back to the slowest. Scroll: faster (up) or slower (down). Right-click: switch between measurement time (x) and frames per second (fps)."


class SlideshowSpeedButton(QToolButton):
    pace_chosen = pyqtSignal(str, int)  # (timing, value): a click, a wheel turn or a menu pick (not a programmatic set_pace)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAutoRaise(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.setFixedHeight(_BUTTON_SIZE)
        widest = max(self.fontMetrics().horizontalAdvance(pace_text(t, v)) for t, values in _CHOICES.items() for v in values)
        self.setFixedWidth(max(_BUTTON_SIZE, widest + 14))
        self._timing = TIMING_MEASUREMENT
        self._values = {TIMING_MEASUREMENT: SPEEDS[0], TIMING_FPS: FPS_CHOICES[1]}  # the value of each timing, kept while the other is used
        self._wheel_remainder = 0
        self.clicked.connect(self._cycle)

        # The right-click menu: both lists, one exclusive group (a pick there also switches the timing).
        self._menu = QMenu(self)
        group = QActionGroup(self)
        group.setExclusive(True)
        self._actions: dict[tuple[str, int], QAction] = {}
        for timing, title, icon_key in (
            (TIMING_MEASUREMENT, "Measurement time", "slideshow_measurement_time"),
            (TIMING_FPS, "Frames per second", "slideshow_fps"),
        ):
            self._menu.addSection(title)
            for value in _CHOICES[timing]:
                action = self._menu.addAction(pace_text(timing, value))
                action.setCheckable(True)
                give_persistent_icon(action, icon_key)
                group.addAction(action)
                action.triggered.connect(lambda _checked=False, t=timing, v=value: self._choose(t, v))
                self._actions[(timing, value)] = action
        self._show()

    # -- state ----------------------------------------------------------------------

    def timing(self) -> str:
        return self._timing

    def value(self) -> int:
        """The pace shown: a multiplier (measurement timing) or steps per second (fps timing)."""
        return self._values[self._timing]

    def set_pace(self, timing: str, speed: int, fps: int) -> None:
        """Show *timing* with its value; *speed* and *fps* are both kept for when the other timing is picked (does not emit)."""
        self._timing = timing if timing in _CHOICES else TIMING_MEASUREMENT
        self._values = {TIMING_MEASUREMENT: speed, TIMING_FPS: fps}
        self._show()

    def _show(self) -> None:
        self.setText(pace_text(self._timing, self.value()))
        self.setToolTip(_TOOLTIPS[self._timing] + _HOW)
        action = self._actions.get((self._timing, self.value()))
        if action is not None:
            action.setChecked(True)

    # -- gestures -------------------------------------------------------------------

    def _choose(self, timing: str, value: int) -> None:
        if (timing, value) != (self._timing, self.value()):
            self._timing = timing
            self._values[timing] = value
            self._show()
            self.pace_chosen.emit(timing, value)
        else:
            self._show()  # re-check the entry (a pick of the checked entry would otherwise leave none checked)

    def _index(self) -> int:
        choices = _CHOICES[self._timing]
        return choices.index(self.value()) if self.value() in choices else 0

    def _cycle(self) -> None:
        choices = _CHOICES[self._timing]
        self._choose(self._timing, choices[(self._index() + 1) % len(choices)])

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.RightButton and self.isEnabled():
            self._menu.popup(self.mapToGlobal(self.rect().bottomLeft()))  # below the button, as the other ribbon menus
            event.accept()
            return
        super().mousePressEvent(event)

    def wheelEvent(self, event) -> None:  # type: ignore[override]
        self._wheel_remainder += event.angleDelta().y()
        notches = int(self._wheel_remainder / _WHEEL_NOTCH)  # towards zero: 119 units is not a notch yet
        if notches:
            self._wheel_remainder -= notches * _WHEEL_NOTCH
            choices = _CHOICES[self._timing]
            self._choose(self._timing, choices[min(max(self._index() + notches, 0), len(choices) - 1)])  # stops at both ends
        event.accept()

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        self.setStyleSheet(
            transparent_icon_button_stylesheet(hover=theme.control_bg_hover)
            + f"QToolButton {{ color: {theme.text_primary}; }}"
        )
