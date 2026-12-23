"""Chosen parts of another session put into this one: pure, Qt-free, the inputs never changed. Design and decisions:
`docs/session_parts_import_design_2026-12-22.md`.

What each part needs follows from the space it lives in (`docs/image_tools_coordinate_spaces.md`):

- *ROIs, chromatic fits and landmarks, the position correction live in processed space* (after rotate / flip / crop). Placed "on the
  same camera pixels", they go through ``G`` = source processed -> raw -> target processed (`combined_geometry_affine_xy`, raw images
  aligned at their top-left pixel). ROIs may instead keep their numbers (the user's choice when the geometries differ, D3); the
  chromatic and position corrections always follow the pixels (they describe the optics and the sample, not a place on the screen).
- When the import brings a new rotation / flip / crop, what this session keeps in processed space follows it, as a rotation in the
  Image tools tab moves it (`roi_geometry_sync.py`): the ROIs (unless the user keeps their numbers), the chromatic fits, the position
  correction.
- *Masks live in raw space*, keyed by frame. Only the source's first masked cube is imported (D4), into the target's first cube.
- Settings that hold no position are copied.

Nothing is recalculated; every left-out item is counted and named in the report (never a silent skip).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum

import numpy as np

from ..domain.roi_model import AreaRoi, AreaRoiGroup, RoiArrayGroup
from ..domain.roi_shapes import reach_radius
from ..image_tools.chromatic.geometry_follow import as_3x3, conjugated_model, grid_following, moved_landmark
from ..image_tools.chromatic.model import ChromaticTransformModel
from ..image_tools.chromatic.model_table import ModelTable
from ..image_tools.corrections.position_table import PositionTable
from ..image_tools.geometry.model import CropDefinition, GeometrySettings
from ..image_tools.geometry.transform import combined_geometry_affine_xy, spatial_output_shape
from ..image_tools.mask.model import MaskChange
from ..roi.rasterize import remap_roi_mask_by
from ..roi.remap import remap_roi_geometry
from .session import SessionState

logger = logging.getLogger(__name__)

_IDENTITY = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
_IDENTITY_TOLERANCE = 1e-9


class Part(str, Enum):
    """What the user can tick. The value is the word written in `imported_parts.json`."""

    ROIS = "rois"  # shapes, positions, groups, arrays
    ROI_NUDGES = "roi_nudges"  # per-wavelength nudges (with ROIS)
    ROI_TIMELINE = "roi_timeline"  # per-cube moves (with ROIS; same dataset only)
    DETECTION = "detection_settings"
    GEOMETRY = "geometry"  # rotation, flip, crop, calibration
    CHROMATIC = "chromatic"  # settings + fits (+ landmarks on the same dataset)
    BACKGROUND = "background"
    POSITION_CORRECTION = "position_correction"  # same dataset only
    MASK = "mask"
    MASK_SETTINGS = "mask_settings"
    ANALYSIS_SETTINGS = "analysis_settings"
    FRAME_ROLES = "frame_roles"  # same dataset only
    PLAN = "plan_edits"  # same dataset only
    RI_TABLE = "refractive_index"
    PLOT_LOOKS = "plot_looks"


SAME_DATASET_ONLY = frozenset({Part.ROI_TIMELINE, Part.POSITION_CORRECTION, Part.FRAME_ROLES, Part.PLAN})
"""Parts that are measured on, or keyed by, the source's own cubes and frames."""

REPLACE, ADD = "replace", "add"
MASK_AT_WAVELENGTHS, MASK_ONE = "at_wavelengths", "one_mask"
PLACE_ON_PIXELS, PLACE_BY_NUMBERS = "pixels", "numbers"

# The `SessionParts` fields (`app_wiring/session.py`) whose modules a merged state touches; the wiring restores only those.
TOUCH_GEOMETRY, TOUCH_MASK, TOUCH_CHROMATIC, TOUCH_BACKGROUND = "geometry", "mask", "chromatic", "background"
TOUCH_ROIS, TOUCH_ANALYSIS, TOUCH_FRAME_ROLES, TOUCH_PLAN = "roi_toolbox", "analysis_settings", "frame_roles", "experiment_plan"
TOUCH_LINE_ORDER, TOUCH_PLOT_AXES, TOUCH_CORRECTIONS, TOUCH_SELECTION = "line_order", "plot_axes", "corrections", "selection"


# -- what is known about the two datasets -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class DatasetFacts:
    """The facts about a dataset the merge needs. ``raw_shape`` None: not known (the source's dataset could not be read and it
    has no mask to tell). ``wavelengths_by_cube`` empty: the cubes are not known."""

    raw_shape: tuple[int, int] | None
    wavelengths_by_cube: Mapping[int, tuple[float, ...]] = field(default_factory=dict)

    @property
    def cubes(self) -> tuple[int, ...]:
        return tuple(sorted(self.wavelengths_by_cube))

    @property
    def first_cube(self) -> int | None:
        cubes = self.cubes
        return cubes[0] if cubes else None

    def has_frame(self, cube: int, wavelength: float) -> bool:
        return float(wavelength) in self.wavelengths_by_cube.get(int(cube), ())


def source_raw_shape(state: SessionState, facts: DatasetFacts | None) -> tuple[int, int] | None:
    """The source's raw image size: from its dataset when that was read, else from its masks (stored in raw pixels at full size)."""
    if facts is not None and facts.raw_shape is not None:
        return tuple(facts.raw_shape)
    for change in state.mask_changes:
        return tuple(change.shape)
    return None


# -- the user's choices -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ImportChoices:
    parts: frozenset[Part]
    rois_mode: str = REPLACE  # REPLACE / ADD
    mask_mode: str = REPLACE  # REPLACE / ADD (ADD only with MASK_ONE)
    mask_source: str = MASK_AT_WAVELENGTHS  # MASK_AT_WAVELENGTHS / MASK_ONE
    one_mask_key: tuple[int, float | None] | None = None  # MASK_ONE: (cube, start wavelength; None = whole cube) of the source change
    include_individual_masks: bool = False  # MASK_AT_WAVELENGTHS: also the cube's one-frame masks
    placement: str = PLACE_ON_PIXELS  # imported ROIs when the geometries differ (D3)
    existing_rois_follow: bool = True  # this session's ROIs when the import brings a new rotation / flip / crop (D3)


def part_availability(
    source: SessionState, same_dataset: bool, source_facts: DatasetFacts | None, target: DatasetFacts
) -> dict[Part, str]:
    """For every part: "" when it can be ticked, else why not (shown as the tooltip of the greyed box)."""
    reasons: dict[Part, str] = {}
    other = "Only from a session of this same dataset: it is tied to that dataset's cubes or images."
    for part in Part:
        reasons[part] = other if (part in SAME_DATASET_ONLY and not same_dataset) else ""
    if not source.rois:
        for part in (Part.ROIS, Part.ROI_NUDGES, Part.ROI_TIMELINE):
            reasons[part] = reasons[part] or "The source session has no ROIs."
    if not any(roi.per_wavelength for roi in source.rois):
        reasons[Part.ROI_NUDGES] = reasons[Part.ROI_NUDGES] or "No ROI of the source session has a per-wavelength nudge."
    if not any(roi.timeline for roi in source.rois):
        reasons[Part.ROI_TIMELINE] = reasons[Part.ROI_TIMELINE] or "No ROI of the source session moves between cubes."
    if not source.mask_changes:
        reasons[Part.MASK] = "The source session has no mask."
    if not source.chromatic_models:
        reasons[Part.CHROMATIC] = reasons[Part.CHROMATIC] or "The source session has no chromatic fit."
    if not source.position_correction or source.position_correction.get("table") is None:
        reasons[Part.POSITION_CORRECTION] = reasons[Part.POSITION_CORRECTION] or "The source session has no position correction."
    if source.refractive_index is None:
        reasons[Part.RI_TABLE] = "The source session has no RI table."
    if source.plot_line_order is None and source.plot_axes is None:
        reasons[Part.PLOT_LOOKS] = "The source session has no plot looks set."
    if (source.chromatic_models and target.wavelengths_by_cube and not same_dataset
            and not {float(r.wavelength_nm) for r in source.chromatic_models.runs} & _all_wavelengths(target)):
        reasons[Part.CHROMATIC] = reasons[Part.CHROMATIC] or "None of the fitted wavelengths is in this dataset."
    return reasons


def _all_wavelengths(facts: DatasetFacts) -> set[float]:
    return {float(w) for wavelengths in facts.wavelengths_by_cube.values() for w in wavelengths}


def effective_geometry(geometry: GeometrySettings) -> GeometrySettings:
    """The geometry the processed image follows: with the image tools off, processed = raw."""
    if geometry.image_tools_enabled:
        return geometry
    return replace(geometry, rotation_angle_deg=0.0, flip_horizontal=False, flip_vertical=False, crop=CropDefinition())


def placement_map(
    source_geometry: GeometrySettings, source_raw: tuple[int, int] | None, target_geometry: GeometrySettings, target_raw: tuple[int, int]
) -> np.ndarray:
    """``G``: source processed pixel -> target processed pixel through the same raw pixel. An unknown source size is taken as the
    target's (the report says so)."""
    return combined_geometry_affine_xy(
        tuple(source_raw or target_raw), effective_geometry(source_geometry), effective_geometry(target_geometry), new_raw_shape=tuple(target_raw)
    )


def is_identity(matrix: np.ndarray) -> bool:
    return bool(np.allclose(np.asarray(matrix, dtype=np.float64)[:2, :3], _IDENTITY, atol=_IDENTITY_TOLERANCE))


def geometries_differ(
    source: SessionState, current: SessionState, choices: ImportChoices, source_raw: tuple[int, int] | None, target_raw: tuple[int, int]
) -> bool:
    """Whether the imported ROIs would land elsewhere by number than by pixel: the question of the D3 prompt."""
    target_geometry = source.geometry if Part.GEOMETRY in choices.parts else current.geometry
    return not is_identity(placement_map(source.geometry, source_raw, target_geometry, target_raw))


# -- the report -------------------------------------------------------------------------------------------------------------


@dataclass
class ImportReport:
    """What the import did, for the summary, the log and `imported_parts.json`. ``notes``: one readable line per thing left out,
    changed or assumed."""

    rois_imported: int = 0
    rois_skipped_on_existing: int = 0
    rois_outside_image: int = 0
    links_dropped: int = 0
    nudges_dropped: int = 0
    mask_shapes_lost: int = 0
    existing_rois_moved: int = 0
    masks_imported: int = 0
    masks_left_out: int = 0
    chromatic_wavelengths: int = 0
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        return {key: value for key, value in self.__dict__.items()}


@dataclass(frozen=True)
class MaskAddPlan:
    """The one mask to OR into every mask change of the target from its first cube on (`ImportChoices.mask_mode` ADD). Needs the
    chromatic warp between frames, which only the live correction module knows: the wiring does it with `add_mask`."""

    mask: MaskChange  # persistent, whole cube, at the target's first cube


@dataclass(frozen=True)
class MergedSession:
    state: SessionState
    report: ImportReport
    touched: frozenset[str]  # the `SessionParts` fields to restore
    mask_add: MaskAddPlan | None = None
    placement: np.ndarray = field(default_factory=lambda: _IDENTITY.copy())  # the map the imported ROIs went through


# -- the merge --------------------------------------------------------------------------------------------------------------


def merge_parts(
    current: SessionState,
    source: SessionState,
    choices: ImportChoices,
    *,
    same_dataset: bool,
    source_facts: DatasetFacts | None,
    target: DatasetFacts,
) -> MergedSession:
    """`current` with the chosen parts of `source` in it. ``current`` must be a snapshot (`session_carry.snapshot_state`): the ROIs,
    groups and arrays are copied, never changed in place. ``target`` describes the open dataset (its raw size must be known)."""
    if target.raw_shape is None:
        raise ValueError("the open dataset's raw image size is needed")
    target_raw = tuple(target.raw_shape)
    parts = set(choices.parts)
    unavailable = {part for part, why in part_availability(source, same_dataset, source_facts, target).items() if why}
    for part in sorted(parts & unavailable, key=lambda p: p.value):
        logger.warning("Session-parts import: %s is not available and was left out", part.value)
    parts -= unavailable
    report = ImportReport()
    touched: set[str] = set()
    source_raw = source_raw_shape(source, source_facts)
    if source_raw is None and (Part.ROIS in parts or Part.CHROMATIC in parts or Part.POSITION_CORRECTION in parts):
        report.notes.append("The source dataset's image size is not known; it was taken as this dataset's.")
    elif source_raw is not None and tuple(source_raw) != target_raw:
        report.notes.append(f"The source images are {source_raw[1]} x {source_raw[0]} px, these {target_raw[1]} x {target_raw[0]} px "
                            f"(aligned at the top-left pixel).")

    new_geometry = _imported_geometry(source.geometry, target_raw, report) if Part.GEOMETRY in parts else current.geometry
    state = replace(current, geometry=new_geometry)
    if Part.GEOMETRY in parts:
        touched.add(TOUCH_GEOMETRY)
    follow = combined_geometry_affine_xy(  # this session's processed space -> the new one (identity when the geometry stays)
        target_raw, effective_geometry(current.geometry), effective_geometry(new_geometry)
    )
    pixels = placement_map(source.geometry, source_raw, new_geometry, target_raw)
    processed_shape = _processed_shape(target_raw, new_geometry)

    # ROIs: the existing ones follow a new geometry first, so the imported ones are compared with where they now are
    existing_rois, existing_groups, existing_arrays = current.rois, current.groups, current.arrays
    keep_existing = Part.ROIS not in parts or choices.rois_mode == ADD
    if keep_existing and not is_identity(follow) and existing_rois and choices.existing_rois_follow:
        existing_rois, existing_arrays, lost = _mapped_rois(existing_rois, existing_arrays, follow)
        report.existing_rois_moved = len(existing_rois)
        report.mask_shapes_lost += lost
        touched.add(TOUCH_ROIS)
    if Part.ROIS in parts:
        roi_map = pixels if choices.placement == PLACE_ON_PIXELS else _IDENTITY
        rois, groups, arrays = _imported_rois(source, parts, roi_map, source_facts, target, report)
        if choices.rois_mode == ADD:
            rois, groups, arrays = _added_rois(existing_rois, existing_groups, existing_arrays, rois, groups, arrays, report)
        else:
            state = replace(state, selected_roi_ids=())
            touched.add(TOUCH_SELECTION)
        report.rois_outside_image = sum(1 for roi in rois if not _inside(roi, processed_shape))
        state = replace(state, rois=rois, groups=groups, arrays=arrays)
        touched.add(TOUCH_ROIS)
    else:
        state = replace(state, rois=existing_rois, arrays=existing_arrays)
    if Part.DETECTION in parts:
        state = replace(state, detection_settings=replace(source.detection_settings))
        touched.add(TOUCH_ROIS)

    # chromatic correction: imported through the pixel map, or this session's own following the new geometry
    if Part.CHROMATIC in parts:
        state = _imported_chromatic(state, source, pixels, processed_shape, same_dataset, target, report)
        touched.add(TOUCH_CHROMATIC)
    elif not is_identity(follow) and (current.chromatic_models or current.chromatic_landmarks or current.chromatic_settings.chromatic_grid_bounds.enabled):
        state = _followed_chromatic(state, current, follow, processed_shape)
        touched.add(TOUCH_CHROMATIC)

    # position correction
    if Part.POSITION_CORRECTION in parts:
        state = replace(state, position_correction=_moved_position_block(source.position_correction, pixels, processed_shape, report))
        touched.add(TOUCH_CORRECTIONS)
    elif not is_identity(follow) and current.position_correction and current.position_correction.get("table") is not None:
        state = replace(state, position_correction=_moved_position_block(current.position_correction, follow, processed_shape, report))
        touched.add(TOUCH_CORRECTIONS)

    mask_add = None
    if Part.MASK in parts:
        state, mask_add = _imported_masks(state, source, choices, target, report)
        touched.add(TOUCH_MASK)
    if Part.MASK_SETTINGS in parts:
        state = replace(state, mask_settings=replace(source.mask_settings, histogram_mask=None, figure_mask=None))
        touched.add(TOUCH_MASK)
    if Part.BACKGROUND in parts:
        state = replace(state, background=replace(source.background))
        touched.add(TOUCH_BACKGROUND)
    if Part.ANALYSIS_SETTINGS in parts:
        state = replace(state, metric_settings=replace(source.metric_settings), statistics_settings=replace(source.statistics_settings))
        touched.add(TOUCH_ANALYSIS)
    if Part.FRAME_ROLES in parts:
        state = replace(state, frame_roles=source.frame_roles)
        touched.add(TOUCH_FRAME_ROLES)
    if Part.PLAN in parts:
        state = replace(state, plan_edits=source.plan_edits)
        touched.add(TOUCH_PLAN)
    if Part.RI_TABLE in parts:
        state = replace(state, refractive_index=source.refractive_index)
        touched.add(TOUCH_PLAN)
    if Part.PLOT_LOOKS in parts:
        state = replace(state, plot_line_order=source.plot_line_order, plot_axes=source.plot_axes)
        touched.update({TOUCH_LINE_ORDER, TOUCH_PLOT_AXES})
    return MergedSession(state=state, report=report, touched=frozenset(touched), mask_add=mask_add, placement=np.array(pixels))


# -- geometry ---------------------------------------------------------------------------------------------------------------


def _processed_shape(raw_shape: tuple[int, int], geometry: GeometrySettings) -> tuple[int, int]:
    if not geometry.image_tools_enabled:
        return (int(raw_shape[0]), int(raw_shape[1]))
    height, width = spatial_output_shape(raw_shape, geometry)
    return (int(height), int(width))


def _imported_geometry(geometry: GeometrySettings, target_raw: tuple[int, int], report: ImportReport) -> GeometrySettings:
    """The source's geometry, its crop kept inside this dataset's rotated canvas (a smaller image would otherwise crop past its edge)."""
    imported = replace(geometry, crop=replace(geometry.crop))
    crop = imported.crop
    if not (crop.enabled and crop.width > 0 and crop.height > 0):
        return imported
    canvas_h, canvas_w = spatial_output_shape(target_raw, replace(imported, crop=CropDefinition(), image_tools_enabled=True))
    x0, y0 = max(0, int(crop.x)), max(0, int(crop.y))
    x1, y1 = min(int(crop.x) + int(crop.width), int(canvas_w)), min(int(crop.y) + int(crop.height), int(canvas_h))
    if x1 <= x0 or y1 <= y0:
        report.notes.append("The source's crop lies outside this dataset's image: no crop.")
        return replace(imported, crop=CropDefinition())
    clipped = CropDefinition(x=x0, y=y0, width=x1 - x0, height=y1 - y0, enabled=True)
    if clipped != crop:
        report.notes.append(f"The crop was cut to this dataset's image: {clipped.width} x {clipped.height} px "
                            f"(was {crop.width} x {crop.height}).")
    return replace(imported, crop=clipped)


# -- ROIs -------------------------------------------------------------------------------------------------------------------


def _point_map(matrix: np.ndarray) -> Callable[[float, float], tuple[float, float]]:
    m = np.asarray(matrix, dtype=np.float64)

    def remap(x: float, y: float) -> tuple[float, float]:
        out = m @ np.array([float(x), float(y), 1.0])
        return float(out[0]), float(out[1])

    return remap


def _mapped_rois(
    rois: Iterable[AreaRoi], arrays: Iterable[RoiArrayGroup], matrix: np.ndarray
) -> tuple[tuple[AreaRoi, ...], tuple[RoiArrayGroup, ...], int]:
    """New ROI and array objects moved by ``matrix`` (2x3, processed -> processed), and how many mask shapes could not be moved."""
    remap_point = _point_map(matrix)
    lost = 0
    moved: list[AreaRoi] = []
    for roi in rois:
        geometry, roi_lost = remap_roi_geometry(roi, remap_point, lambda mask: remap_roi_mask_by(mask, matrix))
        lost += int(roi_lost)
        moved.append(replace(roi, center_x=geometry.center_x, center_y=geometry.center_y, per_wavelength=geometry.per_wavelength,
                             shape=geometry.shape, timeline=geometry.timeline))
    moved_arrays = []
    for array in arrays:
        x, y = remap_point(array.anchor_x_px, array.anchor_y_px)
        moved_arrays.append(replace(array, anchor_x_px=x, anchor_y_px=y, member_area_roi_ids=list(array.member_area_roi_ids),
                                    spec=dict(array.spec)))
    return tuple(moved), tuple(moved_arrays), lost


def _imported_rois(
    source: SessionState,
    parts: set[Part],
    matrix: np.ndarray,
    source_facts: DatasetFacts | None,
    target: DatasetFacts,
    report: ImportReport,
) -> tuple[tuple[AreaRoi, ...], tuple[AreaRoiGroup, ...], tuple[RoiArrayGroup, ...]]:
    """The source's ROIs, groups and arrays as new objects, with the nudges and per-cube moves the user chose, through ``matrix``."""
    first_cube = None if source_facts is None else source_facts.first_cube
    rois: list[AreaRoi] = []
    for roi in source.rois:
        roi = replace(roi, per_wavelength=None if roi.per_wavelength is None else dict(roi.per_wavelength))
        if roi.timeline and Part.ROI_TIMELINE not in parts:
            # Without its per-cube moves the ROI keeps the geometry it has on the source's first cube (a persistent move there holds from the start).
            start = None if first_cube is None else roi.timeline.geometry_at(first_cube)
            if start is not None:
                roi = replace(roi, center_x=start.center_x, center_y=start.center_y, shape=start.shape, border=start.border)
            roi = replace(roi, timeline=None)
        if roi.per_wavelength:
            if Part.ROI_NUDGES not in parts:
                roi = replace(roi, per_wavelength=None)
            elif target.wavelengths_by_cube:
                kept = {key: value for key, value in roi.per_wavelength.items() if target.has_frame(*key)}
                report.nudges_dropped += len(roi.per_wavelength) - len(kept)
                roi = replace(roi, per_wavelength=kept or None)
        rois.append(roi)
    arrays: tuple[RoiArrayGroup, ...] = tuple(source.arrays)
    if not is_identity(matrix):
        moved, arrays, lost = _mapped_rois(rois, arrays, matrix)
        rois = list(moved)
        report.mask_shapes_lost += lost
    else:
        arrays = tuple(replace(a, member_area_roi_ids=list(a.member_area_roi_ids), spec=dict(a.spec)) for a in arrays)
    if report.nudges_dropped:
        report.notes.append(f"{report.nudges_dropped} per-wavelength ROI nudges at images this dataset does not have were left out.")
    if report.mask_shapes_lost:
        report.notes.append(f"{report.mask_shapes_lost} pixel-map ROIs could not be moved and kept their old pixels: check them.")
    groups = tuple(replace(group, area_roi_ids=list(group.area_roi_ids)) for group in source.groups)
    report.rois_imported = len(rois)
    return tuple(rois), groups, arrays


def _inside(roi: AreaRoi, processed_shape: tuple[int, int]) -> bool:
    height, width = processed_shape
    return 0 <= roi.center_x < width and 0 <= roi.center_y < height


def _added_rois(
    existing: tuple[AreaRoi, ...],
    existing_groups: tuple[AreaRoiGroup, ...],
    existing_arrays: tuple[RoiArrayGroup, ...],
    rois: tuple[AreaRoi, ...],
    groups: tuple[AreaRoiGroup, ...],
    arrays: tuple[RoiArrayGroup, ...],
    report: ImportReport,
) -> tuple[tuple[AreaRoi, ...], tuple[AreaRoiGroup, ...], tuple[RoiArrayGroup, ...]]:
    """The imported ROIs added after the existing ones. An imported ROI whose centre lies on an existing ROI (within that ROI's reach)
    is skipped (Q3). The others get ids after the highest existing one, in their own order, so no existing ROI changes number; links,
    groups and arrays follow the new ids. A group whose name is taken is called "name (imported)"; group and array ids are made unique."""
    skipped = _on_existing(existing, rois)
    report.rois_skipped_on_existing = len(skipped)
    next_id = max((roi.area_roi_id for roi in existing), default=-1) + 1
    kept = [roi for roi in rois if roi.area_roi_id not in skipped]
    new_ids = {roi.area_roi_id: next_id + index for index, roi in enumerate(kept)}

    array_ids = {array.array_id for array in existing_arrays}
    new_array_ids: dict[str, str] = {}
    for array in arrays:
        new_id, n = array.array_id, 1
        while new_id in array_ids:
            new_id, n = f"{array.array_id}-imported{'' if n == 1 else n}", n + 1
        array_ids.add(new_id)
        new_array_ids[array.array_id] = new_id

    added: list[AreaRoi] = []
    for roi in kept:
        links = tuple(new_ids[i] for i in roi.reference_roi_ids if i in new_ids)
        report.links_dropped += len(roi.reference_roi_ids) - len(links)
        added.append(replace(roi, area_roi_id=new_ids[roi.area_roi_id], reference_roi_ids=tuple(sorted(links)),
                             array_id=None if roi.array_id is None else new_array_ids.get(roi.array_id, roi.array_id)))

    names = {group.name for group in existing_groups}
    highest = max((int(g.group_id.partition("group_")[2]) for g in existing_groups if g.group_id.partition("group_")[2].isdigit()), default=0)
    used_group_ids = {group.group_id for group in existing_groups}
    new_groups: list[AreaRoiGroup] = []
    for group in groups:
        members = [new_ids[i] for i in group.area_roi_ids if i in new_ids]
        if not members:
            continue
        name = group.name if group.name not in names else f"{group.name} (imported)"
        names.add(name)
        group_id = group.group_id
        if group_id in used_group_ids:
            highest += 1
            group_id = f"group_{highest}"
        used_group_ids.add(group_id)
        new_groups.append(replace(group, group_id=group_id, name=name, area_roi_ids=members))
    new_arrays = []
    for array in arrays:
        members = [new_ids[i] for i in array.member_area_roi_ids if i in new_ids]
        if members:
            new_arrays.append(replace(array, array_id=new_array_ids[array.array_id], member_area_roi_ids=members))

    if skipped:
        report.notes.append(f"{len(skipped)} imported ROIs lie on an existing ROI and were not added.")
    if report.links_dropped:
        report.notes.append(f"{report.links_dropped} links to reference ROIs that were not added were removed "
                            f"(those samples use their rim again, if they have one).")
    report.rois_imported = len(added)
    return tuple(existing) + tuple(added), tuple(existing_groups) + tuple(new_groups), tuple(existing_arrays) + tuple(new_arrays)


def _on_existing(existing: tuple[AreaRoi, ...], rois: tuple[AreaRoi, ...]) -> set[int]:
    """Ids of the imported ROIs whose centre lies within an existing ROI's reach (`roi_shapes.reach_radius`)."""
    if not existing or not rois:
        return set()
    centres = np.array([(roi.center_x, roi.center_y) for roi in existing], dtype=np.float64)
    reach = np.array([reach_radius(roi.shape, roi.center_x, roi.center_y) for roi in existing], dtype=np.float64)
    skipped: set[int] = set()
    for roi in rois:
        distance = np.hypot(centres[:, 0] - roi.center_x, centres[:, 1] - roi.center_y)
        if bool(np.any(distance <= reach)):
            skipped.add(roi.area_roi_id)
    return skipped


# -- chromatic correction and position correction ---------------------------------------------------------------------------


def _imported_chromatic(
    state: SessionState,
    source: SessionState,
    pixels: np.ndarray,
    processed_shape: tuple[int, int],
    same_dataset: bool,
    target: DatasetFacts,
    report: ImportReport,
) -> SessionState:
    g = as_3x3(pixels)
    g_inverse = np.linalg.inv(g)
    moving = not is_identity(pixels)
    settings = replace(source.chromatic_settings,
                       chromatic_grid_bounds=grid_following(source.chromatic_settings.chromatic_grid_bounds, g, processed_shape))

    def conjugated(model: ChromaticTransformModel) -> ChromaticTransformModel:
        return conjugated_model(model, g, g_inverse) if moving else model

    if same_dataset:
        models = source.chromatic_models.mapped(conjugated) if moving else source.chromatic_models
        landmarks = tuple(moved_landmark(mark, g) for mark in source.chromatic_landmarks) if moving else tuple(source.chromatic_landmarks)
        report.chromatic_wavelengths = len({run.wavelength_nm for run in models.runs})
        return replace(state, chromatic_settings=settings, chromatic_models=models, chromatic_landmarks=landmarks)

    # Another dataset: the fit of each wavelength (the same for every cube, `ChromaticModule.refit`) is spread over this dataset's cubes.
    fits: dict[float, ChromaticTransformModel] = {}
    differing: set[float] = set()
    for run in source.chromatic_models.runs:
        wavelength = float(run.wavelength_nm)
        if wavelength in fits:
            if run.model.affine_matrix != fits[wavelength].affine_matrix:
                differing.add(wavelength)
            continue
        fits[wavelength] = run.model
    cubes_by_wavelength: dict[float, list[int]] = {}
    for cube, wavelengths in target.wavelengths_by_cube.items():
        for wavelength in wavelengths:
            if float(wavelength) in fits:
                cubes_by_wavelength.setdefault(float(wavelength), []).append(int(cube))
    models = ModelTable.from_fit(
        cubes_by_wavelength, lambda wavelength, cube: replace(conjugated(fits[wavelength]), spectral_cube_index=int(cube))
    )
    report.chromatic_wavelengths = len(cubes_by_wavelength)
    missing = sorted(_all_wavelengths(target) - set(fits))
    if missing:
        report.notes.append(f"No chromatic fit for {len(missing)} wavelengths of this dataset ({_wavelength_list(missing)}): "
                            f"they stay uncorrected until a new fit.")
    if differing:
        report.notes.append(f"The source's fits differed between cubes at {len(differing)} wavelengths; its first cube's fit was used.")
    if source.chromatic_landmarks:
        report.notes.append("The chromatic landmarks belong to the source's images and were not imported (the fits were).")
    if target.cubes and int(settings.reference_spectral_cube_index) not in target.wavelengths_by_cube:
        settings = replace(settings, reference_spectral_cube_index=int(target.cubes[0]))
    if settings.reference_wavelength_nm is not None and float(settings.reference_wavelength_nm) not in _all_wavelengths(target):
        report.notes.append(f"The chromatic reference wavelength {settings.reference_wavelength_nm:g} nm is not in this dataset.")
    report.notes.append("The chromatic correction was fitted on another dataset.")
    return replace(state, chromatic_settings=settings, chromatic_models=models, chromatic_landmarks=())


def _followed_chromatic(state: SessionState, current: SessionState, follow: np.ndarray, processed_shape: tuple[int, int]) -> SessionState:
    """This session's chromatic correction after the new geometry (`ChromaticModule.follow_geometry`'s algebra)."""
    g = as_3x3(follow)
    g_inverse = np.linalg.inv(g)
    settings = replace(current.chromatic_settings,
                       chromatic_grid_bounds=grid_following(current.chromatic_settings.chromatic_grid_bounds, g, processed_shape))
    models = current.chromatic_models.mapped(lambda model: conjugated_model(model, g, g_inverse)) if current.chromatic_models else current.chromatic_models
    landmarks = tuple(moved_landmark(mark, g) for mark in current.chromatic_landmarks)
    return replace(state, chromatic_settings=settings, chromatic_models=models, chromatic_landmarks=landmarks)


def _moved_position_block(block: dict | None, matrix: np.ndarray, processed_shape: tuple[int, int], report: ImportReport) -> dict | None:
    """A position-correction block (`CorrectionsModule.state`) through ``matrix``. A table that cannot be read is kept unchanged, as the
    session carry does (the loader refuses it the same way it would have in the source)."""
    if not block:
        return None if block is None else dict(block)
    moved = dict(block)
    if moved.get("table") is None or is_identity(matrix):
        return moved
    try:
        table = PositionTable.from_json(moved["table"])
    except (KeyError, TypeError, ValueError):
        logger.warning("A position correction could not be read; it is kept unchanged", exc_info=True)
        report.notes.append("A position correction table could not be read and was kept unchanged.")
        return moved
    moved["table"] = table.following_geometry(np.asarray(matrix, dtype=np.float64), processed_shape).to_json()
    return moved


# -- masks ------------------------------------------------------------------------------------------------------------------


def mask_source_cube(source: SessionState) -> int | None:
    """The source cube whose masks are imported: the first cube with a mask (D4)."""
    return min((change.frame[0] for change in source.mask_changes), default=None)


def one_mask_candidates(source: SessionState) -> list[tuple[tuple[int, float | None], str]]:
    """The persistent masks of the source's first masked cube, for the "one mask" choice: ``(key, label)``, key as
    `ImportChoices.one_mask_key`. A persistent change holds the whole mask, so any of them is a complete mask on its own."""
    cube = mask_source_cube(source)
    found = []
    for change in source.mask_changes:
        if change.scope != "persistent" or change.frame[0] != cube:
            continue
        key = (cube, None) if change.whole_cube else (cube, float(change.frame[1]))
        label = f"cube {cube}, from the start (drawn at {change.frame[1]:g} nm)" if change.whole_cube else f"cube {cube}, from {change.frame[1]:g} nm"
        found.append((key, label))
    found.sort(key=lambda item: (-1.0 if item[0][1] is None else item[0][1]))
    return found


def _fitted(plane: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    """A raw mask on a raw image of ``shape``: cut or padded at the bottom / right (the images share their top-left pixel)."""
    if tuple(plane.shape) == tuple(shape):
        return plane
    out = np.zeros(shape, dtype=bool)
    height, width = min(plane.shape[0], shape[0]), min(plane.shape[1], shape[1])
    out[:height, :width] = plane[:height, :width]
    return out


def _nearest(wavelengths: Iterable[float], wanted: float) -> float | None:
    options = sorted(float(w) for w in wavelengths)
    return min(options, key=lambda w: (abs(w - wanted), w)) if options else None


def _imported_masks(
    state: SessionState, source: SessionState, choices: ImportChoices, target: DatasetFacts, report: ImportReport
) -> tuple[SessionState, MaskAddPlan | None]:
    """The source's first masked cube into the target's first cube, in the chosen mode. Replace: the target's own changes of that cube
    go. Add (one mask only): nothing changes here; `MaskAddPlan` says what the wiring ORs in."""
    raw_shape = tuple(target.raw_shape)
    source_cube = mask_source_cube(source)
    target_cube = target.first_cube if target.first_cube is not None else source_cube
    target_wavelengths = target.wavelengths_by_cube.get(int(target_cube), ())
    resized = False
    imported: list[MaskChange] = []
    left_out: list[str] = []

    def place(change: MaskChange, wavelength: float, *, whole_cube: bool, scope: str) -> MaskChange:
        nonlocal resized
        plane = change.plane_uncached()
        resized = resized or tuple(plane.shape) != raw_shape
        return MaskChange((int(target_cube), float(wavelength)), scope, _fitted(plane, raw_shape), whole_cube=whole_cube)

    if choices.mask_source == MASK_ONE:
        chosen = next((c for c in source.mask_changes if c.scope == "persistent" and c.frame[0] == source_cube
                       and ((c.frame[0], None) if c.whole_cube else (c.frame[0], float(c.frame[1]))) == choices.one_mask_key), None)
        if chosen is None:
            candidates = one_mask_candidates(source)
            chosen_key = candidates[-1][0] if candidates else None
            chosen = next((c for c in source.mask_changes if c.scope == "persistent" and c.frame[0] == source_cube
                           and ((c.frame[0], None) if c.whole_cube else (c.frame[0], float(c.frame[1]))) == chosen_key), None)
        if chosen is None:
            report.notes.append("The source's first masked cube has no persistent mask: no mask was imported.")
            return state, None
        wavelength = float(chosen.frame[1])
        if target_wavelengths and wavelength not in target_wavelengths:
            nearest = _nearest(target_wavelengths, wavelength)
            report.notes.append(f"The mask was drawn at {wavelength:g} nm, which this dataset does not have; it is placed at {nearest:g} nm.")
            wavelength = nearest
        one = place(chosen, wavelength, whole_cube=True, scope="persistent")
        report.masks_imported = 1
        if resized:
            report.notes.append("The mask was cut / padded to this dataset's image size.")
        if choices.mask_mode == ADD:
            return state, MaskAddPlan(one)
        imported.append(one)
    else:
        for change in source.mask_changes:
            if change.frame[0] != source_cube or (change.scope == "individual" and not choices.include_individual_masks):
                continue
            wavelength = float(change.frame[1])
            if target_wavelengths and wavelength not in target_wavelengths:
                left_out.append(f"{wavelength:g} nm")
                continue
            imported.append(place(change, wavelength, whole_cube=change.whole_cube, scope=change.scope))
        report.masks_imported = len(imported)
        report.masks_left_out = len(left_out)
        if left_out:
            report.notes.append(f"{len(left_out)} masks at wavelengths this dataset's first cube does not have were left out: {', '.join(left_out)}.")
        if resized:
            report.notes.append("The masks were cut / padded to this dataset's image size.")

    kept = tuple(change for change in state.mask_changes if change.frame[0] != target_cube)
    removed = len(state.mask_changes) - len(kept)
    if removed:
        report.notes.append(f"{removed} masks of this session's cube {target_cube} were replaced.")
    return replace(state, mask_changes=kept + tuple(imported)), None


def add_mask(
    changes: tuple[MaskChange, ...],
    plan: MaskAddPlan,
    from_cube: int,
    warp: Callable[[np.ndarray, tuple[int, float], tuple[int, float]], np.ndarray],
) -> tuple[MaskChange, ...]:
    """The mask changes with ``plan.mask`` ORed in from ``from_cube`` on: every change at that cube or later (both scopes) gets the
    imported pixels warped into its own frame (``warp(mask, from_frame, to_frame)``: the chromatic and position correction between two
    frames, `CorrectionsModule.warp_mask_between`), so at every frame the mask is "what it was, or the imported mask". When no change
    holds from the start of ``from_cube``, the imported mask is added there as one. Runs on a worker thread (a warp is a few ms)."""
    imported = plan.mask
    plane = imported.plane_uncached()
    out: list[MaskChange] = []
    has_start = False
    for change in changes:
        if change.frame[0] < from_cube:
            out.append(change)
            continue
        has_start = has_start or (change.scope == "persistent" and change.whole_cube and change.frame[0] == from_cube)
        merged = change.plane_uncached() | warp(plane, imported.frame, change.frame)
        out.append(MaskChange(change.frame, change.scope, merged, whole_cube=change.whole_cube))
    if not has_start:
        out.append(imported)
    return tuple(out)


def _wavelength_list(wavelengths: list[float], most: int = 6) -> str:
    text = ", ".join(f"{w:g}" for w in wavelengths[:most])
    return text + (" nm" if len(wavelengths) <= most else " ... nm")
