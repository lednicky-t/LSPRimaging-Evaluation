"""The mask commands of the image's right-click menu (2026-11-23, maintainer request).

Three groups of entries:

* **Mask > Add / Subtract / Convert to selection**: Add and Subtract (only while there is an area selection) are the Mask tab's Selection group
  (`MaskSelectionEditor.apply`), one undo step each. **Convert to selection** (only while the frame has a mask) is the Mask tab's "Selection
  from mask": the mask stays as it is and the selection is made from it (combined as the mode button / Shift / Alt say).
  Keys (2026-12-21): Ctrl+M, Ctrl+Shift+M, Ctrl+Alt+M (the last takes the mode button's way alone), shown in the submenu.
* **On a mask pixel**: *Remove blob*
  (the 8-connected blob under the pointer is taken out of the mask, one undo step; the blob is found in the displayed mask and mapped back to
  raw pixels like a selection is: exact without a rotation, about one pixel at the edge under one).
* **On a mask pixel, and anywhere on the image while the Mask tab is open** (2026-12-04), while the frame has a mask: *Delete mask
  (this frame only)* or *(from this frame on)*, whichever the Scope buttons show (`MaskModule.delete_mask_here`, one undo step), and
  *Clear whole mask* (every cube and wavelength, both scopes; not undoable, so it asks first: the one confirmation of the Mask
  commands, as the removed Clear button did).
* **Extend mask to the start of this cube** (2026-12-22, maintainer), while the frame reads a persistent mask that starts later in its cube and
  is the cube's first (`MaskModule.extendable_to_cube_start`): an ignore mask drawn at the reference wavelength then also covers the
  wavelengths recorded before it. One undo step; no key (a rare timeline change, like Delete mask).

Widget-free but for the confirmation box. The menu itself is built by `CanvasInteraction._context_menu`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QMenu, QMessageBox, QWidget

from ...image_tools import MaskModule
from ...shortcuts import bind_action, show_key
from ..mask_selection_editor import MaskSelectionEditor
from ..menu_icons import give_icon
from .layer_wand import mask_blob

MASK_SUBMENU = "Mask"
MASK_ADD = "Add selection to mask"
MASK_SUBTRACT = "Subtract selection from mask"
MASK_CONVERT = "Convert mask to selection"
REMOVE_BLOB = "Remove blob"
CLEAR_MASK = "Clear whole mask"
DELETE_THIS_FRAME = "Delete mask (this frame only)"
DELETE_FROM_HERE = "Delete mask (from this frame on)"
EXTEND_TO_CUBE_START = "Extend mask to the start of this cube"

MASK_ENTRIES = (MASK_ADD, MASK_SUBTRACT, MASK_CONVERT, REMOVE_BLOB, EXTEND_TO_CUBE_START, DELETE_THIS_FRAME, DELETE_FROM_HERE, CLEAR_MASK)

def mask_submenu_filler(*, has_selection: bool, has_mask: bool) -> Callable[[QMenu], Mapping[QAction, str]]:
    """The filler of the "Mask" submenu (`context_menu.show_tool_context_menu(submenus=...)`): Add and Subtract need a selection, Convert to
    selection needs a mask (an entry whose prerequisite is not met is left out)."""

    def fill(target: QMenu) -> Mapping[QAction, str]:
        picked: dict[QAction, str] = {}
        if has_selection:
            picked[give_icon(show_key(target.addAction("Add"), "mask_edit.add_selection"), "mask_add")] = MASK_ADD
            picked[give_icon(show_key(target.addAction("Subtract"), "mask_edit.subtract_selection"), "mask_subtract")] = MASK_SUBTRACT
        if has_mask:
            picked[give_icon(show_key(target.addAction("Convert to selection"), "mask_edit.to_selection"), "mask_to_selection")] = MASK_CONVERT
        return picked

    return fill


class MaskMenuActions:
    def __init__(
        self,
        editor: MaskSelectionEditor,
        mask: MaskModule,
        displayed_mask: Callable[[], np.ndarray | None],
        status: Callable[[str], None],
        dialog_parent: QWidget,
        tab_open: Callable[[], bool] = lambda: False,
    ) -> None:
        self.tab_open = tab_open  # whether the Mask tab is the open ribbon tab
        self._editor = editor
        self._mask = mask
        self._displayed_mask = displayed_mask
        self._status = status
        self._dialog_parent = dialog_parent
        # Ctrl+M / Ctrl+Shift+M / Ctrl+Alt+M on the Image panel (2026-12-21, maintainer), on any ribbon tab. They always run and say in the
        # status bar why nothing happened (no selection, no mask). The key's own Alt must not read as "subtract": Convert takes the mode button's.
        self.add_action = QAction(MASK_ADD, dialog_parent)
        self.subtract_action = QAction(MASK_SUBTRACT, dialog_parent)
        self.to_selection_action = QAction(MASK_CONVERT, dialog_parent)
        for action, binding_id, command in (
            (self.add_action, "mask_edit.add_selection", lambda: editor.apply(subtract=False)),
            (self.subtract_action, "mask_edit.subtract_selection", lambda: editor.apply(subtract=True)),
            (self.to_selection_action, "mask_edit.to_selection", lambda: editor.from_mask(read_held_keys=False)),
        ):
            bind_action(action, binding_id, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
            action.triggered.connect(lambda _checked=False, run=command: run())
            dialog_parent.addAction(action)

    def has_mask(self) -> bool:
        """Whether the frame on screen has any mask pixel drawn."""
        mask = self._displayed_mask()
        return mask is not None and bool(mask.any())

    def on_mask_pixel(self, x: float, y: float) -> bool:
        """Whether the view point ``(x, y)`` lies on a pixel of the mask drawn at the frame on screen."""
        mask = self._displayed_mask()
        if mask is None:
            return False
        row, col = int(np.floor(y)), int(np.floor(x))
        return 0 <= row < mask.shape[0] and 0 <= col < mask.shape[1] and bool(mask[row, col])

    def pointer_entries(self, x: float, y: float) -> list[str]:
        """The entries below the Mask submenu for a right-click at the view point ``(x, y)``, in menu order (empty: none apply)."""
        on_pixel = self.on_mask_pixel(x, y)
        if not (on_pixel or (self.tab_open() and self.has_mask())):
            return []
        delete = DELETE_FROM_HERE if self._editor.scope_here() == "persistent" else DELETE_THIS_FRAME
        extend = [EXTEND_TO_CUBE_START] if self._editor.can_extend_to_cube_start() else []
        return [*([REMOVE_BLOB] if on_pixel else []), *extend, delete, CLEAR_MASK]

    def run(self, entry: str, x: float, y: float) -> None:
        """Do the menu entry `entry` (one of `MASK_ENTRIES`); ``(x, y)`` is where the right-click was (view coordinates)."""
        if entry == MASK_ADD:
            self._editor.apply(subtract=False)
        elif entry == MASK_SUBTRACT:
            self._editor.apply(subtract=True)
        elif entry == MASK_CONVERT:
            self._editor.from_mask()
        elif entry == REMOVE_BLOB:
            self._remove_blob(x, y)
        elif entry == EXTEND_TO_CUBE_START:
            self._editor.extend_to_cube_start()
        elif entry in (DELETE_THIS_FRAME, DELETE_FROM_HERE):
            self._editor.delete_here()
        elif entry == CLEAR_MASK:
            self._clear_all()

    def _remove_blob(self, x: float, y: float) -> None:
        mask = self._displayed_mask()
        if mask is None:
            self._status("Remove blob: there is no mask at this frame.")
            return
        blob = mask_blob(mask, int(np.floor(y)), int(np.floor(x)))
        if blob is None:
            self._status("Remove blob: no mask pixel under the click.")
            return
        self._editor.remove_region(blob)

    def _clear_all(self) -> None:
        choice = QMessageBox.question(
            self._dialog_parent,
            "Clear mask",
            "Clear the mask entirely, across every cube and wavelength? Clearing cannot be undone (unlike the other mask edits).",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if choice != QMessageBox.StandardButton.Yes:
            return
        self._mask.clear_all_masks()
        self._status("Mask cleared.")
