"""Which stored scan cells are still the numbers of a ROI after the ROI list changed (2026-12-04, maintainer request: adding or removing a
ROI must not throw the other ROIs' results away).

The scan file has one row per ROI, and deleting or reordering ROIs renumbers them, so a stored row may now belong to another number. **A cell
is carried only when its stored hash proves it**: the hash of the ROI's current inputs, made with the old number and row
(``cell_hashes(identities=...)``), equals the stored one. That is the same "same hash => same numbers" rule the out-of-date check relies on,
so a carried number is exactly what a scan would give now. Everything else is left behind (it stays in ``scan.previous.h5``) and is scanned
again; with background removal that cuts the ROIs out of its estimate every number depends on every ROI, so nothing can be carried.

The stored ROI layouts (readable JSON) only suggest *which* old row to test; they never decide. Pure, no Qt, no files.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import numpy as np

from .scan_fingerprint import cell_hashes
from .scan_jobs import ScanPlan

MAX_ROUNDS = 4
"""Most old rows tried per ROI (each round hashes the whole plan once). More than one only for ROIs of identical geometry or with several
stored layouts of the same shape; a ROI left over is scanned again."""


@dataclass(frozen=True)
class Carry:
    carried: np.ndarray  # bool [cube of plan, roi of plan]: the cell is stored (under ``source_row``) and still current
    source_row: np.ndarray  # int [cube of plan, roi of plan]: the old file's ROI row it comes from; -1 where not carried

    @property
    def cells(self) -> int:
        return int(self.carried.sum())

    @property
    def rows_moved(self) -> bool:
        """Some carried cell sits in another row than before (the ROIs were renumbered)."""
        return bool((self.carried & (self.source_row != np.arange(self.carried.shape[1]))).any())


def _shape_key(entry: dict) -> str:
    """One ROI entry of a layout JSON without its number: what two entries must share to be worth testing."""
    return json.dumps({k: v for k, v in entry.items() if k != "roi_id"}, sort_keys=True)


def candidate_rows(
    plan: ScanPlan, new_layouts: Iterable[tuple[str, str]], old_roi_ids: Sequence[int], old_layouts: Iterable[str],
) -> list[list[int]]:
    """For every ROI of ``plan``: the rows of the old file that may hold its numbers, the same number and row first. ``new_layouts``:
    ``(rois.key, layout JSON)`` of the plan's ROI sets; ``old_layouts``: the layout JSONs stored in the old file."""
    old_row = {int(roi_id): row for row, roi_id in enumerate(old_roi_ids)}
    rows_by_shape: dict[str, list[int]] = {}
    for text in old_layouts:
        for entry in json.loads(text)["rois"]:
            row = old_row.get(int(entry["roi_id"]))
            if row is not None:
                known = rows_by_shape.setdefault(_shape_key(entry), [])
                if row not in known:
                    known.append(row)
    found: list[list[int]] = [[] for _ in plan.roi_ids]
    for _key, text in new_layouts:
        for k, entry in enumerate(json.loads(text)["rois"]):
            for row in rows_by_shape.get(_shape_key(entry), ()):
                if row not in found[k]:
                    found[k].append(row)
    for k, roi_id in enumerate(plan.roi_ids):
        own = old_row.get(int(roi_id))
        found[k].sort(key=lambda row: (row != own, row != k, row))
    return found


def find_carry(plan: ScanPlan, hashes: np.ndarray, old_roi_ids: Sequence[int], old_hash: np.ndarray, candidates: list[list[int]]) -> Carry:
    """``hashes``: ``cell_hashes(plan)``; ``old_hash``: ``uint64 [cube of plan, old roi row]``, 0 = never computed."""
    n_cube, n_roi = hashes.shape
    carried = np.zeros((n_cube, n_roi), dtype=bool)
    source = np.full((n_cube, n_roi), -1, dtype=np.intp)
    for attempt in range(MAX_ROUNDS):
        tried = {k: rows[attempt] for k, rows in enumerate(candidates) if attempt < len(rows) and not carried[:, k].all()}
        if not tried:
            break
        identities = [(int(old_roi_ids[tried[k]]), tried[k]) if k in tried else (int(plan.roi_ids[k]), k) for k in range(n_roi)]
        unchanged = all(identity == (int(plan.roi_ids[k]), k) for k, identity in enumerate(identities))
        trial = hashes if unchanged else cell_hashes(plan, identities=identities)
        for k, row in tried.items():
            match = ~carried[:, k] & (old_hash[:, row] != 0) & (old_hash[:, row] == trial[:, k])
            carried[match, k] = True
            source[match, k] = row
    return Carry(carried, source)
