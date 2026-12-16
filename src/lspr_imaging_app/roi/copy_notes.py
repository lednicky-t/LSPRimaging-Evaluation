"""Extra sentences for the status line after ROIs were copied: Copy / Paste, Array and Find* (ROIs tab audit 2026-12-16, D1 and D2).

- **D1** (maintainer's choice (a)): a copy takes the geometry its original has on the cube on screen and keeps it on every cube, without the original's
  changes between cubes. When an original has such changes, the line says so.
- **D2**: links are kept only between ROIs copied together, so a copy of a sample whose reference ROI was not copied with it measures against nothing
  (its results are missing). The line says how many new ROIs that is.

Pure reading of the toolbox (no Qt); each returns ``""`` when there is nothing to say, else a sentence that starts with a space.
"""

from __future__ import annotations

from collections.abc import Iterable


def _names(ids: list[int]) -> str:
    return ", ".join(str(i) for i in ids) if len(ids) <= 4 else f"{', '.join(str(i) for i in ids[:3])} and {len(ids) - 3} more"


def timeline_note(toolbox, roi_ids: Iterable[int], cube: int | None) -> str:
    """D1: the originals in ``roi_ids`` that change between cubes, and what the copies take instead (their geometry on ``cube``, on every cube)."""
    moved = sorted(i for i in {int(r) for r in roi_ids} if toolbox.roi_by_id(i).timeline)
    if not moved:
        return ""
    one = len(moved) == 1
    where = "the base layout" if cube is None else f"cube {int(cube)}"
    return (
        f" ROI{'' if one else 's'} {_names(moved)} {'changes' if one else 'change'} between cubes: the copies take "
        f"{'its' if one else 'their'} place and size on {where} and keep {'it' if one else 'them'} on every cube."
    )


def no_reference_note(toolbox, new_ids: Iterable[int]) -> str:
    """D2: the new ROIs that are samples with no reference (no linked reference ROI, no rim), so their results are missing."""
    bare = sorted(i for i in {int(r) for r in new_ids} if toolbox.reference_source(i) == "none")
    if not bare:
        return ""
    one = len(bare) == 1
    return (
        f" {len(bare)} new ROI{'' if one else 's'} {'has' if one else 'have'} no reference, so {'its' if one else 'their'} results are missing: copy the "
        "linked reference ROIs together with their samples, or give the copies a rim (right-click > Add rim)."
    )
