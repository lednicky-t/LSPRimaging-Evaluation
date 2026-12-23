"""The selection brush's pop-up (right-click the brush button, like the wand's settings): its kind and its size.

**Kind** (`BrushKind`): two icon buttons, one checked, like the wand's methods. Freehand paints the drag's path; Straight lines places a line
corner by corner (click, click, double-click or Enter: `area_selection_tool.py`). The wheel over the brush button switches the kind too
(`cycle_kind`); the button's icon shows it. Remembered across restarts (`bind_ui_state`).

**Size**: `MaskSettings.brush_size_px` (the Mask tab's old Draw tool had the same field), so it is saved with the session and a
session that had a brush size keeps it. The brush paints into the *selection*, not the mask: turning the selection into mask pixels is
the Mask tab's Add / Replace selection.
"""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import QFormLayout, QHBoxLayout, QSpinBox, QToolButton, QWidget

from lspr_ui import GuiTheme, get_active_theme, load_tabler_icon

from ...image_tools import MaskModule
from ...image_tools.brush_stroke import BrushKind
from ...storage.ui_state_keys import SELECTION_BRUSH_KIND
from ..mask_tool_settings import push_tool_settings
from ..ribbon_icon_size import BUTTON_SIZE, ICON_SIZE
from ..ui_state import UiStateStore
from .selection_by_value import ICON_CHOICE_STYLE

KIND_ICONS = {BrushKind.FREEHAND: "pencil", BrushKind.LINES: "pencil-straight-line"}  # the pop-up's buttons and the toolbar's brush button
KIND_LABELS = {BrushKind.FREEHAND: "Freehand", BrushKind.LINES: "Straight lines"}
KIND_TIPS = {
    BrushKind.FREEHAND: "drag on the image to paint along the mouse's path (a click is one stamp).",
    BrushKind.LINES: "click for the start and for each corner; double-click or Enter finishes the line. Ctrl: 15-degree steps; Backspace: "
    "remove the last corner; Esc: drop the line.",
}
_KIND_ORDER = (BrushKind.FREEHAND, BrushKind.LINES)
_RENDER_SIZE = ICON_SIZE * 2
_STROKE_WIDTH = 2.1


class BrushSettingsForm(QWidget):
    kind_changed = pyqtSignal(object)  # BrushKind

    def __init__(self, mask: MaskModule, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._mask = mask
        self._syncing = False
        self._kind = BrushKind.FREEHAND
        form = QFormLayout(self)
        form.setContentsMargins(10, 8, 10, 8)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.kind_buttons: dict[BrushKind, QToolButton] = {}
        kind_row = QWidget(self)
        kind_layout = QHBoxLayout(kind_row)
        kind_layout.setContentsMargins(0, 0, 0, 0)
        kind_layout.setSpacing(4)
        for kind in _KIND_ORDER:
            button = QToolButton(kind_row)
            button.setCheckable(True)
            button.setAutoRaise(True)
            button.setFixedSize(BUTTON_SIZE, BUTTON_SIZE)
            button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
            button.setStyleSheet(ICON_CHOICE_STYLE)
            button.setToolTip(f"{KIND_LABELS[kind]}: {KIND_TIPS[kind]}\nThe wheel over the brush button on the toolbar switches it too.")
            button.clicked.connect(lambda _checked=False, picked=kind: self.set_kind(picked))
            kind_layout.addWidget(button)
            self.kind_buttons[kind] = button
        kind_layout.addStretch(1)
        form.addRow(kind_row)

        self.size_spin = QSpinBox(self)
        self.size_spin.setRange(1, 200)
        self.size_spin.setSuffix(" px")
        self.size_spin.setKeyboardTracking(False)
        self.size_spin.setToolTip("Brush diameter in image pixels. A pixel is painted when its centre is within half of it of the stroke.")
        form.addRow("Brush size", self.size_spin)
        self._sync(mask.settings().brush_size_px)
        self.size_spin.valueChanged.connect(self._on_size_changed)
        mask.cosmetic_changed.connect(self._on_model_changed)
        mask.mask_changed.connect(self._on_model_changed)
        self._show_kind()
        self.refresh_theme(get_active_theme())

    def refresh_theme(self, theme: GuiTheme) -> None:
        for kind, button in self.kind_buttons.items():
            button.setIcon(load_tabler_icon(KIND_ICONS[kind], color=theme.text_primary, size=_RENDER_SIZE, stroke_width=_STROKE_WIDTH))

    # -- kind ---------------------------------------------------------------------------------------------------

    def kind(self) -> BrushKind:
        return self._kind

    def kind_label(self) -> str:
        return KIND_LABELS[self._kind]

    def set_kind(self, kind: BrushKind) -> None:
        """Pick `kind` (a click on its icon, the wheel over the brush button, a restore). Picking the picked one changes nothing."""
        kind = BrushKind(kind)
        if kind is not self._kind:
            self._kind = kind
            self._show_kind()
            self.kind_changed.emit(kind)
        else:
            self._show_kind()  # a click on the checked button must leave it checked

    def cycle_kind(self, steps: int) -> str:
        """Move `steps` places along the kinds, wrapping round (the wheel over the brush button); returns the label of the kind now picked."""
        self.set_kind(_KIND_ORDER[(_KIND_ORDER.index(self._kind) + int(steps)) % len(_KIND_ORDER)])
        return self.kind_label()

    def _show_kind(self) -> None:
        for kind, button in self.kind_buttons.items():
            button.setChecked(kind is self._kind)

    def bind_ui_state(self, store: UiStateStore) -> None:
        saved = store.get(SELECTION_BRUSH_KIND.key)
        if isinstance(saved, str) and saved in {kind.value for kind in BrushKind}:
            self.set_kind(BrushKind(saved))
        self.kind_changed.connect(lambda kind: store.set(SELECTION_BRUSH_KIND.key, kind.value))

    # -- size ---------------------------------------------------------------------------------------------------

    def diameter(self) -> float:
        return float(self._mask.settings().brush_size_px)

    def _sync(self, size: int) -> None:
        self._syncing = True
        try:
            self.size_spin.setValue(int(size))
        finally:
            self._syncing = False

    def _on_model_changed(self, _change: object) -> None:
        self._sync(self._mask.settings().brush_size_px)

    def _on_size_changed(self, value: int) -> None:
        if not self._syncing:
            push_tool_settings(self._mask, brush_size_px=int(value))
