"""What "Ignore ROI" can do to a selection (2026-12-19): one place for the menus of the Image panel and the ROI table, so both offer the same entries.

Pure (no Qt): ``AreaRoi.ignored`` is the flag, `RoiToolbox.set_roi_ignored` the command. Only sample ROIs can be ignored; a reference ROI is left as it is.
"""

from __future__ import annotations

from collections.abc import Iterable

from ..domain.roi_links import is_reference
from ..domain.roi_model import AreaRoi, AreaRoiGroup


def effectively_ignored(roi: AreaRoi) -> bool:
    """The ROI is ignored *now*: the flag is set and the ROI is a sample. A reference ROI cannot be ignored, so one that was ignored before it was made a
    reference is shown and counted as usual; the flag stays on it and holds again when it is made a sample again (as a rim's size is remembered)."""
    return roi.ignored and not is_reference(roi)


def ignore_counts(rois: Iterable[AreaRoi]) -> tuple[int, int]:
    """``(can_ignore, can_stop_ignoring)``: how many of ``rois`` are samples that are not ignored yet, and how many are ignored. A menu offers "Ignore" while the
    first is above 0 and "Stop ignoring" while the second is, so an entry is never offered that would change nothing."""
    can_ignore = can_stop = 0
    for roi in rois:
        if effectively_ignored(roi):
            can_stop += 1
        elif not is_reference(roi):
            can_ignore += 1
    return can_ignore, can_stop


def ignore_entry_texts(can_ignore: int, can_stop: int) -> tuple[str | None, str | None]:
    """The menu texts ``(ignore, stop_ignoring)``, each ``None`` while it would change nothing: "Ignore ROI" / "Ignore 3 ROIs", "Stop ignoring ROI" / "Stop ignoring 3 ROIs"."""

    def text(verb: str, count: int) -> str | None:
        return None if count <= 0 else f"{verb} ROI" if count == 1 else f"{verb} {count} ROIs"

    return text("Ignore", can_ignore), text("Stop ignoring", can_stop)


def roi_ignore_targets(rois: Iterable[AreaRoi], ignored: bool) -> list[AreaRoi]:
    """The ROIs of ``rois`` the command would change: samples whose flag is not ``ignored`` yet (a reference ROI is left as it is: ignoring one would change the
    pooled reference of every sample linked to it, a second scientific change)."""
    return [roi for roi in rois if not is_reference(roi) and roi.ignored != ignored]


def ignore_label(count: int, ignored: bool) -> str:
    """The undo step's name: "Ignore ROI", "Stop ignoring 3 ROIs"."""
    word = "Ignore" if ignored else "Stop ignoring"
    return f"{word} ROI" if count == 1 else f"{word} {count} ROIs"


def group_members_without_ignored(rois: Iterable[AreaRoi], groups: Iterable[AreaRoiGroup]) -> tuple[tuple[int, ...], ...]:
    """The member ids of each group (`AreaRoiGroup.area_roi_ids`, in order) with the ignored ROIs taken out: what a calculation over a group (the learned weights of the
    response metric, the group's mean and spread) must be given, so an ignored ROI never enters a group's numbers."""
    ignored = {roi.area_roi_id for roi in rois if effectively_ignored(roi)}
    return tuple(tuple(i for i in group.area_roi_ids if i not in ignored) for group in groups)
