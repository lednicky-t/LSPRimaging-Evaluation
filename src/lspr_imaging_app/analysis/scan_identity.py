"""Which ROI numbers of the session no longer name the ROI the scan file stored under that number. Pure, no Qt, no files.

The scan file keeps one row per ROI number. Deleting or reordering ROIs renumbers the others, and the file keeps the old numbers until the next
Update carries the cells over (``scan_carry``, proven by hash). In between, a display that looks a row up by the *new* number reads **another ROI's
numbers**: once "ROI 1041" showed the deleted, fully masked old ROI 1041 (a spectrum that ended at 530 nm on cube 0 and nothing on the other
cubes) while the real ROI was old 1044. Out-of-date marks cannot tell this from an edit, so the displays showed those numbers, only dimmed.

``ids_with_changed_identity`` finds those numbers: a current ROI whose geometry is **not** that of the file's ROI of the same number, but **is exactly**
that of the file's ROI of *another* number. Such a ROI was renumbered; its stored row belongs to someone else. The result is used only to **withhold**
numbers (`reference_pairing.pair_scan` leaves the ROI out until Update); it never decides what is carried (that stays with the hash,
``scan_carry``), so the rule "never carry by geometry or id alone" is untouched.

A ROI edited (moved, resized) keeps its number and matches nothing exactly: it is not reported, and its old numbers stay on screen dimmed as before.
Not caught: a ROI that was renumbered **and** edited before the Update (it matches no stored entry). The out-of-date marks still say so.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import TYPE_CHECKING

from ..domain.roi_links import is_reference
from ..domain.roi_model import AreaRoi
from .scan_store import layout_entry

if TYPE_CHECKING:
    from .scan_store import ScanHeader, StoredScan


def _geometry_key(entry: dict) -> str:
    """A layout entry without its number and role: what two entries must share to be the same ROI."""
    return json.dumps({k: v for k, v in entry.items() if k not in ("roi_id", "role")}, sort_keys=True, default=str)


def ids_with_changed_identity(stored: ScanHeader | StoredScan, rois: Sequence[AreaRoi]) -> frozenset[int]:
    """The numbers of ``rois`` (sample or reference) whose row in ``stored`` belongs to another ROI (see the module docstring). Empty when the file holds
    no layout record or nothing was renumbered."""
    if not stored.layouts:
        return frozenset()
    keys_of_id: dict[int, set[str]] = {}  # the file's geometry of each number (a number can have several layouts)
    ids_of_key: dict[str, set[int]] = {}
    for text in stored.layouts.values():
        for entry in json.loads(text)["rois"]:
            key, roi_id = _geometry_key(entry), int(entry["roi_id"])
            keys_of_id.setdefault(roi_id, set()).add(key)
            ids_of_key.setdefault(key, set()).add(roi_id)
    changed: set[int] = set()
    for roi in rois:
        roi_id = int(roi.area_roi_id)
        own = keys_of_id.get(roi_id)
        if own is None:  # a number the file never had: added after the scan, "not in the scan file" already says it
            continue
        key = _geometry_key(layout_entry(roi, is_reference(roi)))
        if key not in own and ids_of_key.get(key, set()) - {roi_id}:
            changed.add(roi_id)
    return frozenset(changed)
