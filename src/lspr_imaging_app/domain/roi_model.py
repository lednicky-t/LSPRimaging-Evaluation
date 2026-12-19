"""ROI dataclasses (sketch §7 "ROI Toolbox", §10).

Ported near-verbatim from ``domain/models.py`` on ``develop``/``main`` -
``RoiMask``, ``AreaRoi``, ``AreaRoiGroup``, ``RoiArrayGroup``,
``AreaRoiDetectionSettings`` (the ROI Toolbox's own owned state and
detection settings, per CLAUDE.md's "Module boundaries"). No logic changed.

Since 2026-11-18 (``docs/roi_shapes_and_linking_plan_2026-11-18.md``) a ROI has a **shape** (``Circle`` / ``Rectangle`` / ``MaskShape``) and a
**border** (gap + thickness from the shape's edge), both in ``roi_shapes.py``, and a ``role`` (sample / reference) with links; the loose
``sample_diameter_px`` / ``*_geometry_type`` / mask / ring-diameter fields of the first port are gone.

Lives in `domain/` since 2026-11-02 (moved from `roi/model.py`, layering): `image_tools` and `storage` use these classes, and `roi/`
sits above `image_tools`. It imports nothing from the app.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from .roi_shapes import Border, Circle, Rectangle, Shape, remap_rectangle
from .roi_shapes import RoiMask  # re-exported (see __all__): it used to live in this module

__all__ = [
    "AreaRoi",
    "AreaRoiDetectionSettings",
    "AreaRoiGroup",
    "GEOMETRY_SCOPES",
    "LayoutPoint",
    "RoiArrayGroup",
    "RoiGeometry",
    "RoiGeometryChange",
    "RoiMask",
    "RoiTimeline",
    "SCOPE_INDIVIDUAL",
    "SCOPE_PERSISTENT",
    "base_geometry",
    "geometry_at",
    "resolved_at",
]

SCOPE_PERSISTENT = "persistent"
SCOPE_INDIVIDUAL = "individual"
GEOMETRY_SCOPES = (SCOPE_PERSISTENT, SCOPE_INDIVIDUAL)


class RoiGeometry(NamedTuple):
    """The part of a ROI that can differ from cube to cube: where it is, what shape it has (sizes in pixels) and its border
    (``None`` = the shared default border, see `roi_shapes`)."""

    center_x: float
    center_y: float
    shape: Shape
    border: Border | None


@dataclass(frozen=True, slots=True)
class RoiGeometryChange:
    """One committed edit of a ROI's geometry at a cube (the ROI twin of the mask's `MaskChange`).

    ``scope="persistent"``: this cube and every later cube, until a later persistent change supersedes it.
    ``scope="individual"``: this cube only. By **cube**, not by wavelength: the position is stored in the
    reference frame and the chromatic correction carries it to each wavelength of the cube."""

    cube: int
    scope: str
    geometry: RoiGeometry


class LayoutPoint(NamedTuple):
    """One point on the *layout* timeline: a cube where the layout (all ROIs together) changes.

    The layout has one kind per cube, whichever ROIs changed there (`RoiToolbox._write_geometry` keeps it so):
    ``"persistent"`` = from this cube on, until the next persistent point; ``"individual"`` = this cube only."""

    kind: str
    roi_ids: tuple[int, ...]  # the ROIs with a change authored here, ascending


def _change_at(changes: tuple[RoiGeometryChange, ...], cube: int) -> RoiGeometryChange | None:
    """The change authored at `cube` in a tuple sorted by cube (at most one per cube)."""
    index = bisect_left(changes, int(cube), key=lambda change: change.cube)
    if index < len(changes) and changes[index].cube == int(cube):
        return changes[index]
    return None


@dataclass(frozen=True, slots=True)
class RoiTimeline:
    """The geometry changes of one ROI, immutable (an edit builds a new timeline, so undo just puts the old one back).

    Resolution at a cube (`geometry_at`), the Mask rule: an individual change at exactly that cube wins, else the
    latest persistent change at or before it, else ``None`` (the ROI's base geometry applies)."""

    persistent: tuple[RoiGeometryChange, ...] = ()
    """Sorted by cube, at most one per cube."""
    individual: tuple[RoiGeometryChange, ...] = ()
    """Sorted by cube, at most one per cube."""

    def __bool__(self) -> bool:
        return bool(self.persistent or self.individual)

    def changes(self) -> tuple[RoiGeometryChange, ...]:
        return self.persistent + self.individual

    def geometry_at(self, cube: int) -> RoiGeometry | None:
        for change in self.individual:
            if change.cube == cube:
                return change.geometry
            if change.cube > cube:
                break
        latest: RoiGeometry | None = None
        for change in self.persistent:
            if change.cube > cube:
                break
            latest = change.geometry
        return latest

    def with_change(self, cube: int, scope: str, geometry: RoiGeometry) -> RoiTimeline:
        """A new timeline with this change written (replacing a change of the same scope at the same cube)."""
        if scope not in GEOMETRY_SCOPES:
            raise ValueError(f"scope must be one of {GEOMETRY_SCOPES}, got {scope!r}")
        change = RoiGeometryChange(int(cube), scope, geometry)
        kept = [c for c in (self.persistent if scope == SCOPE_PERSISTENT else self.individual) if c.cube != change.cube]
        merged = tuple(sorted([*kept, change], key=lambda c: c.cube))
        return replace(self, persistent=merged) if scope == SCOPE_PERSISTENT else replace(self, individual=merged)

    def without_cube(self, cube: int) -> RoiTimeline:
        """A new timeline with every change authored at `cube` removed (both scopes)."""
        return RoiTimeline(
            tuple(c for c in self.persistent if c.cube != cube), tuple(c for c in self.individual if c.cube != cube)
        )

    def has_persistent_at(self, cube: int) -> bool:
        return _change_at(self.persistent, cube) is not None

    def has_individual_at(self, cube: int) -> bool:
        return _change_at(self.individual, cube) is not None

    def without_individual_at(self, cube: int) -> RoiTimeline:
        """A new timeline without the individual change at `cube` (``self`` when there is none)."""
        if not self.has_individual_at(cube):
            return self
        return replace(self, individual=tuple(c for c in self.individual if c.cube != cube))

    def persistent_made_individual(self, cube: int) -> RoiTimeline:
        """A new timeline where the persistent change at `cube`, if any, is an individual change at `cube`: the same
        geometry, now valid on this cube only (the cubes after it go back to the earlier change or the base geometry).
        ``self`` when there is no persistent change there."""
        change = _change_at(self.persistent, cube)
        if change is None:
            return self
        without = replace(self, persistent=tuple(c for c in self.persistent if c.cube != cube))
        return without.with_change(cube, SCOPE_INDIVIDUAL, change.geometry)

    def individual_made_persistent(self, cube: int) -> RoiTimeline:
        """A new timeline where the individual change at `cube`, if any, is a persistent change at `cube`: the same
        geometry, now valid from this cube on (``self`` when there is no individual change there)."""
        change = _change_at(self.individual, cube)
        if change is None:
            return self
        return self.without_individual_at(cube).with_change(cube, SCOPE_PERSISTENT, change.geometry)

    def mapped(self, remap_point: Callable[[float, float], tuple[float, float]]) -> RoiTimeline:
        """The same changes with every centre passed through `remap_point` (rotate / flip / crop follow)."""

        def moved(change: RoiGeometryChange) -> RoiGeometryChange:
            g = change.geometry
            x, y = remap_point(g.center_x, g.center_y)
            shape = remap_rectangle(g.shape, g.center_x, g.center_y, remap_point) if isinstance(g.shape, Rectangle) else g.shape
            return RoiGeometryChange(change.cube, change.scope, g._replace(center_x=x, center_y=y, shape=shape))

        return RoiTimeline(tuple(moved(c) for c in self.persistent), tuple(moved(c) for c in self.individual))

    def cubes(self) -> tuple[int, ...]:
        """Every cube at which a change was authored."""
        return tuple(sorted({c.cube for c in self.changes()}))


@dataclass(slots=True)
class AreaRoi:
    area_roi_id: int
    center_x: float
    center_y: float
    shape: Shape = Circle(20.0)
    """The ROI's own region (`roi_shapes`: ``Circle``, ``Rectangle`` or ``MaskShape``). Part of the **base** geometry (see `timeline`)."""
    border: Border | None = None
    """The built-in reference region (`roi_shapes.Border`): ``None`` follows the shared default (``AreaRoiDetectionSettings.default_border()``),
    ``NO_BORDER`` has none. Part of the base geometry. Defined from the shape's edge, so it follows the shape when that is resized."""
    sample_color_hex: str | None = None
    reference_color_hex: str | None = None
    score: float = 0.0
    support_mean_radius_px: float = 0.0
    support_radius_std_px: float = 0.0
    support_value_mean: float = 0.0
    support_value_std: float = 0.0
    quality_score: float = 0.0
    inferred: bool = False
    array_id: str | None = None
    label: str | None = None
    created_by: str = "user"
    notes: str | None = None
    # Per-wavelength position overrides, keyed by the same (spectral_cube_index,
    # wavelength_nm) tuple used everywhere else as the image identity. Only one
    # position is stored for an ROI at all - center_x/center_y, on the reference
    # image. Every other (cube, wavelength) position is computed on demand from that center
    # through the chromatic-correction affine for that key and is never written back
    # here. The one exception is a manual nudge while viewing a non-reference
    # wavelength, which writes into this dict instead of center_x/center_y and
    # survives until the next chromatic re-fit clears it out from under it. So in
    # practice this dict is empty for the overwhelming majority of ROIs and only
    # ever holds a handful of deliberate manual edits.
    per_wavelength: dict[tuple[int, float], tuple[float, float]] | None = None
    timeline: RoiTimeline | None = None
    """Geometry edits by cube (see `RoiTimeline`). ``None`` / empty: the ROI has one geometry for every cube, the fields
    above (its **base** geometry). Identity (id, label, colours, group, array) is never on the timeline."""
    role: str = "sample"
    """``"sample"`` (an analysis unit: its own region is the sample) or ``"reference"`` (its own region is a reference that
    samples link to; it has no reference of its own and is not an analysis unit). Identity, never on the timeline. Rules:
    `domain/roi_links.py`; plan: ``docs/roi_shapes_and_linking_plan_2026-11-18.md``."""
    reference_roi_ids: tuple[int, ...] = ()
    """On a sample: the ids of the reference ROIs it is linked to, ascending. Empty: the sample uses its built-in reference
    (the ring). Non-empty: the linked references *are* its reference and the ring is not used (its diameters are kept, so
    unlinking brings it back). Always empty on a reference ROI. Ids follow renumbering (`RoiToolbox`)."""
    ignored: bool = False
    """The user left this sample ROI out of every calculation and display of numbers (2026-12-19, `docs/roi_ignore_design_2026-12-19.md`), like an ignored cube or
    wavelength: its geometry, number and scan row stay, so no other ROI's number shifts. **Not part of the scan's cell hash**: the scan still reads it and it still
    excludes its pixels from its neighbours' reference rings, so ignoring or un-ignoring never makes a stored number stale. Only samples can be ignored (identity,
    never on the timeline). `RoiToolbox.sample_ids` is the one gate that drops it."""


@dataclass(slots=True)
class AreaRoiGroup:
    group_id: str
    name: str
    sample_color_hex: str = "#f59e0b"
    reference_color_hex: str = "#38bdf8"
    area_roi_ids: list[int] = field(default_factory=list)


@dataclass(slots=True)
class RoiArrayGroup:
    """Persisted grid recipe tying together AreaRoi members stamped as a periodic array.

    This is the recipe, not a duplicate of member geometry: rows/cols/spacing/anchor
    can be edited later to regenerate or nudge the whole array as a unit.
    (anchor_x_px, anchor_y_px) is the position of the row=0, col=0 member, not
    the array's visual center.
    """

    array_id: str
    label: str
    rows: int
    cols: int
    spacing_x_px: float
    spacing_y_px: float
    anchor_x_px: float
    anchor_y_px: float
    rotation_deg: float = 0.0
    member_area_roi_ids: list[int] = field(default_factory=list)
    spec: dict[str, object] = field(default_factory=dict)
    """A **manual** array (Array, `roi/array_layout.ArraySpec`): the settings it was made from, so it can be edited later. Empty for an
    array the detector made. The positions of the members are still the truth; this is the recipe that regenerates them."""
    unit_size: int = 1
    """Manual array: ROIs per node (the selection that was repeated). ``member_area_roi_ids`` is node-major: row-major nodes, ``unit_size`` ids each."""
    seed_node: int = 0
    """Manual array: row-major index of the node the original selection occupies (its ROIs keep their ids and are in ``member_area_roi_ids`` there)."""


@dataclass(slots=True)
class AreaRoiDetectionSettings:
    mode: str = "dark"
    intensity_min_value: float | None = None
    intensity_max_value: float | None = None
    mask_mode: str = "absolute"
    mask_profile_sigma_px: float = 48.0
    mask_relative_threshold_fraction: float = 0.18
    mask_local_contrast_sigma_px: float = 8.0
    mask_local_contrast_z_threshold: float = 3.0
    sample_diameter_px: float = 20.0
    border_gap_px: float = 4.0
    border_thickness_px: float = 4.0
    """The shared default border (gap and thickness from a shape's edge): what a ROI without its own border uses. With the default 20 px
    sample, 4 + 4 px is the 28 / 36 px ring the app always started with."""
    ignore_marked_pixels: bool = False
    ignored_intensity_value: float | None = None
    ignored_intensity_min_value: float | None = None
    ignored_intensity_max_value: float | None = None
    array_rows: int = 0
    array_cols: int = 0
    array_spacing_px: int = 0
    # How each ROI pair's masked pixels become the per-wavelength
    # sample/reference value ("mean"/"median"/"trimmed_mean"/"plane_fit"), and
    # how those two values combine into the final value - the actual reduction
    # math lives in analysis/reduction.py (moved out of roi/ 2026-09-21), this
    # is just the selected method name. Shared across every ROI pair - no
    # per-ROI override yet. No trimmed_mean_fraction field: that's a fixed
    # constant (analysis/reduction.py's DEFAULT_TRIMMED_MEAN_FRACTION), not a
    # per-session setting.
    reduction_method: str = "mean"
    formula_key: str = "absorbance"

    def default_border(self) -> Border:
        """The shared default border as a `Border`."""
        return Border(float(self.border_gap_px), float(self.border_thickness_px))


def base_geometry(roi: AreaRoi) -> RoiGeometry:
    return RoiGeometry(roi.center_x, roi.center_y, roi.shape, roi.border)


def geometry_at(roi: AreaRoi, cube: int | None) -> RoiGeometry:
    """The ROI's geometry at `cube`: the timeline's answer if it has one there, else the base geometry
    (``cube=None``: the base)."""
    if cube is not None and roi.timeline:
        resolved = roi.timeline.geometry_at(int(cube))
        if resolved is not None:
            return resolved
    return base_geometry(roi)


def resolved_at(roi: AreaRoi, cube: int | None) -> AreaRoi:
    """`roi` itself when it has no timeline, else a copy whose geometry fields are the ones valid at `cube`
    (no timeline on the copy). What drawing and analysis read, so they never see the timeline."""
    if not roi.timeline:
        return roi
    g = geometry_at(roi, cube)
    return replace(
        roi,
        center_x=g.center_x,
        center_y=g.center_y,
        shape=g.shape,
        border=g.border,
        timeline=None,
    )
