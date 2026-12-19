"""The "Ignore ROI" / "Stop ignoring ROI" entries of the ROI / Groups table's menus (2026-12-19): the ROI row's menu and the group header's menu.

The same entries as the Image panel's menu (`panels/image/roi_context_menu.py`), from the same rule (`roi/ignoring.py`): each only while it would change something, so
a reference ROI (which cannot be ignored) never offers it. Kept out of `panel.py` (size budget).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PyQt6.QtWidgets import QMenu

from ...roi import RoiToolbox
from ...roi.ignoring import ignore_counts, ignore_entry_texts
from ..menu_icons import give_icon


def add_ignore_entries(
    menu: QMenu, toolbox: RoiToolbox, ids: Sequence[int], guarded: Callable[[str, Callable[[], None]], None], members: bool = False
) -> None:
    """Add the entries for ``ids``. ``members=True`` (a group header's menu) words them "Ignore 12 members" instead of "Ignore 12 ROIs"."""
    can_ignore, can_stop = ignore_counts(toolbox.roi_by_id(i) for i in ids)
    ignore_text, stop_text = ignore_entry_texts(can_ignore, can_stop)
    for text, icon, ignored in ((ignore_text, "ignore_roi", True), (stop_text, "unignore_roi", False)):
        if text is None:
            continue
        if members:
            text = text.replace(" ROIs", " members").replace(" ROI", " member")
        action = menu.addAction(text, lambda value=ignored: guarded("Ignore ROI", lambda: toolbox.set_roi_ignored(tuple(ids), value)))
        give_icon(action, icon)
