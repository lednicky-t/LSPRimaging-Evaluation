"""The ROI table's **Show** button and menu (2026-12-19): switch ROI types off, so they leave the table and every selection (the rule: `roi/view_filter.py`, the state:
`SelectionModule.set_hidden_roi_types`).

The menu lists the types with the Type column's pictograms (`type_icons.paint_type_icon`, so a pictogram means one thing across the table). A tick = shown; clicking an entry
flips it and the menu **stays open** (several types are usually switched in one go). A hidden entry is also **struck through with a faded pictogram**, so
what is on and what is off reads without looking for the tick. While anything is hidden the button is in the accent colour with a closed-eye icon and its tool
tip counts the hidden ROIs. While the ROI selection is locked the button is greyed with a tool tip that says why (the lock promises the selection stays as it is).

Kept out of `panel.py` (its size budget): the panel only makes the button, gives it to `RoiViewFilterControl` and asks it for the hidden ids when it rebuilds.
"""

from __future__ import annotations

from collections.abc import Callable

from lspr_ui import get_active_theme
from PyQt6.QtCore import QObject, QPointF, Qt
from PyQt6.QtGui import QAction, QIcon, QMouseEvent, QPainter, QPixmap
from PyQt6.QtWidgets import QMenu, QToolButton

from ...roi import RoiToolbox
from ...roi.view_filter import (
    ALL_TYPES,
    TYPE_CIRCLE,
    TYPE_IGNORED,
    TYPE_LABELS,
    TYPE_MAP,
    TYPE_NO_RIM,
    TYPE_RECTANGLE,
    TYPE_REFERENCE,
    TYPE_RIM,
    TYPE_SAMPLE,
    type_counts,
)
from ...selection.module import SelectionModule
from ..menu_icons import give_icon
from .rows import ICON_CIRCLE, ICON_CIRCLE_RIM, ICON_MAP, ICON_RECTANGLE, KIND_BARE, KIND_LINKED, KIND_REFERENCE_FREE, KIND_REFERENCE_USED, KIND_RIM
from .type_icons import paint_type_icon

ENTRY_PICTOGRAMS = {
    TYPE_SAMPLE: (ICON_CIRCLE, KIND_LINKED),
    TYPE_REFERENCE: (ICON_CIRCLE, KIND_REFERENCE_USED),
    TYPE_CIRCLE: (ICON_CIRCLE, KIND_REFERENCE_FREE),  # the shapes are drawn in the neutral gray: a shape has no kind of its own
    TYPE_RECTANGLE: (ICON_RECTANGLE, KIND_REFERENCE_FREE),
    TYPE_MAP: (ICON_MAP, KIND_REFERENCE_FREE),
    TYPE_RIM: (ICON_CIRCLE_RIM, KIND_RIM),
    TYPE_NO_RIM: (ICON_CIRCLE, KIND_BARE),
}
"""The pictogram (a `rows.ICON_*` and a `rows.KIND_*`) of each entry; "Ignored ROIs" has the command's own icon (the eye) instead."""

ENTRY_TIPS = {
    TYPE_SAMPLE: "Sample ROIs (the ones measured).",
    TYPE_REFERENCE: "Reference ROIs.",
    TYPE_CIRCLE: "ROIs that are circles, sample or reference.",
    TYPE_RECTANGLE: "ROIs that are rectangles, sample or reference.",
    TYPE_MAP: "ROIs that are pixel maps, sample or reference.",
    TYPE_RIM: "Samples measured against their own rim (a ring round the pictogram in the Type column). References never match this.",
    TYPE_NO_RIM: "Samples that are not measured against their own rim: linked to reference ROIs, or with no reference. References never match this.",
    TYPE_IGNORED: "Sample ROIs set to Ignore ROI.",
}

TIP_OFF = "Show: choose which ROIs the table lists and select-all selects (samples, references, shapes, rim, ignored). Nothing is hidden now."
TIP_LOCKED = "The ROI selection is locked, so which ROIs are shown cannot change. Release the lock first (the padlock next to this button)."


class StayOpenMenu(QMenu):
    """A menu whose ticked entries flip without closing it (the stock menu closes on every click)."""

    def mouseReleaseEvent(self, event: QMouseEvent | None) -> None:
        action = self.actionAt(event.pos()) if event is not None else None
        if action is not None and action.isCheckable() and action.isEnabled():
            action.trigger()
            return
        super().mouseReleaseEvent(event)


def pictogram(icon: str, kind: str, size: int = 18) -> QIcon:
    """The Type column's pictogram as an icon, in the colours of the active theme."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_type_icon(painter, QPointF(size / 2, size / 2), icon, kind, get_active_theme())
    finally:
        painter.end()
    return QIcon(pixmap)


_FADED_OPACITY = 0.35


def faded(icon: QIcon, size: int = 18) -> QIcon:
    """The same icon at a third of its strength: the look of an entry that is switched off."""
    source = icon.pixmap(size, size)
    pixmap = QPixmap(source.size())
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setOpacity(_FADED_OPACITY)
        painter.drawPixmap(0, 0, source)
    finally:
        painter.end()
    return QIcon(pixmap)


def show_entry_state(action: QAction, shown: bool, icon: QIcon, faded_icon: QIcon) -> None:
    """Draw an entry as on (normal) or off (struck through, faded pictogram); the tick itself is the action's checked state."""
    font = action.font()
    font.setStrikeOut(not shown)
    action.setFont(font)
    action.setIcon(icon if shown else faded_icon)


class RoiViewFilterControl(QObject):
    """The Show button's behaviour: opens the menu, follows the selection module (a filter set by a session load, the lock), and says how many ROIs are hidden."""

    def __init__(
        self,
        button: QToolButton,
        selection: SelectionModule,
        toolbox: RoiToolbox,
        restyle: Callable[[QToolButton, str], None],
        notice: Callable[[str], None],
    ) -> None:
        super().__init__(button)
        self._button = button
        self._selection = selection
        self._toolbox = toolbox
        self._restyle = restyle
        self._notice = notice
        button.clicked.connect(lambda _checked=False: self.open_menu())
        selection.roi_view_filter_changed.connect(self.refresh_button)
        selection.roi_selection_lock_changed.connect(lambda _locked: self.refresh_button())
        selection.roi_selection_trimmed.connect(self._say_trimmed)
        self.refresh_button()

    def hidden_ids(self) -> frozenset[int]:
        """The ROIs the table leaves out now (what `RoiTreeModel.set_content` is given)."""
        return self._selection.hidden_roi_ids()

    def refresh_button(self) -> None:
        """Icon, accent colour, tool tip and enabled state from the filter and the lock. Also run after every table rebuild (the number of hidden ROIs follows the ROIs)."""
        hidden_types = self._selection.hidden_roi_types()
        locked = self._selection.roi_selection_locked()
        self._button.setChecked(bool(hidden_types))  # a click flips a checkable button by itself: put it back to what the filter says
        self._button.setEnabled(not locked)
        if locked:
            self._button.setToolTip(TIP_LOCKED)
        elif hidden_types:
            count = len(self._selection.hidden_roi_ids())
            noun = "ROI is" if count == 1 else "ROIs are"
            self._button.setToolTip(f"Show: {count} {noun} hidden (the table and select-all leave them out; calculations still use them). Click to change.")
        else:
            self._button.setToolTip(TIP_OFF)
        self._restyle(self._button, "eye-off" if hidden_types else "eye")

    def open_menu(self) -> None:
        if self._selection.roi_selection_locked():
            return
        menu = StayOpenMenu(self._button)
        counts = type_counts(self._toolbox.rois_at(self._selection.current_cube()), self._toolbox.detection_settings().default_border())
        hidden = self._selection.hidden_roi_types()
        actions: dict[str, QAction] = {}
        for index, kind in enumerate(ALL_TYPES):
            if index in (2, 5, 7):  # roles | shapes | rim | state
                menu.addSeparator()
            action = menu.addAction(f"{TYPE_LABELS[kind]} ({counts[kind]})")
            action.setCheckable(True)
            action.setChecked(kind not in hidden)
            action.setToolTip(ENTRY_TIPS[kind])
            if kind in ENTRY_PICTOGRAMS:
                icon = pictogram(*ENTRY_PICTOGRAMS[kind])
            else:
                icon = give_icon(action, "ignore_roi").icon()
            look = (icon, faded(icon))
            show_entry_state(action, action.isChecked(), *look)
            action.toggled.connect(lambda shown, a=action, icons=look: show_entry_state(a, shown, *icons))  # before `apply` below: the look follows at once
            actions[kind] = action
        menu.addSeparator()
        show_all = menu.addAction("Show all")
        give_icon(show_all, "show_all")

        def apply() -> None:
            self._selection.set_hidden_roi_types({kind for kind, action in actions.items() if not action.isChecked()})
            self.refresh_button()

        def reset() -> None:
            for action in actions.values():
                action.setChecked(True)
            apply()

        for action in actions.values():
            action.toggled.connect(lambda _checked, f=apply: f())
        show_all.triggered.connect(reset)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self._button.mapToGlobal(self._button.rect().bottomLeft()))

    def _say_trimmed(self, count: int) -> None:
        noun = "ROI" if count == 1 else "ROIs"
        self._notice(f"{count} {noun} hidden by the Show filter {'was' if count == 1 else 'were'} not selected (change it with the eye button).")
