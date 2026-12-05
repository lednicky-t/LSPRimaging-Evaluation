"""Which ROIs a scan covers (2026-12-04, maintainer: Update and Complete scan work on the selected ROIs, or on all when nothing is selected).

Pure, no Qt."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class RoiScope:
    roi_ids: frozenset[int] | None  # None = every ROI
    selected: int = 0  # how many of them the user selected
    added_references: int = 0  # linked reference ROIs added because a selected sample is measured against them


def roi_scope(selection: Collection[int], existing: Iterable[int], references_of: Callable[[int], Iterable[int]]) -> RoiScope:
    """The scope of a scan for a ROI ``selection``. Ids that no longer exist are ignored; with nothing selected the scan covers every ROI.
    A selected sample brings its linked reference ROIs (its numbers are meaningless without theirs); the count says how many were added."""
    known = {int(i) for i in existing}
    chosen = {int(i) for i in selection} & known
    if not chosen:
        return RoiScope(None)
    references = {int(r) for i in chosen for r in references_of(i)} & known
    added = references - chosen
    return RoiScope(frozenset(chosen | added), len(chosen), len(added))
