"""Which ROIs the ROI table's "Show" filter hides (2026-12-19, maintainer request: hide the reference ROIs, or one shape, in the table and in every select-all).

Pure (no Qt). The user switches **types** off; a ROI is hidden when **any** of its own types is switched off. The types:

* role: ``sample``, ``reference``;
* shape: ``circle``, ``rectangle``, ``map`` (pixel map); a shape the app does not know has no shape type, so no entry hides it;
* rim, **samples only** (a reference has no rim, so the rim entries never hide one): ``rim`` = the sample measures against its **own rim** (its rim is on and it is
  not linked to a reference ROI), ``no_rim`` = every other sample. This is the ring of the Type column's pictogram (`panels/roi_table/rows.icon_of`), so the
  menu's pictograms and the table agree; `tests/unit/test_lspri_roi_view_filter.py` pins that;
* state: ``ignored`` (`roi/ignoring.effectively_ignored`).

The filter is a **view** setting: a hidden ROI stays in the scan, the plots, the calculations and the image. It only leaves the table's rows and every selection
(`SelectionModule`, which asks `hidden_roi_ids` through a resolver the app wiring gives it). Saved with the session (schema 1.25).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable

from ..domain.roi_links import is_reference
from ..domain.roi_model import AreaRoi
from ..domain.roi_shapes import Border, Circle, MaskShape, Rectangle, effective_border
from .ignoring import effectively_ignored

TYPE_SAMPLE, TYPE_REFERENCE = "sample", "reference"
TYPE_CIRCLE, TYPE_RECTANGLE, TYPE_MAP = "circle", "rectangle", "map"
TYPE_RIM, TYPE_NO_RIM = "rim", "no_rim"
TYPE_IGNORED = "ignored"

ALL_TYPES = (TYPE_SAMPLE, TYPE_REFERENCE, TYPE_CIRCLE, TYPE_RECTANGLE, TYPE_MAP, TYPE_RIM, TYPE_NO_RIM, TYPE_IGNORED)

TYPE_LABELS = {
    TYPE_SAMPLE: "Samples",
    TYPE_REFERENCE: "References",
    TYPE_CIRCLE: "Circles",
    TYPE_RECTANGLE: "Rectangles",
    TYPE_MAP: "Pixel maps",
    TYPE_RIM: "Samples with own rim",
    TYPE_NO_RIM: "Samples without own rim",
    TYPE_IGNORED: "Ignored ROIs",
}
"""The menu's words; ``TYPE_NO_RIM`` covers a sample linked to references as well (its rim, if any, is dormant while it is linked)."""


def clean_types(raw: Iterable[object]) -> frozenset[str]:
    """The known types in ``raw``: what a saved session may hold (a type this build does not know is left out, so a file from a newer build still loads)."""
    return frozenset(item for item in raw if isinstance(item, str) and item in ALL_TYPES)


def types_of(roi: AreaRoi, default_border: Border, reference_ids: Collection[int]) -> frozenset[str]:
    """Every type of ``roi``. ``reference_ids``: the ids of all reference ROIs (a link to an id that is not one does not count as a link)."""
    types: set[str] = set()
    if is_reference(roi):
        types.add(TYPE_REFERENCE)
    else:
        types.add(TYPE_SAMPLE)
        own_rim = effective_border(roi.border, default_border).enabled and not any(i in reference_ids for i in roi.reference_roi_ids)
        types.add(TYPE_RIM if own_rim else TYPE_NO_RIM)
    if isinstance(roi.shape, Circle):
        types.add(TYPE_CIRCLE)
    elif isinstance(roi.shape, Rectangle):
        types.add(TYPE_RECTANGLE)
    elif isinstance(roi.shape, MaskShape):
        types.add(TYPE_MAP)
    if effectively_ignored(roi):
        types.add(TYPE_IGNORED)
    return frozenset(types)


def _reference_ids(rois: Iterable[AreaRoi]) -> frozenset[int]:
    return frozenset(roi.area_roi_id for roi in rois if is_reference(roi))


def hidden_roi_ids(rois: Collection[AreaRoi], default_border: Border, hidden: Collection[str]) -> frozenset[int]:
    """The ids of the ROIs of ``rois`` that have a type in ``hidden`` (nothing switched off: nothing hidden, and no ROI is looked at)."""
    if not hidden:
        return frozenset()
    switched_off = frozenset(hidden)
    references = _reference_ids(rois)
    return frozenset(roi.area_roi_id for roi in rois if types_of(roi, default_border, references) & switched_off)


def type_counts(rois: Collection[AreaRoi], default_border: Border) -> dict[str, int]:
    """How many ROIs of ``rois`` have each type (every type is a key): the numbers the menu shows next to its entries."""
    counts = dict.fromkeys(ALL_TYPES, 0)
    references = _reference_ids(rois)
    for roi in rois:
        for kind in types_of(roi, default_border, references):
            counts[kind] += 1
    return counts
