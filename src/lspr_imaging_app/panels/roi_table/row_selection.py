"""Which rows of the ROI / Groups table are selected, and what a click or key does to that. Pure: no Qt (the view owns the mouse and keys, the delegate the painting).

The table keeps this itself instead of in Qt's selection model, which handed every change to Qt's per-cell bookkeeping (12-18 s to put 3,754 selected ROIs back at start-up;
`docs/roi_table_own_selection_plan_2026-12-26.md`). The rules copy Qt's "extended" selection, the one the table had, with the plan's gesture table as the specification.

**Rows** are named by a `RowKey` ``(header key, ROI id)``: a group header is ``(its key, None)``, a ROI row is ``(the key of the header it is under, its id)`` (``None`` for
the header key when the table has no groups). The header key is what the remembered collapsed set holds (`RoiTablePanel._group_key_of`: a group's id, "Ungrouped"'s key, a
Linked header's key). The id alone would not do: in the Linked view a reference ROI is listed under every sample it is linked to.

**State** (`RowSelection`): ``rois``, the selected ROI ids (the table's copy of `SelectionModule`'s, never changed on its own); ``headers``, the header keys that are
*picked* (clicked, or inside a Shift range): a picked header stands for all its members and is what the group commands (rename, delete, move) act on; ``anchor``, the row a
Shift range starts from.

The gesture functions only **propose**: the panel hands ``proposal.rois`` to `SelectionModule.set_roi_selection`, which may refuse (a locked selection) or drop some (the Show
filter's hidden types), and then calls `settle` with what the module holds. A header stays picked only while all its members are selected.

``order``: the rows on screen, top to bottom (members of a collapsed group are not on screen; its header is). ``members``: header key -> the ROIs listed under it, also when
the group is collapsed.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

RowKey = tuple[str | None, int | None]
"""``(header key, None)`` for a group header, ``(header key or None, ROI id)`` for a ROI row."""

Members = Mapping[str, Collection[int]]


def header_row(key: str) -> RowKey:
    return (key, None)


def roi_row(roi_id: int, under: str | None = None) -> RowKey:
    return (under, roi_id)


def is_header(row: RowKey) -> bool:
    return row[1] is None


@dataclass(frozen=True)
class RowSelection:
    rois: frozenset[int] = frozenset()
    headers: frozenset[str] = frozenset()
    anchor: RowKey | None = None

    def is_row_selected(self, row: RowKey) -> bool:
        """Is this row drawn as selected? A ROI row when its ROI is selected (under every header it is listed under); a header when it is picked. (A header whose members
        are all selected without being picked is drawn selected too; the model answers that, `ALL_SELECTED_ROLE`.)"""
        key, roi_id = row
        if roi_id is None:
            return key in self.headers
        return roi_id in self.rois


def _rows_ids(rows: Iterable[RowKey], members: Members) -> tuple[set[int], set[str]]:
    """The ROIs and the picked headers that ``rows`` stand for: a header row brings all its members."""
    ids: set[int] = set()
    headers: set[str] = set()
    for key, roi_id in rows:
        if roi_id is None:
            if key is not None:
                headers.add(key)
                ids.update(members.get(key, ()))
        else:
            ids.add(roi_id)
    return ids, headers


def click(target: RowKey, members: Members) -> RowSelection:
    """A plain click (or the release after a press on a row that was selected already, with no drag): that row only, and the anchor there."""
    ids, headers = _rows_ids((target,), members)
    return RowSelection(frozenset(ids), frozenset(headers), target)


def ctrl_click(state: RowSelection, target: RowKey, members: Members) -> RowSelection:
    """Ctrl+click (and Ctrl+Space on the current row): that row in or out of the selection, the rest kept; the anchor there. A header goes out with all its members; a ROI
    taken out of a picked header's group un-picks the header (`settle`)."""
    ids, headers = set(state.rois), set(state.headers)
    key, roi_id = target
    if roi_id is None:
        if key is None:
            return replace(state, anchor=target)
        group = set(members.get(key, ()))
        if key in headers:
            headers.discard(key)
            ids -= group
        else:
            headers.add(key)
            ids |= group
    elif roi_id in ids:
        ids.discard(roi_id)
    else:
        ids.add(roi_id)
    return RowSelection(frozenset(ids), frozenset(headers), target)


def range_rows(order: Sequence[RowKey], start: RowKey, end: RowKey) -> list[RowKey]:
    """The rows on screen from ``start`` to ``end``, both included, in either direction; empty when one of them is not on screen."""
    try:
        low, high = sorted((order.index(start), order.index(end)))
    except ValueError:
        return []
    return list(order[low : high + 1])


def extend_to(base: RowSelection, anchor: RowKey | None, target: RowKey, order: Sequence[RowKey], members: Members, *, add: bool) -> RowSelection:
    """The rows from ``anchor`` to ``target``: in place of the selection, or (``add``) added to ``base``. The anchor stays. With no anchor on screen it is a plain click.

    Shift+click and Shift+arrow: ``extend_to(state, state.anchor, row, ..., add=False)``; Ctrl+Shift+click: ``add=True``. A drag: ``base`` is the selection when the button
    went down and ``anchor`` the row pressed, so dragging back shrinks the range again. A range that passes a group header picks the header, and with it all its members
    (also those of a collapsed group, which have no rows on screen)."""
    rows = range_rows(order, anchor, target) if anchor is not None else []
    if not rows:
        return click(target, members)
    ids, headers = _rows_ids(rows, members)
    if add:
        ids |= base.rois
        headers |= base.headers
    return RowSelection(frozenset(ids), frozenset(headers), anchor)


def select_all(state: RowSelection, listed: Iterable[int]) -> RowSelection:
    """Ctrl+A with the table focused: every ROI the table lists (decision D2: not the types the Show filter hides, no header picked). The anchor stays."""
    return RowSelection(frozenset(listed), frozenset(), state.anchor)


def settle(proposal: RowSelection, held: Collection[int], members: Members) -> RowSelection:
    """The selection after `SelectionModule` answered: ``held`` is what it holds now (the proposal, or less: a locked selection refuses, the Show filter drops hidden ROIs).
    Also what the table does when the selection changed elsewhere (a click on the image): ``settle(state, new ids, members)``.

    A picked header stays picked only while every one of its members is selected (an empty group's header stays: there is nothing to miss), and only while it is listed."""
    ids = frozenset(held)
    headers = frozenset(key for key in proposal.headers if key in members and ids.issuperset(members[key]))
    return RowSelection(ids, headers, proposal.anchor)


def pick_headers(keys: Iterable[str], members: Members) -> RowSelection:
    """Exactly these headers picked (after a group move the moved groups stay picked), their members selected, the anchor on the first."""
    listed = [key for key in keys if key in members]
    ids, headers = _rows_ids((header_row(key) for key in listed), members)
    return RowSelection(frozenset(ids), frozenset(headers), header_row(listed[0]) if listed else None)
