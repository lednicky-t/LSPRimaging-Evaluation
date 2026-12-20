"""A "- 3 +" control for a number of decimals (2026-12-20, maintainer: the signal map's legend needed the control the Sensorgram's Guides menu already has).

Screen purpose: choose how many decimals a number is written with, inside a settings menu.
Main user actions: click - or + (one decimal fewer / more), or turn the mouse wheel over the control (up = more).
Layout: [-] 3 [+] in a row; a button is greyed at the end of the range.
Important states: the value is always inside `low`..`high`; `value_changed(int)` is emitted only when it really changes (never by the constructor).
Validation / errors: a value outside the range is brought inside it, nothing is refused.

It holds the number and nothing else: what the number means (the legend's decimals) and where it is remembered belong to the owner. The Sensorgram's Guides
menu (`sensorgram/guide_controls.py`) has its own copy of the same look, whose number lives in the plot-axes module; it can move to this widget when touched.
"""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QToolButton, QWidget

from .menu_icons import menu_icon

_NOTCH = 120  # `QWheelEvent.angleDelta` units of one notch of a mouse wheel


class DecimalsStepper(QWidget):
    value_changed = pyqtSignal(int)

    def __init__(self, low: int, high: int, value: int, tip: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._low, self._high = int(low), int(high)
        self._value = min(self._high, max(self._low, int(value)))
        self._wheel_delta = 0
        self.fewer = QToolButton(self)
        self.more = QToolButton(self)
        self.text = QLabel(str(self._value), self)
        self.text.setMinimumWidth(14)
        for button, by in ((self.fewer, -1), (self.more, +1)):
            button.setAutoRaise(True)
            button.clicked.connect(lambda _checked=False, step=by: self.step(step))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        for widget in (self.fewer, self.text, self.more):
            layout.addWidget(widget)
        self.setToolTip(tip)
        for widget in (self.fewer, self.more, self.text):
            widget.setToolTip(tip)
        self.refresh_theme()
        self._sync()

    def value(self) -> int:
        return self._value

    def set_value(self, value: int) -> None:
        """Show `value` (kept inside the range). Emits `value_changed` only when this changes the number."""
        value = min(self._high, max(self._low, int(value)))
        if value == self._value:
            return
        self._value = value
        self._sync()
        self.value_changed.emit(value)

    def step(self, by: int) -> None:
        """One decimal more (+1) or fewer (-1)."""
        self.set_value(self._value + by)

    def refresh_theme(self) -> None:
        self.fewer.setIcon(menu_icon("decimals_fewer"))
        self.more.setIcon(menu_icon("decimals_more"))

    def wheelEvent(self, event: QWheelEvent) -> None:  # Qt's name
        """A smooth wheel or a touch pad sends many small deltas: they are added up until a whole notch is reached."""
        self._wheel_delta += event.angleDelta().y()
        notches = int(self._wheel_delta / _NOTCH)
        if notches:
            self._wheel_delta -= notches * _NOTCH
            self.step(notches)
        event.accept()

    def _sync(self) -> None:
        self.text.setText(str(self._value))
        self.fewer.setEnabled(self._value > self._low)
        self.more.setEnabled(self._value < self._high)
