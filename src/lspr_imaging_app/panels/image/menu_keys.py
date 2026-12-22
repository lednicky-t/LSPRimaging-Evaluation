"""The keys of the Image panel's right-click menu entries (2026-12-21, maintainer: "for every function in the context menu add a corresponding
shortcut, so it is visible what shortcut to use").

One command, two front doors: each method here is what the key runs **and** what the menu entry runs (`CanvasInteraction` calls these), so the
key and the entry can never drift apart. The keys live in `shortcuts.py`; the menus show them with `shortcuts.show_key`.

Every key works while the Image panel has the keyboard, on any ribbon tab (as the right-click menus), and a key that cannot act now says why in the
status bar instead of doing nothing silently. Keys that act on "the ROI / blob under the pointer" (Select whole group / array, Remove blob) read the
pointer when pressed, as Ctrl+V does.

Deliberately without a key (2026-12-21, maintainer): Add ROI > Circle / Rectangle (for now), Make Sample / Reference, Add to group (needs a group
picked), the four rim entries, Remove this cube's edit, Delete mask (this frame / from this frame on), Extend mask to the start of this cube (2026-12-22,
a rare timeline change like Delete mask), and Clear whole mask (not undoable).
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QWidget

from ...roi import RoiToolbox
from ...selection import AreaSelectionModule, SelectionModule
from ...shortcuts import bind_action, display
from .mask_menu_actions import REMOVE_BLOB, MaskMenuActions
from .roi_creation import RoiCreation


class MenuKeys:
    def __init__(
        self,
        *,
        action_parent: QWidget,
        area_selection: AreaSelectionModule,
        selection: SelectionModule,
        roi_toolbox: RoiToolbox,
        roi_creation: RoiCreation,
        notify: Callable[[str], None],
        pointer_xy: Callable[[], tuple[float, float] | None],
        roi_at: Callable[[float, float], int | None],
        image_shown: Callable[[], bool],
        select_rois_in_selection: Callable[[], None],
        lock_to_selection: Callable[[], None] | None = None,
        unlock: Callable[[], None] | None = None,
        mask_menu: MaskMenuActions | None = None,
        export_image: Callable[[], None] | None = None,
    ) -> None:
        self._area = area_selection
        self._selection = selection
        self._toolbox = roi_toolbox
        self._roi_creation = roi_creation
        self._notify = notify
        self._pointer_xy = pointer_xy
        self._roi_at = roi_at
        self._image_shown = image_shown
        self._select_rois_in_selection = select_rois_in_selection
        self._lock_to_selection = lock_to_selection
        self._unlock = unlock
        self._mask_menu = mask_menu
        self._export_image = export_image
        self.actions: dict[str, QAction] = {}
        for binding_id, command in (
            ("selection.deselect_area", self.deselect_area),
            ("selection.deselect_rois", self.deselect_rois),
            ("selection.invert", self.invert),
            ("selection.lock_toggle", self.toggle_area_lock),
            ("selection.select_rois_inside", self.select_rois_inside),
            ("roi.add_from_selection", lambda: self._roi_creation.add_from_selection(together=True)),
            ("roi.add_from_selection_blobs", lambda: self._roi_creation.add_from_selection(together=False)),
            ("roi.lock_selection", self.toggle_roi_lock),
            ("roi.ignore", lambda: self.set_ignored(True)),
            ("roi.unignore", lambda: self.set_ignored(False)),
            ("roi.select_group", self.select_group_under_pointer),
            ("roi.select_array", self.select_array_under_pointer),
            ("mask_edit.remove_blob", self.remove_blob_under_pointer),
            ("image.export", self.export),
        ):
            action = QAction(binding_id, action_parent)
            bind_action(action, binding_id, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
            action.triggered.connect(lambda _checked=False, run=command: run())
            action_parent.addAction(action)
            self.actions[binding_id] = action

    # -- the area selection ------------------------------------------------------------------------------------------

    def deselect_area(self) -> None:
        """Drop the area selection only (one undo step); the ROI selection stays."""
        if not self._area.has_selection():
            self._notify("Deselect area: there is no area selection.")
            return
        self._area.clear()

    def invert(self) -> None:
        if not self._area.has_selection():
            self._notify("Invert selection: there is no area selection to invert.")
            return
        self._area.invert()

    def toggle_area_lock(self) -> None:
        """Unlock while a lock is on, otherwise lock to the area selection (the menu shows the key on whichever entry it does)."""
        if self._area.has_lock() and self._unlock is not None:
            self._unlock()
        elif self._area.has_selection() and self._lock_to_selection is not None:
            self._lock_to_selection()
        else:
            self._notify("Lock: there is no area selection to lock to.")

    def select_rois_inside(self) -> None:
        if not self._area.has_selection():
            self._notify("Select ROIs in selection: there is no area selection.")
            return
        if self._selection.roi_selection_locked():
            self._notify(f"Select ROIs in selection: {_locked()}")
            return
        self._select_rois_in_selection()

    # -- the ROI selection ---------------------------------------------------------------------------------------------

    def deselect_rois(self) -> None:
        """Drop the ROI selection only; the area selection stays. A locked ROI selection refuses and says so."""
        if not self._selection.selected_roi_ids():
            self._notify("Deselect ROIs: no ROI is selected.")
            return
        if self._selection.roi_selection_locked():
            self._notify(f"Deselect ROIs: {_locked()}")
            return
        self._selection.set_roi_selection(set())

    def toggle_roi_lock(self) -> None:
        locked = not self._selection.roi_selection_locked()
        self._selection.set_roi_selection_locked(locked)
        self._notify("ROI selection locked." if locked else "ROI selection unlocked.")

    def set_ignored(self, ignored: bool) -> None:
        """Ignore ROI / Stop ignoring ROI for the selected ROIs; says so when nothing changed."""
        ids = tuple(sorted(self._selection.selected_roi_ids()))
        what = "Ignore ROI" if ignored else "Stop ignoring ROI"
        if not ids:
            self._notify(f"{what}: no ROI is selected.")
            return
        if self._toolbox.set_roi_ignored(ids, ignored) == 0:
            reason = "only sample ROIs can be ignored" if ignored else "none of the selected ROIs is ignored"
            self._notify(f"{what}: nothing to change ({reason}).")

    def select_group_under_pointer(self) -> None:
        roi_id = self._roi_under_pointer("Select whole group")
        if roi_id is None:
            return
        group = self._toolbox.group_for_roi(roi_id)
        if group is None:
            self._notify(f"Select whole group: ROI {roi_id} is in no group.")
            return
        self._select_whole("Select whole group", set(group.area_roi_ids))

    def select_array_under_pointer(self) -> None:
        roi_id = self._roi_under_pointer("Select whole array")
        if roi_id is None:
            return
        array = array_of(self._toolbox, roi_id)
        if array is None:
            self._notify(f"Select whole array: ROI {roi_id} belongs to no array.")
            return
        self._select_whole("Select whole array", set(array.member_area_roi_ids))

    def _select_whole(self, what: str, ids: set[int]) -> None:
        if self._selection.roi_selection_locked():
            self._notify(f"{what}: {_locked()}")
            return
        self._selection.set_roi_selection(ids)

    def _roi_under_pointer(self, what: str) -> int | None:
        point = self._pointer_xy()
        roi_id = None if point is None else self._roi_at(*point)
        if roi_id is None:
            self._notify(f"{what}: point at a ROI on the image first.")
        return roi_id

    # -- mask and export -----------------------------------------------------------------------------------------------

    def remove_blob_under_pointer(self) -> None:
        point = self._pointer_xy()
        if point is None or self._mask_menu is None or not self._mask_menu.on_mask_pixel(*point):
            self._notify("Remove blob: point at a mask pixel on the image first.")
            return
        self._mask_menu.run(REMOVE_BLOB, *point)

    def export(self) -> None:
        if self._export_image is None or not self._image_shown():
            self._notify("Export image: there is no image on screen.")
            return
        self._export_image()


def _locked() -> str:
    return f"the ROI selection is locked ({display('roi.lock_selection')} unlocks it)."


def array_of(toolbox: RoiToolbox, roi_id: int):
    """The array (Array, Find* or the detector made it) the ROI belongs to, or None. Shared by the menu and the key."""
    return next((a for a in toolbox.array_groups() if roi_id in a.member_area_roi_ids), None)
