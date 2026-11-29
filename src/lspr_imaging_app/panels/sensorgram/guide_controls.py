"""The guides of the Plot group (Sensorgram View tab, LbL and S_bulk windows): horizontal reference lines at a y value (2026-11-27; the panel made simpler, 2026-11-29).

Screen purpose: mark a place on the y axis (a baseline position, a threshold, the value of a control) with a line behind the data, an optional label, a line style and a colour; its y value
is written on it ("Label (650.123)"). A guide is made, moved and removed on the plot itself (below) or edited in this panel, which lists only the guides there are.

Layout of the panel (a `GroupMenuButton` pop-up, the look of the other View-tab pop-ups; it grows and shrinks with the number of guides)::

    Guides: Peak position (nm)        <- the quantity the y axis shows now
    Decimals   [-] 3 [+]
         Value     Label        Line   Colour
    1   [ 650.1 ] [ Baseline ] [ --- v] [#]     [bin]    <- the line style is a picture (pick-up menu), the colour a square (click: colour dialog;
    2   [ 700   ] [          ] [ ... v] [#]     [bin]       right-click: back to the theme's colour), the trash removes the guide
    [+] [trash]                       <- add a guide in the middle of the visible y range / remove every guide
    <a note when a typed value was refused>

With no guide the table is left out and a line of text says how to make one.

Ways to change a guide (all end in `_set_guides`, so they are saved with the session and drawn at once):
- **In the panel**: type a number and press Enter (or leave the field); empty the value to remove the guide; the label and the pictures are as they look; + adds, the trash removes. The **mouse wheel** over the Decimals control steps the decimals, over a Value field it
  moves the guide by one unit of the last shown decimal (Ctrl: ten units; up = higher).
- **On the plot** (`SensorgramPlot`): right-click in the plot, "Add guide here" (at the pointer's y); select a step (or several) on the plan bar, right-click, "Add guide
  from step" (at the mean of the plotted lines' means in the step, labelled with the step); drag a guide (open hand, closed while held), or drag its label sideways along the line; right-click on a guide or its label for its menu
  (`show_menu`): Rename, Colour, Reset label position, Remove.
- The windows (LbL, S_bulk) have the panel and the dragging.

Important states: guides belong to the **y quantity** shown (like the other Plot options): another quantity (a shift instead of a position) shows its own guides. They are saved with the
session in the same block as the axis options (`PlotAxesModule`, the y side's `guides`), so this object writes there and the plot is redrawn through the same signal as for a tick step
(`AxisControls.axes_changed`). A value that is no finite number is refused: the row goes back to what it was and the note says why. When every row is used (`MAX_GUIDES`), a new guide
is refused and the note says so.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PyQt6.QtCore import QObject, QPoint, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QWheelEvent
from PyQt6.QtWidgets import QColorDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu, QToolButton, QWidget

from lspr_ui import get_active_theme, load_tabler_icon

from ...domain.guide_lines import DEFAULT_DECIMALS, MAX_DECIMALS, MAX_GUIDES, MAX_LABEL_CHARS, MIN_DECIMALS, STYLES, Guide
from ...selection.plot_axes_module import PlotAxesModule
from ..icon_button_style import style_general_icon_button
from ..menu_icons import give_icon, menu_icon
from ..ribbon_icon_size import ICON_SIZE
from ..spectra.pick_menu import PickMenu
from .axis_break_icons import guide_line_picture, guides_menu_icon
from .group_menu import GroupMenuButton, widgets_row

GUIDES_TIP = (
    "Guides: horizontal reference lines at a value of the y axis (a baseline, a threshold), drawn behind the data. Add one with + here, with a right-click in the plot, or from a selected "
    "step; drag it to move it; right-click it for Rename, Colour and Remove. Its y value is written after the label. Saved with the session, separately for each quantity the y axis shows."
)
VALUE_TIP = (
    "The y value the guide stands at (in the axis' unit). Empty it to remove the guide. The mouse wheel over it moves the guide by one unit of the last shown decimal (Ctrl: ten units)."
)
LABEL_TIP = f"Text written above the line at its right end, before the value (at most {MAX_LABEL_CHARS} characters). Optional."
STYLE_TIP = "How the line is drawn."
STYLE_TIPS = {"dash": "Dashed line.", "solid": "Solid line.", "dot": "Dotted line."}
COLOR_TIP = "Colour of the line and its label (click to choose). Right-click: back to the theme's own colour."
DECIMALS_TIP = f"Decimals of the y value written on the guides ({MIN_DECIMALS} to {MAX_DECIMALS}). Only the writing changes, not the guide's value. The mouse wheel over the control works too."
ADD_TIP = "Add a guide in the middle of the visible y range (then drag it, or type its value). Also: right-click in the plot > Add guide here."
REMOVE_TIP = "Remove this guide."
CLEAR_TIP = "Remove every guide of this quantity."
EMPTY_TEXT = "No guides yet. Click + or right-click the plot."
FULL_NOTE = f"All {MAX_GUIDES} guide rows are used: remove a guide first."
STYLE_NAMES = {"dash": "Dashed", "solid": "Solid", "dot": "Dotted"}
_WIDTHS = {"value": 64, "label": 96, "style": 52, "color": 46, "remove": 24}  # the columns of the table, header and rows alike
_SWATCH_PX = 20
_ROW_BUTTON_PX = 22
_STROKE_WIDTH = 2.1


_NOTCH = 120  # `QWheelEvent.angleDelta` units of one notch of a mouse wheel


def _format(value: float) -> str:
    return f"{value:.10g}"


class _Wheel:
    """Adds up the small deltas of a smooth wheel or a touch pad until a whole notch is reached."""

    def __init__(self) -> None:
        self._delta = 0

    def notches(self, event: QWheelEvent) -> int:
        self._delta += event.angleDelta().y()
        whole = int(self._delta / _NOTCH)
        self._delta -= whole * _NOTCH
        return whole  # up = positive


class _WheelRow(QWidget):
    """A row of controls over which the wheel steps a number: `stepped(+1 / -1)` per notch (up = +1)."""

    stepped = pyqtSignal(int)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._wheel = _Wheel()

    def wheelEvent(self, event: QWheelEvent) -> None:  # type: ignore[override]  # Qt's name
        notches = self._wheel.notches(event)
        if notches:
            self.stepped.emit(notches)
        event.accept()


class _ValueField(QLineEdit):
    """The y value field of a guide row: the wheel over it asks for a step (`stepped(notches, coarse)`; Ctrl = coarse); the owner moves the stored guide."""

    stepped = pyqtSignal(int, bool)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._wheel = _Wheel()

    def wheelEvent(self, event: QWheelEvent) -> None:  # type: ignore[override]  # Qt's name
        notches = self._wheel.notches(event)
        if notches:
            self.stepped.emit(notches, bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))
        event.accept()


class _Slot:
    """The fields of one guide row."""

    def __init__(self, parent: QWidget, prefix: str, number: int) -> None:
        self.color: str | None = None  # the guide's own colour ('#rrggbb'); None = the theme's
        self.value = _ValueField(parent)
        self.value.setObjectName(f"{prefix}_{number}_value")
        self.value.setPlaceholderText("none")
        self.value.setToolTip(VALUE_TIP)
        self.value.setFixedWidth(_WIDTHS["value"])
        self.label = QLineEdit(parent)
        self.label.setObjectName(f"{prefix}_{number}_label")
        self.label.setPlaceholderText("label")
        self.label.setToolTip(LABEL_TIP)
        self.label.setMaxLength(MAX_LABEL_CHARS)
        self.label.setFixedWidth(_WIDTHS["label"])
        self.style = PickMenu(parent, name_on_face=False)  # the face is the picture of the line; the menu lists every style as picture + name
        self.style.setObjectName(f"{prefix}_{number}_style")
        for key in STYLES:
            self.style.add_choice(key, STYLE_NAMES[key], STYLE_TIPS[key], guide_line_picture(key))
        self.style.finish()
        self.style.setToolTip(STYLE_TIP)
        self.color_button = QToolButton(parent)
        self.color_button.setObjectName(f"{prefix}_{number}_color")
        self.color_button.setToolTip(COLOR_TIP)
        self.color_button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.remove_button = QToolButton(parent)
        self.remove_button.setObjectName(f"{prefix}_{number}_remove")
        self.remove_button.setToolTip(REMOVE_TIP)
        self.remove_button.setAutoRaise(True)
        self.remove_button.setFixedSize(_ROW_BUTTON_PX, _ROW_BUTTON_PX)
        self.row = widgets_row(parent, self.value, self.label, self.style, self._boxed(self.color_button, parent), self.remove_button)
        self.refresh_theme()

    @staticmethod
    def _boxed(button: QToolButton, parent: QWidget) -> QWidget:
        """The colour square in a cell as wide as the header's "Colour" (the square itself keeps its size)."""
        cell = widgets_row(parent, button)
        cell.setFixedWidth(_WIDTHS["color"])
        cell.layout().addStretch(1)
        return cell

    def show_guide(self, guide: Guide | None) -> None:
        self.value.setText("" if guide is None else _format(guide.value))
        self.label.setText("" if guide is None else guide.label)
        self.style.setCurrentIndex(0 if guide is None else max(0, self.style.findData(guide.style)))
        self.color = None if guide is None else guide.color
        self._paint_color()

    def _paint_color(self) -> None:
        theme = get_active_theme()
        shown = self.color or theme.text_muted  # what the line really is drawn with
        self.color_button.setStyleSheet(
            f"QToolButton {{ background-color: {shown}; min-width: {_SWATCH_PX}px; max-width: {_SWATCH_PX}px; min-height: {_SWATCH_PX}px; max-height: {_SWATCH_PX}px; "
            f"border: 1px solid {theme.control_border}; border-radius: 3px; padding: 0; }}"
        )

    def refresh_theme(self) -> None:
        self.style.refresh_theme()
        self._paint_color()
        self.remove_button.setIcon(load_tabler_icon("trash", color=get_active_theme().text_muted, size=ICON_SIZE * 2, stroke_width=_STROKE_WIDTH))
        self.remove_button.setIconSize(QSize(ICON_SIZE - 4, ICON_SIZE - 4))

    def fields(self) -> tuple[QLineEdit, QLineEdit]:
        return self.value, self.label


def _header(parent: QWidget) -> QWidget:
    """The caption row of the table, its columns as wide as the rows' fields."""
    labels = []
    for key, text in (("value", "Value"), ("label", "Label"), ("style", "Line"), ("color", "Colour"), ("remove", "")):
        label = QLabel(text, parent)
        label.setFixedWidth(_WIDTHS[key])
        labels.append(label)
    return widgets_row(parent, *labels)


class GuideControls(QObject):
    def __init__(
        self, parent: QWidget, module: PlotAxesModule | None, plot_id: str, labels: Callable[[], tuple[str, str]], *, object_prefix: str = "guides",
        view_middle: Callable[[], float | None] | None = None,
    ) -> None:
        """`module`: the session's (None: a private one). `labels()`: the quantities the x and y axes show now (the guides belong to the y one). `view_middle()`: the y in the middle of
        the visible range of the plot (the place of a guide added with +); None = the plot has none to tell."""
        super().__init__(parent)
        self._module = module if module is not None else PlotAxesModule()
        self._plot_id, self._labels = plot_id, labels
        self._view_middle = view_middle
        self._parent_widget = parent
        self._syncing = False
        self._slots = [_Slot(parent, object_prefix, number) for number in range(1, MAX_GUIDES + 1)]
        for index, slot in enumerate(self._slots):
            slot.remove_button.clicked.connect(lambda _checked=False, which=index: self.remove_guide(which))
            slot.value.stepped.connect(lambda notches, coarse, which=index: self.nudge_guide(which, notches, coarse))
            slot.color_button.clicked.connect(lambda _checked=False, which=index: self.choose_color(which))
            slot.color_button.customContextMenuRequested.connect(lambda pos, which=index: self._color_menu(which, pos))
        self.note = QLabel("", parent)
        self.note.setObjectName(f"{object_prefix}_note")
        self.note.setWordWrap(True)
        self.note.setMaximumWidth(340)
        self.empty_text = QLabel(EMPTY_TEXT, parent)
        self.empty_text.setObjectName(f"{object_prefix}_empty")
        self.add_button = QToolButton(parent)
        self.add_button.setObjectName(f"{object_prefix}_add")
        self.add_button.setToolTip(ADD_TIP)
        self.clear_button = QToolButton(parent)
        self.clear_button.setObjectName(f"{object_prefix}_clear")
        self.clear_button.setToolTip(CLEAR_TIP)
        self.decimals_fewer = QToolButton(parent)
        self.decimals_fewer.setObjectName(f"{object_prefix}_decimals_fewer")
        self.decimals_more = QToolButton(parent)
        self.decimals_more.setObjectName(f"{object_prefix}_decimals_more")
        self.decimals_text = QLabel(str(DEFAULT_DECIMALS), parent)
        self.decimals_text.setObjectName(f"{object_prefix}_decimals")
        self.decimals_text.setMinimumWidth(14)
        for button, step in ((self.decimals_fewer, -1), (self.decimals_more, +1)):
            button.setAutoRaise(True)
            button.setToolTip(DECIMALS_TIP)
            button.clicked.connect(lambda _checked=False, by=step: self.step_decimals(by))
        self._set_button_icons()
        decimals_row = _WheelRow(parent)  # the wheel over the - 3 + control steps the decimals as well
        decimals_row.stepped.connect(self.step_decimals)
        layout = QHBoxLayout(decimals_row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        for widget in (self.decimals_fewer, self.decimals_text, self.decimals_more):
            layout.addWidget(widget)
        self._header = _header(parent)
        rows: list[tuple[str, QWidget | None]] = [("Guides", None), ("Decimals", decimals_row), ("", self.empty_text), ("", self._header)]
        rows += [(str(number), slot.row) for number, slot in enumerate(self._slots, start=1)]
        rows.append(("", self.note))
        self.menu = GroupMenuButton(guides_menu_icon, GUIDES_TIP, rows, parent, footer=widgets_row(parent, self.add_button, self.clear_button))
        for slot in self._slots:
            for box in slot.fields():
                box.editingFinished.connect(self._commit)
            slot.style.currentIndexChanged.connect(self._commit)
        self.add_button.clicked.connect(lambda _checked=False: self.add_here())
        self.clear_button.clicked.connect(lambda _checked=False: self._set_guides(()))
        self._module.changed.connect(self._module_changed)
        self.refresh()

    # -- reading and writing ------------------------------------------------------------------------------------------------------

    def guides(self) -> tuple[Guide, ...]:
        """The guides of the y quantity shown now (from the session)."""
        return self._module.axes(self._plot_id, *self._labels()).y.guides

    def decimals(self) -> int:
        """The decimals of the y value written on the guides of the quantity shown now."""
        return self._module.axes(self._plot_id, *self._labels()).y.guide_decimals

    def step_decimals(self, by: int) -> None:
        """One decimal more (+1) or fewer (-1), kept inside the allowed range."""
        self.set_decimals(self.decimals() + by)

    def set_decimals(self, decimals: int) -> None:
        current = self._module.axes(self._plot_id, *self._labels())
        self._module.set_axes(self._plot_id, *self._labels(), replace(current, y=replace(current.y, guide_decimals=decimals)))  # sanitized to the allowed range there
        self.refresh()

    def _set_button_icons(self) -> None:
        theme = get_active_theme()
        self.decimals_fewer.setIcon(menu_icon("decimals_fewer"))
        self.decimals_more.setIcon(menu_icon("decimals_more"))
        for button, name, color in ((self.add_button, "plus", theme.text_primary), (self.clear_button, "trash", theme.text_muted)):  # the grey trash empties the set, as in S_bulk
            style_general_icon_button(button)
            button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
            button.setIcon(load_tabler_icon(name, color=color, size=ICON_SIZE * 2, stroke_width=_STROKE_WIDTH))

    def labels_changed(self) -> None:
        """The y axis shows another quantity: show that quantity's guides."""
        self.refresh()

    def refresh(self) -> None:
        guides = self.guides()
        self._syncing = True
        try:
            for index, slot in enumerate(self._slots):
                slot.show_guide(guides[index] if index < len(guides) else None)
                self.menu.set_row_visible(slot.row, index < len(guides))  # only the guides there are
            self.menu.set_row_visible(self._header, bool(guides))
            self.menu.set_row_visible(self.empty_text, not guides)
            self.menu.set_row_visible(self.note, bool(self.note.text()))
            self.menu.set_heading_text(0, f"Guides: {self._labels()[1]}")
            self.add_button.setEnabled(len(guides) < MAX_GUIDES)
            self.add_button.setToolTip(ADD_TIP if len(guides) < MAX_GUIDES else FULL_NOTE)
            self.clear_button.setEnabled(bool(guides))
            decimals = self.decimals()
            self.decimals_text.setText(str(decimals))
            self.decimals_fewer.setEnabled(decimals > MIN_DECIMALS)
            self.decimals_more.setEnabled(decimals < MAX_DECIMALS)
        finally:
            self._syncing = False
        self.menu.relayout()

    def _module_changed(self, plot: str) -> None:
        if plot == self._plot_id:
            self.refresh()

    def _commit(self, *_args: object) -> None:
        if self._syncing:
            return
        stored = self.guides()
        guides: list[Guide] = []
        problems: list[str] = []
        for number, slot in enumerate(self._slots, start=1):
            text = slot.value.text().strip().replace(",", ".")
            if not text:
                continue  # an empty value field: no guide in this row
            try:
                value = float(text)
            except ValueError:
                problems.append(f"Guide {number}: '{slot.value.text().strip()}' is not a number.")
                if number - 1 < len(stored):
                    guides.append(stored[number - 1])  # the row goes back to what the session has
                continue
            guide = Guide(value, slot.label.text(), slot.color, slot.style.currentData()).sanitized()
            if guide is None:
                problems.append(f"Guide {number}: the value must be a finite number.")
                if number - 1 < len(stored):
                    guides.append(stored[number - 1])
                continue
            guides.append(guide)
        self._set_note(" ".join(problems))
        self._set_guides(tuple(guides))

    def _set_guides(self, guides: tuple[Guide, ...]) -> None:
        current = self._module.axes(self._plot_id, *self._labels())
        self._module.set_axes(self._plot_id, *self._labels(), replace(current, y=replace(current.y, guides=tuple(guides))))
        self.refresh()  # a refused row goes back; the module emits only on a real change, so the plot is told there

    def _set_note(self, text: str) -> None:
        self.note.setText(text)
        self.menu.set_row_visible(self.note, bool(text))
        self.menu.relayout()

    def say(self, text: str) -> None:
        self._set_note(text)

    # -- changes made on the plot ---------------------------------------------------------------------------------------------------

    def add_here(self) -> bool:
        """The + button: a guide in the middle of the visible y range of the plot (no plot to ask: at the last guide's value, or 0). False when every row is used."""
        middle = self._view_middle() if self._view_middle is not None else None
        guides = self.guides()
        value = middle if middle is not None else (guides[-1].value if guides else 0.0)
        return self.add_guide(Guide(float(value)))

    def add_guides(self, new: list[Guide]) -> int:
        """Add guides (made on the plot): as many as there are free rows; the note says so when some did not fit. Returns how many were added."""
        current = list(self.guides())
        room = MAX_GUIDES - len(current)
        kept = [g for g in (item.sanitized() for item in new) if g is not None]
        added = kept[: max(room, 0)]
        self._set_note(FULL_NOTE if len(added) < len(kept) else "")
        if added:
            self._set_guides(tuple(current + added))
        return len(added)

    def add_guide(self, guide: Guide) -> bool:
        return self.add_guides([guide]) == 1

    def move_guide(self, index: int, value: float) -> None:
        """A guide was dragged to `value`."""
        guides = list(self.guides())
        if 0 <= index < len(guides):
            moved = replace(guides[index], value=float(value)).sanitized()
            if moved is not None and moved != guides[index]:
                guides[index] = moved
                self._set_guides(tuple(guides))

    def move_label(self, index: int, position: float) -> None:
        """A guide's label was dragged along the line to `position` (0 = left edge of the plot, 1 = right edge)."""
        self.change_guide(index, label_pos=float(position))

    def nudge_guide(self, index: int, notches: int, coarse: bool = False) -> None:
        """The wheel over a guide's value field: move the guide by `notches` units of its last shown decimal (10 units each when `coarse`), rounded to those decimals."""
        guides = self.guides()
        if not 0 <= index < len(guides):
            return
        decimals = self.decimals()
        unit = 10.0 ** -decimals * (10.0 if coarse else 1.0)
        self.move_guide(index, round(guides[index].value + notches * unit, decimals))

    def remove_guide(self, index: int) -> None:
        guides = list(self.guides())
        if 0 <= index < len(guides):
            del guides[index]
            self._set_guides(tuple(guides))

    def change_guide(self, index: int, **fields: object) -> None:
        """Change fields of one guide (label, color, style)."""
        guides = list(self.guides())
        if 0 <= index < len(guides):
            changed = replace(guides[index], **fields).sanitized()  # type: ignore[arg-type]
            if changed is not None and changed != guides[index]:
                guides[index] = changed
                self._set_guides(tuple(guides))

    # -- the guide's own menu (a right-click on it) ------------------------------------------------------------------------------------

    def build_menu(self, index: int, parent: QWidget | None = None) -> QMenu | None:
        """The menu of guide `index`: Rename, Colour, Default colour / Reset label position (only when set), Remove. None when there is no such guide."""
        guides = self.guides()
        if not 0 <= index < len(guides):
            return None
        guide = guides[index]
        menu = QMenu(parent or self._parent_widget)
        header = menu.addAction(f"Guide {guide.value:.{self.decimals()}f}" + (f": {guide.label}" if guide.label else ""))
        header.setEnabled(False)
        menu.addSeparator()
        give_icon(menu.addAction("Rename..."), "rename").triggered.connect(lambda _checked=False: self.rename(index))
        give_icon(menu.addAction("Colour..."), "colour").triggered.connect(lambda _checked=False: self.choose_color(index))
        if guide.color is not None:
            give_icon(menu.addAction("Default colour"), "colour_clear").triggered.connect(lambda _checked=False: self.change_guide(index, color=None))
        if guide.label_pos is not None:
            give_icon(menu.addAction("Reset label position"), "reset").triggered.connect(lambda _checked=False: self.change_guide(index, label_pos=None))
        menu.addSeparator()
        give_icon(menu.addAction("Remove guide"), "delete").triggered.connect(lambda _checked=False: self.remove_guide(index))
        return menu

    def show_menu(self, index: int, screen_pos: QPoint) -> None:
        menu = self.build_menu(index)
        if menu is not None:
            menu.exec(screen_pos)
            menu.deleteLater()

    def rename(self, index: int) -> None:
        guides = self.guides()
        if not 0 <= index < len(guides):
            return
        text, ok = QInputDialog.getText(self._parent_widget, "Rename guide", "Label (empty = none):", text=guides[index].label)
        if ok:
            self.change_guide(index, label=text)

    def choose_color(self, index: int) -> None:
        guides = self.guides()
        if not 0 <= index < len(guides):
            return
        current = QColor(guides[index].color or "#8a8f98")
        color = QColorDialog.getColor(current, self._parent_widget, "Choose the colour of the guide")
        if color.isValid():
            self.change_guide(index, color=color.name())

    def _color_menu(self, index: int, pos: QPoint) -> None:
        """Right-click on a colour square: back to the theme's colour (only offered while the guide has a colour of its own)."""
        guides = self.guides()
        if not 0 <= index < len(guides) or guides[index].color is None:
            return
        menu = QMenu(self._parent_widget)
        give_icon(menu.addAction("Default colour"), "colour_clear").triggered.connect(lambda _checked=False: self.change_guide(index, color=None))
        menu.exec(self._slots[index].color_button.mapToGlobal(pos))
        menu.deleteLater()

    def refresh_theme(self) -> None:
        self._set_button_icons()
        for slot in self._slots:
            slot.refresh_theme()
        self.menu.refresh_theme()
