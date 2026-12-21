"""What the user does to the scale bar on the image (2026-12-21): its right-click menu, the double-click that switches the units, and remembering its look.

Right-click menu (only what can be done now is offered):

    Length  [-]  20 µm  [+]     the next shorter / longer round length (1, 2, 5, 10 ...); from then on it no longer follows the zoom
    Automatic length            back to a length that suits the zoom
    Show in pixels / micrometers    (a double-click on the scale bar does the same)
    Colour...
    Reset position              after it was dragged
    Hide scale bar

Pixels and micrometers each keep a length of their own: a bar set to 20 µm says nothing about how many pixels to show. Place, lengths and colour are UI state
(the same for every dataset); units and shown / hidden stay in `GeometryModule`, saved with the session.
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QObject, QPoint, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QMenu, QToolButton, QWidget, QWidgetAction

from ...image_tools.geometry.module import GeometryModule
from ...storage.ui_state_keys import IMAGE_SCALE_BAR_COLOR, IMAGE_SCALE_BAR_LENGTH, IMAGE_SCALE_BAR_PLACE, read
from ..menu_icons import give_icon, menu_icon
from ..ui_state import UiStateStore
from .movable_decoration import Anchor
from .scale_bar_controls import ScaleBarControls
from .scale_bar_overlay import ScaleBarItem

NO_CALIBRATION = "Scale bar: micrometers need a calibration (Image tools > Measure)."


class ScaleBarActions(QObject):
    def __init__(
        self, item: ScaleBarItem, geometry: GeometryModule, controls: ScaleBarControls, notify: Callable[[str], None], parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._item = item
        self._geometry = geometry
        self._controls = controls
        self._notify = notify
        self._parent = parent
        self._store: UiStateStore | None = None
        self._open_menu: QMenu | None = None
        item.double_clicked.connect(self.toggle_units)
        item.context_requested.connect(self._popup)
        item.moved.connect(lambda anchor: self._save(IMAGE_SCALE_BAR_PLACE.key, anchor.to_payload() if anchor is not None else None))

    def restore(self, store: UiStateStore) -> None:
        """Put the colour, the place and the lengths back as last left, and keep saving them from here on."""
        color = QColor(str(store.get(IMAGE_SCALE_BAR_COLOR.key) or ""))
        if color.isValid():
            self._item.set_color(color)
            self._controls.set_color(color)
        self._item.set_anchor(Anchor.from_payload(read(store, IMAGE_SCALE_BAR_PLACE)))
        for unit, key in IMAGE_SCALE_BAR_LENGTH.items():
            self._item.set_fixed_length(unit, read(store, key))  # type: ignore[arg-type]
        self._store = store

    def set_color(self, color: QColor) -> None:
        self._item.set_color(color)
        self._save(IMAGE_SCALE_BAR_COLOR.key, color.name())

    def toggle_units(self) -> None:
        if not self._geometry.can_display_micrometers():
            self._notify(NO_CALIBRATION)
            return
        self._geometry.set_display_units("px" if self._geometry.settings().display_units == "um" else "um")

    def step_length(self, by: int) -> None:
        self._item.step_length(by)
        self._save_length()

    def automatic_length(self) -> None:
        self._item.set_fixed_length(self._item.unit(), None)
        self._save_length()

    # -- the menu -----------------------------------------------------------------------------------------------------------------

    def menu(self) -> QMenu:
        menu = QMenu(self._parent)
        row = QWidget(menu)
        shorter, longer, value = QToolButton(row), QToolButton(row), QLabel(row)
        self._lay_out_length_row(row, shorter, value, longer)
        entry = QWidgetAction(menu)
        entry.setDefaultWidget(row)
        menu.addAction(entry)
        automatic = give_icon(menu.addAction("Automatic length"), "reset")
        automatic.triggered.connect(lambda _c=False: self.automatic_length())

        def sync() -> None:
            value.setText(self._item.label())
            shorter.setEnabled(self._item.can_step(-1))
            longer.setEnabled(self._item.can_step(+1))
            automatic.setVisible(self._item.fixed_length(self._item.unit()) is not None)

        for button, by in ((shorter, -1), (longer, +1)):  # the menu stays open: several steps in a row
            button.clicked.connect(lambda _c=False, by=by: (self.step_length(by), sync()))
        sync()
        menu.addSeparator()
        if self._geometry.can_display_micrometers():
            text = "Show in pixels" if self._geometry.settings().display_units == "um" else "Show in micrometers"
            give_icon(menu.addAction(text), "scale_units").triggered.connect(lambda _c=False: self.toggle_units())
        give_icon(menu.addAction("Colour..."), "colour").triggered.connect(lambda _c=False: self._controls.choose_color())
        if self._item.anchor() is not None:
            give_icon(menu.addAction("Reset position"), "reset_position").triggered.connect(lambda _c=False: self._item.reset_place())
        give_icon(menu.addAction("Hide scale bar"), "hide").triggered.connect(lambda _c=False: self._controls.set_visible(False))
        return menu

    @staticmethod
    def _lay_out_length_row(row: QWidget, shorter: QToolButton, value: QLabel, longer: QToolButton) -> None:
        for widget, name in ((shorter, "shorter"), (value, "value"), (longer, "longer")):
            widget.setObjectName(name)
        shorter.setIcon(menu_icon("decimals_fewer"))
        shorter.setToolTip("Shorter scale bar. It then keeps this length while you zoom.")
        longer.setIcon(menu_icon("decimals_more"))
        longer.setToolTip("Longer scale bar. It then keeps this length while you zoom.")
        for button in (shorter, longer):
            button.setAutoRaise(True)
        value.setMinimumWidth(value.fontMetrics().horizontalAdvance("5000 px "))  # the row does not jump while stepping
        value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)
        layout.addWidget(QLabel("Length", row))
        layout.addStretch(1)
        for widget in (shorter, value, longer):
            layout.addWidget(widget)

    def _popup(self, where: QPoint) -> None:
        menu = self.menu()
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._open_menu = menu  # a menu without a reference would be collected while open
        menu.popup(where)

    # -- remembering --------------------------------------------------------------------------------------------------------------

    def _save_length(self) -> None:
        unit = self._item.unit()
        self._save(IMAGE_SCALE_BAR_LENGTH[unit].key, self._item.fixed_length(unit))

    def _save(self, key: str, value: object) -> None:
        if self._store is not None:
            self._store.set(key, value)
