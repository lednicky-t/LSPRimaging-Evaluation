"""Keeps the ROI table's own row selection (`RoiTreeView.row_selection`, rules in `row_selection.py`) in step with `SelectionModule`, the one shared selection.

One way in each direction, no echo:

- **a gesture in the table** (`RoiTreeView.row_selection_requested`): the proposal's ROIs go to `SelectionModule.set_roi_selection`, which may refuse them (a locked
  selection, which says so in the status bar) or drop some (the Show filter's hidden types); the table then shows what the module holds (`settle`);
- **a change elsewhere** (a click on the image, a delete that renumbered, an undo): the table shows the module's ROIs, keeping a picked header only while all its members
  stay selected, and scrolls the first of them into view.

Putting a selection on screen is a set update and a repaint of the rows on screen, whatever the number of ROIs: Qt's selection model, which took 12-18 s for 3,754 selected
ROIs, holds none (`docs/roi_table_own_selection_plan_2026-12-26.md`).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from typing import TYPE_CHECKING

from PyQt6.QtCore import QModelIndex
from PyQt6.QtWidgets import QAbstractItemView

from .row_selection import RowSelection, pick_headers, settle

if TYPE_CHECKING:
    from ...roi import RoiToolbox
    from ...selection import SelectionModule
    from .model import RoiTreeModel
    from .view import RoiTreeView


class RowSelectionWiring:
    def __init__(
        self, tree: RoiTreeView, model: RoiTreeModel, selection: SelectionModule, toolbox: RoiToolbox, changed: Callable[[], None], *, group_only: Callable[[], bool]
    ) -> None:
        """``changed``: called after the table shows a new selection (the panel's toolbar and counts). ``group_only``: whether the Groups-only view is on (every group
        stays collapsed: scrolling to a ROI shows its header instead of opening the group)."""
        self._tree, self._model, self._selection, self._toolbox = tree, model, selection, toolbox
        self._changed = changed
        self._group_only = group_only
        self._requesting = False  # a gesture's ROIs are being handed to the module: its change signal is this table's own
        tree.row_selection_requested.connect(self.on_requested)

    # -- the two directions ----------------------------------------------------------------------------------------------------------

    def on_requested(self, proposal: RowSelection) -> None:
        if proposal.rois != self._selection.selected_roi_ids():
            self._requesting = True
            try:
                self._selection.set_roi_selection(set(proposal.rois))
            finally:
                self._requesting = False
        self.show(settle(proposal, self._selection.selected_roi_ids(), self._model.header_members()))
        self._changed()

    def is_requesting(self) -> bool:
        """True while a gesture of the table is being handed to the module: its change signal needs nothing more (`on_requested` shows the result)."""
        return self._requesting

    def follow(self, ids: Collection[int], *, reveal: bool) -> None:
        """The module's selection changed elsewhere, or the table was rebuilt: show it (``reveal``: scroll the first selected ROI into view, opening its group)."""
        self.show(settle(self._tree.row_selection(), ids, self._model.header_members()))
        if reveal:
            self.reveal(ids)

    def show(self, state: RowSelection) -> None:
        self._tree.set_row_selection(state)
        self._model.set_selected_ids(state.rois)  # (how a header looks when all its members are selected: `ALL_SELECTED_ROLE`)
        self._tree.restrict_cell_range(state.rois)  # picked cells stay only on rows that are still selected

    def pick_headers(self, keys: Iterable[str]) -> None:
        """Exactly these group headers picked (after a group move the moved groups stay picked); nothing opens or scrolls."""
        self.show(settle(pick_headers(keys, self._model.header_members()), self._selection.selected_roi_ids(), self._model.header_members()))

    def reveal(self, ids: Collection[int]) -> None:
        """Scroll the first (lowest-numbered) of these ROIs into view, opening its group (in the Groups-only view: its header instead)."""
        indexes = self._model.roi_indexes(ids)
        if not indexes:
            return
        first = min(indexes, key=lambda index: self._model.roi_id(index) or 0)
        parent = self._model.parent(first)
        if self._group_only():  # scrolling to a row inside a collapsed group would open it: show its header instead
            self._tree.scrollTo(parent if parent.isValid() else first, QAbstractItemView.ScrollHint.EnsureVisible)
            return
        if parent.isValid() and not self._tree.isExpanded(parent):
            self._tree.expand(parent)
        self._tree.scrollTo(first, QAbstractItemView.ScrollHint.EnsureVisible)

    # -- what the panel's commands read ----------------------------------------------------------------------------------------------

    def picked_group_ids(self) -> list[str]:
        """The real groups whose header is picked ("Ungrouped" and the Linked view's headers are no groups), in the groups' order."""
        picked = self._tree.row_selection().headers
        return [group.group_id for group in self._toolbox.groups() if group.group_id in picked]

    def headers_only(self) -> bool:
        """Only group headers are picked: no ROI is selected outside the picked groups (what the group commands, move and colour act on)."""
        state = self._tree.row_selection()
        if not state.headers:
            return False
        members = self._model.header_members()
        covered = {roi_id for key in state.headers for roi_id in members.get(key, ())}
        return state.rois <= covered

    def picked_header_indexes(self) -> list[QModelIndex]:
        picked = self._tree.row_selection().headers
        return [header for header in self._model.group_headers() if self._model.header_key(header) in picked]
