"""``RoiGeometrySync`` - keeps ROI positions aligned with rotation/flip/crop.

Closes `docs/image_tools_coordinate_spaces.md`'s "known gap": changing
rotation/flip/crop used to leave every ROI's stored `center_x`/`center_y`
(and a freeform ROI's raster) pointing at the *old* processed-space pixels,
silently. This is the coordinator the maintainer asked for (2026-09-28
design discussion) - it listens to `GeometryModule` and calls
`RoiToolbox.remap_all`, so a rotation/flip/crop edit moves existing ROIs
with it instead of leaving them behind.

**Deliberately its own top-level module, not inside `image_tools/` or
`roi/`.** `roi/rasterize.py` already imports from `image_tools.*` (a real,
one-directional dependency: ROI rasterization needs Chromatic's/Geometry's
affine math). Putting this coordinator inside either package and having it
import the other would add the reverse edge, turning that one-directional
relationship into a two-way one between the packages. Living here instead,
it imports both `roi` and `image_tools`/`dataset` freely, and neither of
them imports it back - the same reasoning that keeps `GeometryModule`
itself with zero knowledge that `RoiToolbox` exists (CLAUDE.md's module-
boundary rule; see `RoiToolbox.remap_all`'s own docstring for the matching
half of this).

**Transient wiring, not domain state** - much like `ActiveToolModule`, this
holds no state anything else needs to read (its private "last known
settings"/raw-shape cache exists purely so it can compute a delta on the
*next* geometry change, nothing more), and it is rebuilt fresh, not
persisted, on every app start.
"""

from __future__ import annotations

import logging

from PyQt6.QtCore import QObject, pyqtSignal

from .dataset import DatasetModule
from .image_tools import GeometryModule
from .image_tools.geometry.model import GeometryComputationalChange, GeometrySettings
from .image_tools.chromatic.module import ChromaticModule
from .image_tools.corrections.module import CorrectionsModule
from .image_tools.geometry.transform import combined_geometry_affine_xy, geometry_change_remapper, spatial_output_shape
from .domain.roi_model import RoiMask
from .roi.rasterize import remap_roi_mask
from .roi.toolbox import RoiRemapReport, RoiToolbox
from .undo import undo_manager

logger = logging.getLogger(__name__)

# The only `GeometryComputationalChange.reason` values that actually move a
# pixel's meaning (see that dataclass's own docstring for the full list).
# "image_tools_enabled" toggles whether geometry is applied at all, without
# changing any of rotation_angle_deg/flip_*/crop, so it moves no existing
# ROI. "session_restored" is excluded separately (see
# `_on_geometry_changed`) - it is not one of the reasons a live edit uses,
# but `GeometryModule.restore_settings` does emit it.
_REMAPPED_REASONS = frozenset({"rotation", "flip", "crop"})


class RoiGeometrySync(QObject):
    """Wired once in `app_rewrite.build_main_window`, alongside
    `ActiveToolModule`. See module docstring."""

    # A human-readable summary of what the last remap did (or didn't do) -
    # for a status bar/log line. Empty string means nothing happened.
    status_changed = pyqtSignal(str)

    def __init__(
        self,
        geometry: GeometryModule,
        roi_toolbox: RoiToolbox,
        dataset: DatasetModule,
        parent: QObject | None = None,
        *,
        chromatic: ChromaticModule | None = None,
        corrections: CorrectionsModule | None = None,
    ) -> None:
        """``chromatic`` / ``corrections`` (2026-12-16): the chromatic fits, landmarks and search area, and the position correction's table,
        follow each rotation / flip / crop too (`ChromaticModule.follow_geometry`, `CorrectionsModule.follow_geometry`), in the same undo
        step as the ROIs. None (tests of the ROIs alone): that part does not move."""
        super().__init__(parent)
        self._geometry = geometry
        self._roi_toolbox = roi_toolbox
        self._dataset = dataset
        self._chromatic = chromatic
        self._corrections = corrections
        # The baseline every future delta is computed against - must be
        # updated on *every* geometry_changed (not just the ones that get
        # remapped), or a later remapped edit would compute its delta
        # against a stale, multiple-edits-ago baseline instead of the one
        # right before it.
        self._last_settings: GeometrySettings = geometry.settings()
        self._raw_shape: tuple[int, int] | None = dataset.raw_plane_shape()

        dataset.dataset_loaded.connect(self._on_dataset_loaded)
        dataset.dataset_cleared.connect(self._on_dataset_cleared)
        geometry.geometry_changed.connect(self._on_geometry_changed)

    def _on_dataset_loaded(self, _dataset: object) -> None:
        self._raw_shape = self._dataset.raw_plane_shape()
        # A dataset that did not exist a moment ago has nothing to remap
        # against; re-baseline rather than let the next edit diff against
        # whatever the *previous* dataset's geometry happened to be.
        self._last_settings = self._geometry.settings()

    def _on_dataset_cleared(self) -> None:
        self._raw_shape = None
        self._last_settings = self._geometry.settings()

    def _on_geometry_changed(self, change: GeometryComputationalChange) -> None:
        old_settings = self._last_settings
        new_settings = self._geometry.settings()
        self._last_settings = new_settings

        if undo_manager.replaying:
            # An undo / redo of a rotation, flip or crop: the step being replayed already holds the ROI move this edit caused (one batch),
            # and replays it itself. Remapping here as well moved the ROIs twice and pushed a stray step (2026-12-16,
            # `docs/image_tools_tab_audit_2026-12-16.md` B1). The baseline above is updated all the same.
            return
        if change.reason not in _REMAPPED_REASONS:
            # Includes "session_restored": a loaded session's ROIs were
            # saved alongside that same geometry and are already consistent
            # with it - remapping them again would corrupt them, the same
            # reasoning `GeometryModule.restore_settings` itself documents
            # for why a restore isn't undo-tracked either.
            return
        if self._raw_shape is None:
            logger.warning("Geometry changed (%s) with no dataset loaded - nothing to remap.", change.reason)
            return
        raw_shape = self._raw_shape

        # The matrix once for all ROIs, not once per point (~210 ms per rotation step for 1000 ROIs before 2026-12-16; same numbers).
        remap_point = geometry_change_remapper(raw_shape, old_settings, new_settings)

        def remap_mask(roi_mask: RoiMask) -> RoiMask | None:
            return remap_roi_mask(roi_mask, raw_shape, old_settings, new_settings)

        report = self._roi_toolbox.remap_all(remap_point, remap_mask)
        # The chromatic fits and the position table live in the same processed pixel space as the ROIs: without this a chromatic fit
        # kept after a flip put the ROIs up to 1.9 px off at 470 nm (LbL session; `docs/image_tools_tab_audit_2026-12-16.md`).
        moved_too: list[str] = []
        if self._chromatic is not None or self._corrections is not None:
            change_xy = combined_geometry_affine_xy(raw_shape, old_settings, new_settings)
            new_shape = spatial_output_shape(raw_shape, new_settings)
            if self._chromatic is not None and self._chromatic.follow_geometry(change_xy, new_shape):
                moved_too.append("the chromatic correction")
            if self._corrections is not None and self._corrections.follow_geometry(change_xy, new_shape):
                moved_too.append("the position correction")
        if report.remapped_roi_ids or moved_too:
            self.status_changed.emit(_status_text(change.reason, report, moved_too))


def _status_text(reason: str, report: RoiRemapReport, moved_too: list[str] | tuple[str, ...] = ()) -> str:
    count = len(report.remapped_roi_ids)
    moved = ([f"{count} ROI{'s' if count != 1 else ''}"] if count else []) + list(moved_too)
    named = moved[0] if len(moved) == 1 else ", ".join(moved[:-1]) + " and " + moved[-1]
    text = f"{named} repositioned for the new {reason}."
    text = text[0].upper() + text[1:]
    if report.mask_shapes_lost:
        text += f" {len(report.mask_shapes_lost)} mask-shaped ROI region(s) could not be repositioned - check them."
    if report.unsupported_shapes_skipped:
        text += f" {len(report.unsupported_shapes_skipped)} ROI(s) have a shape this app can't yet reposition automatically."
    return text
