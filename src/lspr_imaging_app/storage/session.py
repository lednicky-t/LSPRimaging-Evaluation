"""Session persistence - one JSON file plus versioned mask PNGs.

Sketch §10 says "ports `storage/workspace.py` mostly as-is". Scope-checking
the real file (per this branch's working method) showed that
only half of it can:

- **The ROI half ports directly.** `_encode_area_roi` and the
  `RoiMask`/`per_wavelength` encoders below are that code, carried over
  including its documented performance reason for enumerating fields by
  hand instead of using `asdict()`.
- **The settings half cannot.** The old `processing_profile.json` has one
  flat `"preprocessing"` block mirroring `PreprocessingSettings`'s 40
  fields, and that dataclass no longer exists - the 2026-09-20 decomposition
  split it into `GeometrySettings`/`BackgroundSettings`/`MaskSettings`/
  `ChromaticSettings`, each owned by its own module. Keeping the old shape
  would mean a translation layer permanently tracking two different
  decompositions, re-coupling the new modules to exactly the grab-bag
  boundary that split removed.
- **The mask half has no old format to port at all.** The old app stored
  one `session_mask` (a single boolean array, inline in the JSON) plus
  per-frame pixel diffs. `MaskModule` instead holds a *timeline* of
  `MaskChange` records, each a full-frame mask keyed by frame and scope.

**Maintainer's decisions**, both presented with the trade-offs
before anything was written:

1. **A new per-module format, with no importer for old
   `processing_profile.json` files.** Each top-level block is one module's
   own state, so a module's encode/decode stays next to what it owns and no
   translation layer exists to drift.
2. **Mask pixel data goes to versioned PNGs**, through the exact
   `persist_mask_snapshot` mechanism `analysis/provenance.py` already uses.
   The JSON stays small and readable, and the app has one on-disk mask
   format rather than two.

   Note what that dedup does and does not do: it is **per (frame, scope)
   group**, because the filename encodes the frame. Re-saving an unchanged
   session rewrites no mask file at all, which is what matters for an
   autosave. Two *different* frames holding identical pixels still get one
   file each - content-addressing across frames would mean hash-named
   files, which the provenance design doc deliberately rejected in favour
   of names you can read.

**Layout** (under a dataset's own folder, beside `analysis/`)::

    <root>/session/session.json
    <root>/session/masks/mask_cube0_wl500_persi_v1.png

Session masks live in their own folder rather than sharing
`analysis/masks/`: those two hold the same *kind* of thing but answer
different questions - "what is the mask now" versus "what mask produced
this stored cell". Sharing a folder would make deleting a stale analysis
quietly destroy current session state.

**No Qt in this file.** It takes and returns plain dataclasses; whoever owns
the modules is responsible for reading state out of them and applying it
back (`app_wiring/session.capture_session`/`apply_session`).

**Saving is two steps so that it can run off the GUI thread**
(`docs/session_autosave_blocking_analysis_2026-10-17.md`):

1. `prepare_session(state, naming)` turns the captured state into a plain JSON-ready dict. Cheap, pure CPU, and it **copies**:
   several module queries (`rois()`, `groups()`, `models()`, ...) hand out the live mutable objects, so the autosave runs
   this on the GUI thread, and afterwards nothing the writer reads can be changed by an edit.
2. `SessionWriter.write(root, prepared)` does all the file work (mask PNGs, the JSON) and may run on any one thread. A
   writer remembers which masks it has already put on disk, so saving an unchanged session no longer decodes, scans and
   re-reads every mask PNG (5 ms per mask: 3.7 s for 405 masks, which froze the window on every cube scroll).

`save_session` is the two steps in a row with a fresh writer, for callers (and tests) that want one plain call.

**Not persisted, because nothing in the rewrite owns them yet**: the old
profile's `statistics_settings` (no counterpart exists at all) and
`image_exclusions` (`ImageExclusionRule` is referenced only inside
`dataset/io.py`, owned by no module). Flagged rather than invented - both
want a real owner first, and a session format is the wrong place to decide
that.
"""

from __future__ import annotations

import base64
import copy
import json
import logging
import os
import re
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from lspr_core.perf import get_runtime

from ..analysis.provenance import (
    MaskSnapshotRef,
    mask_scope_tag,
    persist_mask_snapshot_with_status,
)
from ..analysis.settings import LEGACY_METRIC_DEFAULTS, MetricSettings, StatisticsSettings
from ..applog.events import timed  # the events module, not the package: `applog.setup` imports Qt (pure-science contract, .importlinter)
from ..atomic_files import write_bytes_atomic, write_json_atomic
from ..frame_naming import FrameNamingScheme
from ..pixel_grid import PixelGrid
from ..version import APP_NAME, APP_VERSION
from . import session_index
from ..image_tools.background.model import BackgroundSettings
from ..image_tools.chromatic.model import (
    ChromaticLandmarkObservation,
    ChromaticSettings,
    ChromaticTransformModel,
    GridBoundsDefinition,
)
from ..image_tools.chromatic.model_table import ModelTable
from ..image_tools.geometry.model import CropDefinition, GeometrySettings
from ..image_tools.mask.model import MaskChange, MaskSettings
from ..image_tools.mask.mask_pointers_state import MaskPointersState
from ..image_tools.mask.mask_pointers_state import from_payload as mask_pointers_from_payload
from ..image_tools.mask.mask_pointers_state import to_payload as mask_pointers_to_payload
from ..progress import Cancelled, ProgressCallback
from ..plan.refractive_index import RiTable
from ..plan.state import PlanEditsState
from ..frame_roles_state import FrameRolesState
from ..domain.roi_model import (
    AreaRoi,
    AreaRoiDetectionSettings,
    AreaRoiGroup,
    RoiArrayGroup,
    RoiGeometry,
    RoiGeometryChange,
    RoiMask,
    RoiTimeline,
)
from ..domain.roi_shapes import NO_BORDER, Border, Circle, MaskShape, Rectangle, Shape
from ..roi.view_filter import clean_types

logger = logging.getLogger(__name__)

SESSION_SCHEMA_NAME = "lspri_rewrite_session"
SESSION_SCHEMA_VERSION = "1.27"
# 1.27 (2026-12-25): optional top-level "lbl_fit": {"options": {"start_cycle", "end_rule", "falls_in_row", "last_cycle", "weighting", "tau_min", "tau_max", "a_min",
# "a_max", "min_points", "levelled_factor", "poor_fit_factor"}} - the options of the LbL fit behind the ROI table's S0 column (selection/lbl_fit_module.py,
# analysis/lbl_fit.py; None for last_cycle = no cap, for a_max = no upper limit). Written only when the options differ from the defaults, so a session that never
# changed them is written exactly as before; a 1.26 file opens with the defaults. A field that cannot be read keeps its default (logged).
# 1.26 (2026-12-25): top-level "pixel_grid": {"x", "y", "width", "height"} - the window of the dataset's stored planes the session's positions
# are counted in (`pixel_grid.py`; an OME-Zarr export padded to align its chunks with the ROIs is read without its padding). A file without it
# (before 1.26) was made in the whole stored plane; a session made in another window than the dataset's is moved once when opened
# (`storage/session_grid.py`, `docs/measured_area_reader_crop_2026-12-25.md`).
# 1.25 (2026-12-19): the "selection" block may hold "hidden_types": [...] - the ROI types switched off in the ROI table's Show filter (`roi/view_filter.py`: "sample",
# "reference", "circle", "rectangle", "map", "rim", "no_rim", "ignored"); written only when something is switched off, so a file without it opens with every ROI shown. A
# type this build does not know is left out on load. The version is raised so that an older build refuses the file instead of dropping the filter.
# 1.24 (2026-12-19): a ROI entry may hold "ignored": true (a sample the user left out of every calculation and display of numbers, `docs/roi_ignore_design_2026-12-19.md`;
# absent = not ignored, so every older file loads unchanged). The version is raised so that an older build refuses the file instead of dropping the flags (its sessions
# would count those ROIs again).
# 1.23 (2026-12-17): which build wrote the file, and when (`docs/session_save_load_audit_2026-12-17.md` S3, maintainer D4; the Suite rule asks every file
# for them): top-level "app_name", "app_version" (`version.py`), "created_at_utc" (when the session file was first written; kept on every later save,
# read from the head of the file on disk) and "saved_at_utc" (this save), all right after "schema_version". A 1.22 (or older) file gets
# "created_at_utc" from its session's record in sessions/index.json when that exists, else null (unknown); nothing else changes. Migration: none
# needed, the keys are additive. An older build ignores them and refuses to save over the file (`refuse_to_overwrite_newer_session`).
# 1.22 (2026-12-06): optional top-level "position_correction" block - the applied position correction (image_tools/corrections/): {"enabled": bool, "table": {"cubes",
# "shift_x_px", "shift_y_px", "angle_rad" (one per cube, snapped), "shape", "reference_cube", "base_cube", "q_px", "engine_version", "measured_at_utc"} | null}
# (`PositionTable.to_json`). Kept in the session because analysis/position.h5 is replaced by the next check while scan results depend on what was applied.
# Written only when a table exists or the switch is on. Migration: none needed; an older file has no block = position correction off (as before). An older
# build ignores the block (its scan then has no position correction) and refuses to save over the file (`refuse_to_overwrite_newer_session`).
# 1.21 (2026-12-04): a persistent mask change applies from its frame on, in recording order (image_tools/mask/frame_order.py), and a cube may hold several; it is marked
# "from_frame": true in "mask" -> "changes". An entry without the mark (every persistent change of a 1.20 or older file, and one carried over from it) applies from the
# start of its cube as before, "wavelength_nm" being the frame it was drawn at: an older session resolves to the same mask on every frame, and saving it writes those
# entries unchanged. Migration: none needed. An older build ignores the mark (it applies such a mask from the start of its cube and keeps one per cube) and refuses to save
# over the file (`refuse_to_overwrite_newer_session`).
# 1.20 (2026-12-03): the "plot_axes" and "plot_line_order" blocks may hold a fourth plot, "columns" (the ROI / Groups table's column plot, panels/roi_table/column_plot_window.py).
# Written only when something is set there; a 1.19 file loads unchanged. An older build leaves the entry out. No migration.
# 1.19 (2026-12-03): an added step of the "plan" block made on a dataset without image timestamps holds "start_cube" / "end_cube" (cube numbers, end excluded) instead of
# "start_unix_ms" / "end_unix_ms" (plan/clock.py). Steps with times are written as before. Migration: none needed. An older build skips such a step with a warning and
# refuses to save over the file (`refuse_to_overwrite_newer_session`).
# 1.18 (2026-12-01): the "chromatic" block holds "model_runs" instead of "models". "models" was one record per (cube, wavelength) - 69,030 of them (27.5 MB) in a 2,655-cube x 26-wavelength session that
# really held 26 different fits, because a fit is made once per wavelength and applied to every cube (`ChromaticModule.refit`). A run is one wavelength and the cubes `first_cube` .. `last_cube`
# (both included) that all have exactly these numbers: {"wavelength_nm", "model_kind", "affine_matrix", "global_shift_x_px", "global_shift_y_px", "rmse_px", "mean_score", "min_score", "tile_count",
# "inlier_count", "first_cube", "last_cube"} (image_tools/chromatic/model_table.py). Nothing is approximated: neighbouring cubes are one run only when every number is identical to the last bit, and a cube in
# no run has no model, as before. Migration: a 1.17 (or older) file's "models" list is read and turned into runs, and the next save writes "model_runs" (the file shrinks from 47 MB to a few hundred kB);
# nothing else changes. An older build reads a 1.18 file without chromatic models (no correction shown) and refuses to save over it (`refuse_to_overwrite_newer_session`).
# 1.17 (2026-11-27): optional top-level "plot_axes" block - the axis options of the Sensorgram, LbL and S_bulk plots: {plot: {"grid_alpha": a, "axes": [{"side": "x" | "y", "label": the quantity the axis
# shows, "major", "minor", "low", "high": numbers, "grid": false}, ...]}} (selection/plot_axes_module.py, domain/plot_axes.py). Only what differs from automatic is written, and only when some plot has
# something, so a session that never used it is written exactly as before; a 1.16 file has none and loads with every plot automatic (migration: none needed, the block is additive). An older build
# ignores the block. Display only: no number depends on it.
# 1.16 (2026-11-22): optional top-level "plot_line_order" block - the stacking order the user set by hand in the Sensorgram, LbL and S_bulk plots: {"sensorgram": [names], "lbl": [names],
# "bulk": [names]}, first = in front (selection/plot_line_order_module.py). Written only when some plot has a list, so a session that never used it is written exactly as before; a 1.15
# file has none and loads with every plot at its own order (migration: none needed, the block is additive). An older build ignores the block. Display only: no number depends on it.
# 1.15 (2026-11-22): the "plan" block may also hold "lbl" - the layer-by-layer series: {"start": a step reference, "period": steps per cycle} (plan/state.py ``LblSeries``).
# Written only when a series is set; a 1.14 file has none and loads with no series, an older build ignores the key.
# 1.14 (2026-11-20): the "spectral_correction" block may also hold "camera_response" - the camera's relative spectral sensitivity ({"source_name", "sha256", "imported_at",
# "wavelength_nm": [...], "response": [...]}, analysis/spectral_passband.py ``CameraResponse``) - and may then have no table ("file"). A 1.13 block has neither and loads with a flat camera.
# 1.13 (2026-11-20): optional "spectral_correction" block - the spectral correction of the LCTF passbands (selection/spectral_correction_module.py,
# analysis/spectral_passband.py): {"mode": "none" | "centroid" | "profile", "file": the table's HDF5 file inside the session folder, "sha256" of the imported sweep,
# "source_name", "illumination" (free text), "imported_at"}. The rows themselves are in spectral_correction/spectral_correction.h5 (schema lspri_spectral_correction 1.0),
# not in this file. Written only when a table was imported; a 1.12 file has none and loads with no correction, an older build ignores the block.
# 1.12 (2026-11-18): a ROI no longer has loose "sample_diameter_px" / "sample_geometry_type" / "sample_mask" / "reference_*" fields. It has "shape" ({"kind": "circle",
# "diameter_px"} | {"kind": "rectangle", "width_px", "height_px", "angle_deg"} | {"kind": "mask", "mask": ...}) and, only when it has one of its own, "border" ({"gap_px",
# "thickness_px", "enabled"}: the built-in reference region, measured from the shape's edge; absent = follow the shared default), domain/roi_shapes.py. The timeline's entries
# carry the same two keys. The detection settings hold "border_gap_px" / "border_thickness_px" instead of the two reference diameters. A 1.11 (or older) ROI is read as a
# circle with its ring converted to a border (`_legacy_shape_and_border`); a free-form reference region (never created by the UI) is dropped with a warning.
# 1.11 (2026-11-18): a ROI entry may also hold "role" ("reference"; absent = "sample") and "reference_roi_ids" (the reference ROIs a sample is linked to;
# absent = none, the built-in ring is its reference), domain/roi_links.py. Written only when not the default, so a session without references is written exactly
# as before; a 1.10 (or older) file loads as all samples with their built-in rings. An older build ignores both keys (it would analyse a reference ROI as a sample).
# 1.10 (2026-11-16): the "selection" block may also hold "locked": true - the ROI selection lock (selection/module.py). Written only when the selection is locked, so a
# session without a lock is written exactly as before; a 1.9 (or older) file has none and loads unlocked. (`load_session` checks the major number only; `is_newer_than_this_build` compares numbers, so "1.10" > "1.9".)
# 1.9 (2026-11-13): the "refractive_index" block may also hold "rows" - the user's working table (edited, added, removed rows, rows assigned to steps by hand), plan/refractive_index.py;
# "solutions" stays the imported copy and is never changed. Optional: a 1.8 file has none (the working table is then the imported one) and a table nobody edited is written exactly as before.
# 1.8 (2026-11-12): the "plan" block may also hold "bulk" (the steps of the S_bulk set: the bulk sensitivity's steps), plan/state.py. Optional: a 1.7 file has none, and
# a session without the set is written exactly as before.
# 1.7 (2026-11-12): optional "refractive_index" block - the imported RI table of the experiment's solutions (every row of RIs.txt, its SHA-256, import
# time and the refractometer wavelength), plan/refractive_index.py. Written only when a table was imported; a 1.6 file has none.
# 1.6 (2026-10-29): the "plan" block may also hold "removed" (measured steps taken away), "added" (steps the user made), "next_uid" and "pairs" (which step is the baseline and which the
# signal of evaluation pair 1, 2, ...), plan/state.py. All optional: a 1.5 file has none of them, and a session without such changes is written exactly as before.
# 1.5 (2026-10-26): optional "plan" block - the user's edits to the experiment steps (boundaries, notes, colours), plan/state.py.
# 1.4 (2026-10-17): optional "mask_pointers" block - the pointers a Mask-tab scan found (image_tools/mask/mask_pointers_state.py).
# 1.3 (2026-10-13): optional "frames" block - frame roles (dark, ignored wavelengths/cubes, reference), selection/frame_roles_state.py.
# 1.2 (2026-10-08): optional per-ROI "timeline" (geometry changes by cube, docs/roi_timeline_design_2026-10-08.md).
# 1.1: the analysis block. 1.0: first release. Older files load: a missing "timeline" means one geometry for every cube.
"""Bumped major for a breaking change, minor for an additive one - the same
rule `docs/schemas/hdf_standard.md` sets for measurement files. `load_session`
rejects an unknown schema name and an incompatible major version rather than
guessing at a file it doesn't understand.

A file of a newer *minor* version opens without the parts this build does not
know, and is then **never saved over** (`refuse_to_overwrite_newer_session`):
saving it back would delete what the newer build stored there.

1.0 -> 1.1 (2026-09-23): added the `"analysis"` block (`MetricSettings` +
`StatisticsSettings`), when the query layer gave those an owner. Additive,
so a 1.0 file still loads - the block is simply absent and both fall back
to their defaults, which is the correct reading of a session written before
they could be configured at all."""

_MASK_SCOPES = ("persistent", "individual")
_MASK_READ_WORKERS_CAP = 8
"""Most threads that decode a session's mask PNGs (`_decode_mask_changes`). Capped: beyond a handful the decode is
waiting on the disk, and this runs while the user is waiting for the window. The count itself comes from
`lspr_core.perf` (`pool_threads`: the cores this process may use, minus the cores kept free), not from `os.cpu_count()`."""

# MaskSettings' two np.ndarray fields are deliberately never persisted - see
# image_tools/mask/module.py's finding 1: they are the old app's inert "New
# mask system state", written only by a reset, never read as real input.
# Persisting them would put array data back into the JSON that decision
# took out.
_MASK_SETTINGS_SKIP_FIELDS = ("histogram_mask", "figure_mask")


# -- ROI encoding (ported from storage/workspace.py) ------------------------


def _encode_bool_mask(mask: np.ndarray) -> dict:
    mask_array = np.asarray(mask, dtype=bool)
    packed = np.packbits(mask_array.ravel(order="C"))
    return {
        "shape": [int(dim) for dim in mask_array.shape],
        "data": base64.b64encode(packed.tobytes()).decode("ascii"),
    }


def _decode_bool_mask(payload: object) -> np.ndarray | None:
    if not isinstance(payload, dict):
        return None
    shape_raw = payload.get("shape", [])
    data_raw = payload.get("data", "")
    if not (isinstance(shape_raw, list) and len(shape_raw) == 2 and isinstance(data_raw, str)):
        return None
    try:
        height, width = int(shape_raw[0]), int(shape_raw[1])
        if height <= 0 or width <= 0:
            return None
        packed = base64.b64decode(data_raw.encode("ascii"))
        unpacked = np.unpackbits(np.frombuffer(packed, dtype=np.uint8), count=height * width)
        return unpacked.astype(bool, copy=False).reshape((height, width))
    except Exception:  # noqa: BLE001 - a corrupt mask costs that one ROI its mask, not the whole session (warned)
        # A corrupt or truncated mask should cost that one ROI its mask
        # geometry, not prevent the whole session from opening.
        logger.warning("Ignoring an undecodable ROI mask in the session file", exc_info=True)
        return None


def _encode_roi_mask(roi_mask: RoiMask | None) -> dict | None:
    if roi_mask is None:
        return None
    payload = _encode_bool_mask(roi_mask.mask)
    payload["x0"] = int(roi_mask.x0)
    payload["y0"] = int(roi_mask.y0)
    return payload


def _decode_roi_mask(payload: object) -> RoiMask | None:
    mask = _decode_bool_mask(payload)
    if mask is None:
        return None
    assert isinstance(payload, dict)  # _decode_bool_mask already rejected non-dicts
    return RoiMask(x0=int(payload.get("x0", 0)), y0=int(payload.get("y0", 0)), mask=mask)


def _encode_per_wavelength(per_wavelength: dict[tuple[int, float], tuple[float, float]] | None) -> list[dict] | None:
    if not per_wavelength:
        return None
    return [
        {"cube_index": int(cube), "wavelength_nm": float(wl), "x": float(xy[0]), "y": float(xy[1])}
        for (cube, wl), xy in per_wavelength.items()
    ]


def _decode_per_wavelength(raw: object) -> dict[tuple[int, float], tuple[float, float]] | None:
    if not isinstance(raw, list) or not raw:
        return None
    decoded: dict[tuple[int, float], tuple[float, float]] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        try:
            decoded[(int(entry["cube_index"]), float(entry["wavelength_nm"]))] = (
                float(entry["x"]), float(entry["y"])
            )
        except (KeyError, TypeError, ValueError):
            continue
    return decoded or None


def _encode_shape(shape: Shape) -> dict:
    if isinstance(shape, Circle):
        return {"kind": "circle", "diameter_px": float(shape.diameter_px)}
    if isinstance(shape, Rectangle):
        return {"kind": "rectangle", "width_px": float(shape.width_px), "height_px": float(shape.height_px), "angle_deg": float(shape.angle_deg)}
    return {"kind": "mask", "mask": _encode_roi_mask(shape.mask)}


def _encode_border(border: Border) -> dict:
    return {"gap_px": float(border.gap_px), "thickness_px": float(border.thickness_px), "enabled": bool(border.enabled)}


def _decode_shape(raw: object) -> Shape:
    """A shape from its entry; raises ``ValueError`` / ``KeyError`` / ``TypeError`` for an entry that is not one (the caller skips the ROI)."""
    if not isinstance(raw, dict):
        raise TypeError("a ROI shape entry must be an object")
    kind = raw.get("kind")
    if kind == "circle":
        return Circle(float(raw["diameter_px"]))
    if kind == "rectangle":
        return Rectangle(float(raw["width_px"]), float(raw["height_px"]), float(raw.get("angle_deg", 0.0)))
    if kind == "mask":
        mask = _decode_roi_mask(raw.get("mask"))
        if mask is None:
            raise ValueError("a mask shape without a usable mask")
        return MaskShape(mask)
    raise ValueError(f"unknown ROI shape kind {kind!r}")


def _decode_border(raw: object) -> Border | None:
    if not isinstance(raw, dict):
        return None
    return Border(float(raw["gap_px"]), float(raw["thickness_px"]), bool(raw.get("enabled", True)))


_Legacy = tuple[tuple[float, float], Border]
"""What a session written before 1.12 needs to read its ROIs: the shared default ring as (inner, outer) *diameters* (a ROI without its own ring used it,
whatever its sample size) and that same ring as the new default `Border`."""
_LEGACY_DEFAULT: _Legacy = ((28.0, 36.0), Border(4.0, 4.0))


def _legacy_of_settings(raw: object, sample_diameter_px: float) -> _Legacy:
    """The `_Legacy` context of a session's ``detection_settings`` block: its ring defaults when it has them (1.11 and older), else the built-in ones."""
    if not isinstance(raw, dict) or "reference_inner_diameter_px" not in raw:
        return _LEGACY_DEFAULT
    inner, outer = float(raw["reference_inner_diameter_px"]), float(raw.get("reference_outer_diameter_px", 36.0))
    return (inner, outer), Border.from_ring_diameters(sample_diameter_px, inner, outer)


def _legacy_shape_and_border(entry: Mapping, legacy: _Legacy = _LEGACY_DEFAULT) -> tuple[Shape, Border | None]:
    """A ROI (or timeline entry) written before schema 1.12: loose fields. Always a circle unless it had a sample mask. Its ring becomes a border
    (`Border.from_ring_diameters`) from its own inner and outer diameters, each falling back (as it always did) to the session's shared default ring;
    the border is left to follow the default only when it *is* the default (a 20 px sample with the 28 / 36 ring), so every ROI keeps exactly the ring
    it was measured with. A reference mask (a free-form reference region, never created by the UI) cannot be kept: it is dropped, said in the log."""
    diameter = float(entry.get("sample_diameter_px", 20.0))
    sample_mask = _decode_roi_mask(entry.get("sample_mask")) if entry.get("sample_geometry_type") == "mask" else None
    shape: Shape = MaskShape(sample_mask) if sample_mask is not None else Circle(diameter)
    if entry.get("reference_mask") is not None and entry.get("reference_geometry_type") == "mask":
        logger.warning("A session ROI has a free-form reference region, which this version cannot keep: it uses the default border instead.")
    if entry.get("reference_geometry_type") == "none":
        return shape, NO_BORDER
    if not isinstance(shape, Circle):
        return shape, None
    (default_inner, default_outer), default_border = legacy
    inner, outer = entry.get("reference_inner_diameter_px"), entry.get("reference_outer_diameter_px")
    border = Border.from_ring_diameters(
        diameter, default_inner if inner is None else float(inner), default_outer if outer is None else float(outer)
    )
    return shape, (None if inner is None and outer is None and border == default_border else border)


def _decode_shape_and_border(entry: Mapping, legacy: _Legacy = _LEGACY_DEFAULT) -> tuple[Shape, Border | None]:
    """The shape and border of a ROI / timeline entry, in the 1.12 form or (when it has no "shape") in the older one."""
    if "shape" in entry:
        return _decode_shape(entry["shape"]), _decode_border(entry.get("border"))
    return _legacy_shape_and_border(entry, legacy)


def _encode_timeline(timeline: RoiTimeline | None) -> dict | None:
    """The ROI's geometry changes by cube (schema 1.2). ``None`` when it has none, so a session without a
    timeline looks exactly as it did before."""
    if not timeline:
        return None

    def encode(change: RoiGeometryChange) -> dict:
        g = change.geometry
        entry = {"cube": int(change.cube), "x": float(g.center_x), "y": float(g.center_y), "shape": _encode_shape(g.shape)}
        if g.border is not None:
            entry["border"] = _encode_border(g.border)
        return entry

    return {"persistent": [encode(c) for c in timeline.persistent], "individual": [encode(c) for c in timeline.individual]}


def _decode_timeline(raw: object, legacy: _Legacy = _LEGACY_DEFAULT) -> RoiTimeline | None:
    """Lenient, like the rest of the decoder: a malformed change is skipped (and logged); no usable change -> ``None``."""
    if not isinstance(raw, dict):
        return None

    def decode(entries: object, scope: str) -> tuple[RoiGeometryChange, ...]:
        out: dict[int, RoiGeometryChange] = {}
        for entry in entries if isinstance(entries, list) else []:
            try:
                shape, border = _decode_shape_and_border(entry, legacy)
                geometry = RoiGeometry(float(entry["x"]), float(entry["y"]), shape, border)
                out[int(entry["cube"])] = RoiGeometryChange(int(entry["cube"]), scope, geometry)
            except (AttributeError, KeyError, TypeError, ValueError):
                logger.warning("Skipping an undecodable ROI geometry change in the session file", exc_info=True)
        return tuple(out[cube] for cube in sorted(out))

    timeline = RoiTimeline(decode(raw.get("persistent"), "persistent"), decode(raw.get("individual"), "individual"))
    return timeline if timeline else None


def _encode_area_roi(area_roi: AreaRoi) -> dict:
    """Shallow field enumeration, **not** `asdict()` - ported from
    `storage/workspace.py` along with its measured reason.

    `asdict()` recursively deep-copies every field, including
    `per_wavelength` and the two mask arrays, all three of which are then
    immediately overwritten below with their own JSON-safe encoding - so
    the deep copy is thrown away unused. On a real dataset that deepcopy
    measured ~2 s of ~3.6 s per 160 ROIs, paid on every close and on every
    autosave's unchanged-check. Every other `AreaRoi` field is a plain
    scalar, for which `getattr()` is exactly as correct."""
    payload = {f.name: getattr(area_roi, f.name) for f in fields(area_roi)}
    payload["shape"] = _encode_shape(area_roi.shape)
    if area_roi.border is None:  # schema 1.12: written only when the ROI has a border of its own
        payload.pop("border")
    else:
        payload["border"] = _encode_border(area_roi.border)
    payload["per_wavelength"] = _encode_per_wavelength(area_roi.per_wavelength)
    payload["timeline"] = _encode_timeline(area_roi.timeline)
    if area_roi.role == "sample":  # schema 1.11: written only when not the default
        payload.pop("role")
    if area_roi.reference_roi_ids:
        payload["reference_roi_ids"] = [int(i) for i in area_roi.reference_roi_ids]
    else:
        payload.pop("reference_roi_ids")
    if not area_roi.ignored:  # schema 1.24: written only when set
        payload.pop("ignored")
    return payload


def _decode_area_rois(raw: object, legacy: _Legacy = _LEGACY_DEFAULT) -> list[AreaRoi]:
    """Decode leniently: an entry missing the two fields with no default
    (`area_roi_id` and a position) is skipped, unknown keys are ignored, and
    anything else falls back to the dataclass default. A session file
    written by a newer build should open in an older one minus the fields it
    doesn't know, rather than failing outright."""
    if not isinstance(raw, list):
        return []
    known = {f.name for f in fields(AreaRoi)}
    decoded: list[AreaRoi] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        try:
            kwargs = {key: value for key, value in entry.items() if key in known}
            kwargs["area_roi_id"] = int(entry["area_roi_id"])
            kwargs["center_x"] = float(entry["center_x"])
            kwargs["center_y"] = float(entry["center_y"])
            kwargs["shape"], kwargs["border"] = _decode_shape_and_border(entry, legacy)
            kwargs["per_wavelength"] = _decode_per_wavelength(entry.get("per_wavelength"))
            kwargs["timeline"] = _decode_timeline(entry.get("timeline"), legacy)
            kwargs["role"] = str(entry.get("role", "sample"))  # an unknown role is repaired (and logged) by RoiToolbox.restore_state
            kwargs["reference_roi_ids"] = tuple(sorted({int(i) for i in entry.get("reference_roi_ids") or ()}))
            kwargs["ignored"] = entry.get("ignored", False) is True  # only a real true: anything else is "not ignored" (the safe side is to count the ROI)
            decoded.append(AreaRoi(**kwargs))
        except (KeyError, TypeError, ValueError):
            logger.warning("Skipping an undecodable ROI in the session file", exc_info=True)
    return decoded


def _decode_dataclass_list(raw: object, cls):
    """Rebuild a list of plain (all-scalar-field) dataclasses, ignoring
    unknown keys - the lenient counterpart to `asdict()` on the way out."""
    if not isinstance(raw, list):
        return []
    known = {f.name for f in fields(cls)}
    out = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        try:
            out.append(cls(**{key: value for key, value in entry.items() if key in known}))
        except (TypeError, ValueError):
            logger.warning("Skipping an undecodable %s in the session file", cls.__name__, exc_info=True)
    return out


def _decode_chromatic_models(block: dict) -> ModelTable:
    """The fitted models of a "chromatic" block: the runs of a 1.18 file (``model_runs``), else the one-record-per-frame list of a 1.17 (or older) file (``models``), turned into the same runs.
    Both present (not written by any build): the runs win."""
    if "model_runs" in block:
        return ModelTable.from_payload(block.get("model_runs"))
    return ModelTable.from_records(_decode_dataclass_list(block.get("models"), ChromaticTransformModel))


def _decode_settings(raw: object, default, nested: dict | None = None):
    """Rebuild one settings dataclass from its block, falling back to the
    default for anything missing or unknown. `nested` names fields that are
    themselves dataclasses and the class to rebuild each from."""
    if not isinstance(raw, dict):
        return default
    known = {f.name for f in fields(default)}
    kwargs = {key: value for key, value in raw.items() if key in known}
    for name, cls in (nested or {}).items():
        if isinstance(kwargs.get(name), dict):
            nested_known = {f.name for f in fields(cls)}
            kwargs[name] = cls(**{k: v for k, v in kwargs[name].items() if k in nested_known})
    try:
        return replace(default, **kwargs)
    except (TypeError, ValueError):
        logger.warning("Ignoring an undecodable settings block; using defaults", exc_info=True)
        return default


# -- the session state itself ----------------------------------------------


@dataclass
class SessionState:
    """Everything a session restores, as plain dataclasses - one field per
    owning module, mirroring the on-disk block structure.

    Deliberately *not* a reference to the modules themselves: this file
    stays Qt-free and testable, and whoever owns the modules does the
    reading and applying (`app_wiring/session.capture_session`/`apply_session`)."""

    geometry: GeometrySettings = field(default_factory=GeometrySettings)
    background: BackgroundSettings = field(default_factory=BackgroundSettings)
    mask_settings: MaskSettings = field(default_factory=MaskSettings)
    mask_changes: tuple[MaskChange, ...] = ()
    chromatic_settings: ChromaticSettings = field(default_factory=ChromaticSettings)
    chromatic_models: ModelTable = field(default_factory=ModelTable)
    """The fitted models as runs of cubes (`ModelTable`). A tuple of one record per frame is accepted and turned into runs (`__post_init__`): tests and callers that build a state by hand."""
    chromatic_landmarks: tuple[ChromaticLandmarkObservation, ...] = ()
    detection_settings: AreaRoiDetectionSettings = field(default_factory=AreaRoiDetectionSettings)
    metric_settings: MetricSettings = field(default_factory=MetricSettings)
    statistics_settings: StatisticsSettings = field(default_factory=StatisticsSettings)
    rois: tuple[AreaRoi, ...] = ()
    groups: tuple[AreaRoiGroup, ...] = ()
    arrays: tuple[RoiArrayGroup, ...] = ()
    selected_cube: int = 0
    selected_wavelength: float = 0.0
    selected_roi_ids: tuple[int, ...] = ()
    selection_locked: bool = False  # the ROI selection lock (schema 1.10)
    hidden_roi_types: tuple[str, ...] = ()  # the ROI types switched off in the table's Show filter (schema 1.25)
    frame_roles: FrameRolesState = field(default_factory=FrameRolesState)
    mask_pointers: MaskPointersState = field(default_factory=MaskPointersState)
    plan_edits: PlanEditsState = field(default_factory=PlanEditsState)
    refractive_index: RiTable | None = None  # the imported RIs.txt (None: none imported)
    spectral_correction: dict | None = None  # the "spectral_correction" block as plain data (schema 1.13); None: no table
    plot_line_order: dict | None = None  # the "plot_line_order" block as plain data (schema 1.16): {plot: [names]}, first = in front; None: none set
    plot_axes: dict | None = None  # the "plot_axes" block as plain data (schema 1.17), see `PlotAxesModule.state`; None: none set
    position_correction: dict | None = None  # the "position_correction" block as plain data (schema 1.22), see `CorrectionsModule.state`; None: off, no table
    lbl_fit: dict | None = None  # the "lbl_fit" block as plain data (schema 1.27), see `LblFitModule.state`: {"options": {...}}; None: the defaults
    pixel_grid: PixelGrid | None = None
    """The window of the dataset's stored planes every position of the session is counted in (schema 1.26, `pixel_grid.py`). None: not
    known - a file from before 1.26 (made in the whole stored plane) or a state built by hand. Saving stamps the loaded dataset's grid."""
    mask_versions: dict[MaskChange, int] = field(default_factory=dict)
    """Only filled by `load_session`: which file version each mask change was read from, for
    `SessionWriter.seed`. Not part of the saved format, and empty in a state captured from the modules (it says
    "this writer knows nothing about what is on disk", which is where the writer starts anyway)."""
    file_version: str | None = None
    """Only filled by `load_session`: the ``schema_version`` of the file read (`is_newer_than_this_build` tells a file of a newer build)."""
    load_notes: tuple[str, ...] = ()
    """Only filled by `load_session`: what could not be read and was left out, one line each (the WARNINGs the decode logged, `LoadNotes`).
    Empty when everything was read. Not saved; the app tells the user and keeps a copy of the file as read (`keep_copy_as_read`)."""

    def __post_init__(self) -> None:
        if not isinstance(self.chromatic_models, ModelTable):  # one record per frame (a test, an old caller): the same fits, as runs
            self.chromatic_models = ModelTable.from_records(self.chromatic_models)


def session_dir(root: Path) -> Path:
    return Path(root) / "session"


def session_path(root: Path) -> Path:
    return session_dir(root) / "session.json"


class NewerSessionError(RuntimeError):
    """The session on disk was saved by a newer build of the app; this build does not save over it."""


_VERSION_IN_HEAD = re.compile(r'"schema_version"\s*:\s*"(\d+(?:\.\d+)*)"')
_CREATED_IN_HEAD = re.compile(r'"created_at_utc"\s*:\s*"([^"]+)"')
_HEAD_BYTES = 4096  # "schema_version" and "created_at_utc" are among the first keys `prepare_session` writes: always in the first few hundred bytes


def _file_head(path: Path) -> str | None:
    """The first few KB of the file at ``path`` as text, or None when there is no file."""
    try:
        with open(path, "rb") as handle:
            return handle.read(_HEAD_BYTES).decode("utf-8", errors="replace")
    except FileNotFoundError:
        return None


def _version_tuple(version: str) -> tuple[int, ...]:
    """``"1.10"`` -> ``(1, 10)``: compared as numbers, so 1.10 is newer than 1.9."""
    return tuple(int(part) for part in version.split("."))


def session_file_version(path: Path) -> str | None:
    """The ``schema_version`` written at the top of the session file at ``path``, or None (no file, or none found in its head).
    Reads only the first few KB: called before every save."""
    head = _file_head(path)
    if head is None:
        return None
    match = _VERSION_IN_HEAD.search(head)
    return None if match is None else match.group(1)


def is_newer_than_this_build(version: str) -> bool:
    """True when a session of ``version`` was written by a newer build than this one (`SESSION_SCHEMA_VERSION`)."""
    try:
        return _version_tuple(version) > _version_tuple(SESSION_SCHEMA_VERSION)
    except ValueError:
        return False


def refuse_to_overwrite_newer_session(path: Path) -> None:
    """Raise `NewerSessionError` when the session file at ``path`` was written by a newer build.

    An older build reads such a file "minus the fields it does not know" (`_decode_area_roi`, the optional blocks), so saving
    it back would delete what the newer build stored there: the LbL series, the line order, the spectral correction, and a
    reference ROI would be saved as a sample (1.11). The file is left exactly as it is; the autosave shows the message."""
    version = session_file_version(path)
    if version is not None and is_newer_than_this_build(version):
        raise NewerSessionError(
            f"this session was saved by a newer version of the app (session format {version}; this version writes "
            f"{SESSION_SCHEMA_VERSION}). It is not saved over, so nothing the newer version stored is lost: "
            f"changes made here are not kept. Update the app to keep working on this dataset."
        )


def _masks_dir(root: Path) -> Path:
    return session_dir(root) / "masks"


def _encode_mask_settings(settings: MaskSettings) -> dict:
    return {
        f.name: getattr(settings, f.name)
        for f in fields(settings)
        if f.name not in _MASK_SETTINGS_SKIP_FIELDS
    }


@dataclass(frozen=True)
class PreparedSession:
    """A session ready to be written: everything is plain data nobody else can change any more.

    ``payload`` is the JSON-ready dict **except** ``payload["mask"]["changes"]``, which the writer fills in because the
    version numbers depend on what is already on disk, and ``payload["mask_pointers"]``, which the writer encodes from
    ``mask_pointers`` (an immutable list of up to hundreds of events with their contours: 4 ms of work that does not
    belong on the GUI thread). ``mask_changes`` are immutable (`MaskChange` keeps compressed pixels).
    Do not modify ``payload`` after `prepare_session` returned it."""

    payload: dict
    mask_changes: tuple[MaskChange, ...]
    naming: FrameNamingScheme
    mask_pointers: MaskPointersState = field(default_factory=MaskPointersState)


@dataclass
class MaskWriteStats:
    """What one `SessionWriter.write` did with the mask changes (for the log line)."""

    masks: int = 0
    reused: int = 0  # already saved by this writer and the file is still there: nothing read, nothing written
    verified: int = 0  # not known to this writer: the file on disk was read back and matched
    written: int = 0  # a PNG was written (a new mask, or a changed one: a new version)


class SessionWriter:
    """Writes `PreparedSession`s to disk. **Use from one thread at a time** (the autosave's worker); not thread-safe on its own.

    Remembers which `MaskChange` it has put on disk (as which file version) for the root it wrote last. Saving the session
    again then costs one directory listing plus the JSON, however many masks there are: a mask the writer knows, whose file is
    still listed, is neither decoded nor read back. Anything else takes the full path through
    `persist_mask_snapshot_with_status` (look at what is on disk, write only if no identical version exists), which is also
    what a freshly made writer does for every mask, so the files are the same as before this cache existed.

    The remembered set is exactly the last saved timeline, so a mask removed from the session is not kept alive, and a change
    of root or of the frame-naming scheme starts it again from nothing. Not guarded against someone replacing a session PNG
    with different pixels behind the app's back (a missing file is noticed, a swapped one is not)."""

    def __init__(self) -> None:
        self._root: Path | None = None
        self._naming: FrameNamingScheme | None = None
        self._known: dict[MaskChange, int] = {}  # mask change -> version of its file in <root>/session/masks
        self.last_stats = MaskWriteStats()

    def seed(self, root: Path, naming: FrameNamingScheme, known: Mapping[MaskChange, int]) -> None:
        """Start from what a **load** found on disk (`SessionState.mask_versions`) instead of from nothing.

        Without this, the first save after opening a session read every mask PNG back to work out which version
        each change already is - 411 masks cost 5 s on a fast disk and 11 s on the maintainer's (measured,
        `docs/session_write_cost_2026-10-21.md`), on the autosave thread but contending with the GUI
        for the GIL the whole time. The versions were in the JSON that load just read, so nothing has to be
        re-derived; a file that has since gone missing is still caught, because `_encode_mask_changes` checks the
        directory listing before trusting a remembered version."""
        self._root, self._naming, self._known = Path(root), naming, dict(known)

    def write(self, root: Path, prepared: PreparedSession) -> Path:
        """Write `prepared` under ``root/session/``, returning the JSON's path.

        Raises `NewerSessionError`, before anything is written, when the session on disk was saved by a newer build
        (`refuse_to_overwrite_newer_session`)."""
        root = Path(root)
        refuse_to_overwrite_newer_session(session_path(root))
        created_at_utc = _created_at_utc(root)
        with timed(logger, "session.write", root=root.name) as t:
            encoded, stats = self._encode_mask_changes(root, prepared.mask_changes, prepared.naming)
            self.last_stats = stats
            mask_block = {**prepared.payload["mask"], "changes": encoded}
            # same key order as `prepared.payload`
            payload = {
                **prepared.payload,
                "created_at_utc": created_at_utc,
                "saved_at_utc": _utc_now(),
                "mask": mask_block,
                "mask_pointers": mask_pointers_to_payload(prepared.mask_pointers),
            }
            path = session_path(root)
            characters = write_json_atomic(path, payload)
            t.set(
                masks=stats.masks, reused=stats.reused, verified=stats.verified, written=stats.written,
                json_kb=round(characters / 1024.0, 1),
            )
        return path

    def _encode_mask_changes(
        self, root: Path, changes: tuple[MaskChange, ...], naming: FrameNamingScheme
    ) -> tuple[list[dict], MaskWriteStats]:
        """Write each change's pixels as a versioned PNG and record only the
        reference in the JSON.

        Re-saving a mask whose content is unchanged reuses its existing version
        and writes nothing. That dedup is scoped to one (frame, scope) group,
        since the frame is part of the filename, so this writes one file per
        change rather than one per distinct image."""
        if root != self._root or naming != self._naming:
            self._root, self._naming, self._known = root, naming, {}
        masks_dir = _masks_dir(root)
        try:
            with os.scandir(masks_dir) as entries:
                present = {entry.name for entry in entries}
        except FileNotFoundError:
            present = set()
        stats = MaskWriteStats(masks=len(changes))
        known: dict[MaskChange, int] = {}
        encoded: list[dict] = []
        for change in changes:
            cube_index, wavelength_nm = int(change.frame[0]), float(change.frame[1])
            tag = mask_scope_tag(change.scope)
            version = self._known.get(change)
            if version is not None and MaskSnapshotRef(cube_index, wavelength_nm, tag, version).filename(naming) in present:
                stats.reused += 1
            else:
                mask_8bit = change.plane_uncached().astype(np.uint8) * 255  # not through the GUI's shared decode cache
                ref, is_new = persist_mask_snapshot_with_status(
                    masks_dir, mask_8bit, cube_index=cube_index, wavelength_nm=wavelength_nm, tag=tag, naming=naming,
                    present=present,  # already listed above: no directory scan per mask
                )
                version = int(ref.version)
                if is_new:
                    present.add(ref.filename(naming))  # so a later change in the same group sees this version
                    stats.written += 1
                else:
                    stats.verified += 1
            known[change] = version
            encoded.append({
                "cube_index": cube_index,
                "wavelength_nm": wavelength_nm,
                "scope": str(change.scope),
                "version": version,
                **({"from_frame": True} if change.scope == "persistent" and not change.whole_cube else {}),  # schema 1.21
            })
        self._known = known
        return encoded, stats


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _created_at_utc(root: Path) -> str | None:
    """The ``created_at_utc`` to write for the session at ``root`` (schema 1.23): the one already in its file; for a file of 1.22 or older,
    the creation time of its record in sessions/index.json (None when there is none: unknown); for a session not yet written, now."""
    head = _file_head(session_path(root))
    if head is not None:
        match = _CREATED_IN_HEAD.search(head)
        if match is not None:
            return match.group(1)
    record_time = _index_created_at(root)
    if record_time:
        return record_time
    return _utc_now() if head is None else None


def _index_created_at(root: Path) -> str | None:
    """When the session at ``root`` (``<home>/sessions/<id>``) was created, from its index record; None when the folder is not a listed
    session (a test folder, an exported copy) or the index cannot be read (the save must not fail over a provenance field)."""
    if root.parent.name != "sessions":
        return None
    try:
        record = session_index.load_session_index(root.parent.parent).get(root.name)
    except (OSError, ValueError):
        return None
    return None if record is None or not record.created_at_utc else str(record.created_at_utc)


def _decode_mask_changes(
    root: Path,
    raw: object,
    naming: FrameNamingScheme,
    progress: Callable[[int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> tuple[tuple[MaskChange, ...], dict[MaskChange, int]]:
    """The changes, plus which file version each one came from - `SessionWriter.seed` uses that so the first save
    after a load does not read all those PNGs back to work out what it already knows.

    **The PNGs are read on a small thread pool**: one per mask, and a mask-heavy session has
    hundreds (411 in the maintainer's), which cost 4-8 s of a frozen window because `load_session` runs on the
    GUI thread. Both heavy steps release the GIL - OpenCV's decode and the zlib compression `MaskChange` does on
    construction - so the reads overlap instead of queueing. The order of the returned changes is the file's
    order either way; a missing or undecodable entry is still skipped with a warning, as before.

    ``progress(done, total)`` is called as each mask arrives (in the file's order), and ``cancelled`` is checked at each: the
    load then stops with `Cancelled` and the masks not yet started are never read (the load runs off the GUI
    thread, `storage/session_load_task.py`)."""
    if not isinstance(raw, list) or not raw:
        return (), {}

    specs: list[tuple[int, float, str, bool, MaskSnapshotRef]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        try:
            cube_index = int(entry["cube_index"])
            wavelength_nm = float(entry["wavelength_nm"])
            scope = str(entry["scope"])
            if scope not in _MASK_SCOPES:
                raise ValueError(f"unknown mask scope {scope!r}")
            whole_cube = scope == "persistent" and not bool(entry.get("from_frame"))  # absent: a 1.20 or older persistent mask
            specs.append((cube_index, wavelength_nm, scope, whole_cube, MaskSnapshotRef(
                cube_index=cube_index, wavelength_nm=wavelength_nm,
                tag=mask_scope_tag(scope), version=int(entry["version"]),
            )))
        except (KeyError, TypeError, ValueError):
            logger.warning("Skipping an undecodable mask change in the session file", exc_info=True)

    masks_dir = _masks_dir(root)

    def read(spec: tuple[int, float, str, bool, MaskSnapshotRef]) -> tuple[MaskChange, int] | Path:
        """Worker: decode one mask into a `MaskChange`, or return the path that could not be read."""
        import cv2  # local import, same convention analysis/provenance.py uses

        cube_index, wavelength_nm, scope, whole_cube, ref = spec
        path = masks_dir / ref.filename(naming)
        image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        if image is None:
            return path
        return MaskChange(
            frame=(cube_index, wavelength_nm), scope=scope, mask=np.asarray(image, dtype=bool), whole_cube=whole_cube
        ), ref.version

    workers = max(1, min(len(specs), get_runtime().pool_threads(_MASK_READ_WORKERS_CAP)))
    results: list[tuple[MaskChange, int] | Path] = []
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="session-masks") as pool:
        futures = [pool.submit(read, spec) for spec in specs]
        try:
            for done, future in enumerate(futures, start=1):
                if cancelled is not None and cancelled():
                    raise Cancelled()
                results.append(future.result())
                if progress is not None:
                    progress(done, len(futures))
        except BaseException:
            for future in futures:
                future.cancel()  # the ones not started yet; the pool's exit waits only for those already running
            raise

    decoded: list[MaskChange] = []
    versions: dict[MaskChange, int] = {}
    for result in results:
        if isinstance(result, Path):
            # The JSON references a PNG that isn't there. Dropping just that change is better than refusing the
            # whole session: the rest of the timeline, the ROIs and every setting are still perfectly restorable.
            logger.warning("Session mask file missing, skipping that change: %s", result)
            continue
        change, version = result
        decoded.append(change)
        versions[change] = version
    return tuple(decoded), versions


_LANDMARK_FIELDS = tuple(f.name for f in fields(ChromaticLandmarkObservation))


def _flat_asdict(obj: object, names: tuple[str, ...]) -> dict:
    """`dataclasses.asdict` for a dataclass whose fields are plain values or lists (of plain values or lists): the same dict, ~5x faster.

    The autosave turns the session into plain data on the GUI thread; `asdict` on the ~8,000 chromatic models of a real session took ~85 ms
    of the ~95 ms (and ~340 ms with Play running; ``docs/spectra_sensorgram_draw_cost_2026-11-02.md``). The field names come
    from the dataclass, so a new field is included; a field holding something else (a nested dataclass) is refused by a test."""
    out = {}
    for name in names:
        value = getattr(obj, name)
        if isinstance(value, list):
            value = [list(item) if isinstance(item, list) else item for item in value]
        out[name] = value
    return out


def prepare_session(state: SessionState, naming: FrameNamingScheme) -> PreparedSession:
    """Turn `state` into a `PreparedSession`: plain data, copied, ready to be written from any thread. No file is touched.

    `naming` is the dataset's frame-tag scheme (`FrameNamingScheme.
    for_dataset`), passed in rather than derived here because only the
    caller knows the dataset - and it must be the *same* scheme on save and
    load, or a mask's filename won't be found again."""
    payload = {
        "schema_name": SESSION_SCHEMA_NAME,
        "schema_version": SESSION_SCHEMA_VERSION,
        "app_name": APP_NAME,
        "app_version": APP_VERSION,
        "created_at_utc": None,  # filled in by `SessionWriter.write` (it knows what is on disk), schema 1.23
        "saved_at_utc": None,  # likewise
        "frame_naming": {"cube_digits": naming.cube_digits, "wavelength_decimals": naming.wavelength_decimals},
        "geometry": asdict(state.geometry),
        "background": asdict(state.background),
        "mask": {
            "settings": _encode_mask_settings(state.mask_settings),
            "changes": [],  # filled in by `SessionWriter.write`
        },
        "chromatic": {
            "settings": asdict(state.chromatic_settings),
            "model_runs": state.chromatic_models.to_payload(),  # one entry per run of cubes with identical numbers (26 on a large dataset, not 69,030 records), schema 1.18
            "landmarks": [_flat_asdict(landmark, _LANDMARK_FIELDS) for landmark in state.chromatic_landmarks],
        },
        # Its own block, not folded into "roi": these drive the query layer
        # (how stored numbers are displayed), and nothing in them can make a
        # stored cell stale - see analysis/settings.py.
        "analysis": {
            "metric": asdict(state.metric_settings),
            "statistics": asdict(state.statistics_settings),
        },
        "roi": {
            "detection_settings": asdict(state.detection_settings),
            "rois": [_encode_area_roi(roi) for roi in state.rois],
            "groups": [asdict(group) for group in state.groups],
            "arrays": [asdict(array_group) for array_group in state.arrays],
        },
        "frames": asdict(state.frame_roles),
        "plan": state.plan_edits.to_payload(),
        **({} if state.refractive_index is None else {"refractive_index": state.refractive_index.to_payload()}),
        **({} if state.spectral_correction is None else {"spectral_correction": dict(state.spectral_correction)}),
        **({} if not state.plot_line_order else {"plot_line_order": {plot: list(names) for plot, names in state.plot_line_order.items()}}),
        **({} if not state.lbl_fit else {"lbl_fit": dict(state.lbl_fit)}),
        **({} if not state.plot_axes else {"plot_axes": copy.deepcopy(state.plot_axes)}),
        **({} if not state.position_correction else {"position_correction": copy.deepcopy(state.position_correction)}),
        **({} if state.pixel_grid is None else {"pixel_grid": state.pixel_grid.to_payload()}),
        "mask_pointers": None,  # filled in by `SessionWriter.write` from `PreparedSession.mask_pointers`
        "selection": {
            "cube_index": int(state.selected_cube),
            "wavelength_nm": float(state.selected_wavelength),
            "selected_roi_ids": sorted(int(roi_id) for roi_id in state.selected_roi_ids),
            **({"locked": True} if state.selection_locked else {}),  # absent = free: a session without a lock is written as before
            **({"hidden_types": sorted(state.hidden_roi_types)} if state.hidden_roi_types else {}),  # absent = every ROI shown (schema 1.25)
        },
    }
    return PreparedSession(
        payload=payload, mask_changes=tuple(state.mask_changes), naming=naming, mask_pointers=state.mask_pointers
    )


def save_session(root: Path, state: SessionState, naming: FrameNamingScheme) -> Path:
    """Write `state` under `root/session/`, returning the JSON's path: `prepare_session` and a fresh `SessionWriter`, in one
    call and on the calling thread. The autosave does the two steps separately (prepare on the GUI thread, write on its worker)."""
    return SessionWriter().write(root, prepare_session(state, naming))


def load_session(
    root: Path, progress: ProgressCallback | None = None, cancelled: Callable[[], bool] | None = None
) -> SessionState | None:
    """Read `root/session/session.json`, or `None` if there isn't one.

    ``progress(fraction, message)`` and ``cancelled()`` are for a caller that loads off the GUI thread (the Qt-free
    `progress` convention: cancelling raises `Cancelled`); the masks are almost all of the time, so they own most of the bar.

    A missing file is the ordinary fresh-dataset case, not an error - the
    same contract `analysis/store.read_all_cells` follows. A file that is
    unreadable, isn't this schema, or is a future major version raises:
    silently starting from defaults would look identical to "this dataset
    was never set up", and the difference matters when the alternative is
    losing an afternoon of ROI placement."""
    def report(fraction: float, message: str) -> None:
        if cancelled is not None and cancelled():
            raise Cancelled()
        if progress is not None:
            progress(fraction, message)

    path = session_path(Path(root))
    if not path.is_file():
        return None
    report(0.0, "Reading the session file")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} is not a session file (expected a JSON object)")

    name = payload.get("schema_name")
    if name != SESSION_SCHEMA_NAME:
        raise ValueError(f"{path} has schema_name {name!r}, expected {SESSION_SCHEMA_NAME!r}")
    version = str(payload.get("schema_version", "0.0"))
    if version.split(".")[0] != SESSION_SCHEMA_VERSION.split(".")[0]:
        raise ValueError(
            f"{path} is schema version {version}, which this build "
            f"(supporting {SESSION_SCHEMA_VERSION}) cannot read"
        )
    if is_newer_than_this_build(version):
        logger.warning(
            "%s is session format %s, newer than this build's %s: opened without the parts this build does not know, "
            "and it will not be saved over (refuse_to_overwrite_newer_session)", path, version, SESSION_SCHEMA_VERSION,
        )

    with LoadNotes.collect() as notes:
        state = _decode_payload(Path(root), payload, report, cancelled)
    state.file_version = version
    state.load_notes = tuple(notes.notes)
    if state.load_notes:
        logger.warning("%s: %d part(s) of the session could not be read and were left out", path, len(state.load_notes))
    return state


def _decode_payload(
    root: Path, payload: dict, report: Callable[[float, str], None], cancelled: Callable[[], bool] | None
) -> SessionState:
    """Everything `load_session` reads after the header checks (the part whose WARNINGs are the load notes)."""
    naming_raw = payload.get("frame_naming") or {}
    naming = FrameNamingScheme(
        cube_digits=int(naming_raw.get("cube_digits", 1)),
        wavelength_decimals=int(naming_raw.get("wavelength_decimals", 0)),
    )

    mask_block = payload.get("mask") or {}
    report(0.03, "Loading masks")
    mask_changes, mask_versions = _decode_mask_changes(
        Path(root), mask_block.get("changes"), naming,
        progress=lambda done, total: report(min(0.95, 0.03 + 0.92 * done / total), f"Loading masks: {done} of {total}"),
        cancelled=cancelled,
    )
    report(0.95, "Reading ROIs, chromatic correction and settings")
    chromatic_block = payload.get("chromatic") or {}
    roi_block = payload.get("roi") or {}
    detection_settings = _decode_settings(roi_block.get("detection_settings"), AreaRoiDetectionSettings())
    legacy_ring = _legacy_of_settings(roi_block.get("detection_settings"), detection_settings.sample_diameter_px)
    if legacy_ring is not _LEGACY_DEFAULT and "border_gap_px" not in (roi_block.get("detection_settings") or {}):
        # a session before 1.12 kept the shared ring as two diameters: the same ring is now the default border (gap, thickness)
        detection_settings = replace(detection_settings, border_gap_px=legacy_ring[1].gap_px, border_thickness_px=legacy_ring[1].thickness_px)
    analysis_block = payload.get("analysis") or {}
    selection_block = payload.get("selection") or {}

    return SessionState(
        geometry=_decode_settings(payload.get("geometry"), GeometrySettings(), {"crop": CropDefinition}),
        background=_decode_settings(payload.get("background"), BackgroundSettings()),
        mask_settings=_decode_settings(mask_block.get("settings"), MaskSettings()),
        mask_changes=mask_changes,
        mask_versions=mask_versions,
        chromatic_settings=_decode_settings(
            chromatic_block.get("settings"), ChromaticSettings(),
            {"chromatic_grid_bounds": GridBoundsDefinition},
        ),
        chromatic_models=_decode_chromatic_models(chromatic_block),
        chromatic_landmarks=tuple(
            _decode_dataclass_list(chromatic_block.get("landmarks"), ChromaticLandmarkObservation)
        ),
        detection_settings=detection_settings,
        # Absent in a 1.0 file - `_decode_settings` returns the default,
        # which is the right reading of a session written before these
        # could be configured.
        metric_settings=_decode_settings(analysis_block.get("metric"), LEGACY_METRIC_DEFAULTS),  # old defaults for missing keys (settings.py)
        statistics_settings=_decode_settings(analysis_block.get("statistics"), StatisticsSettings()),
        rois=tuple(_decode_area_rois(roi_block.get("rois"), legacy_ring)),
        groups=tuple(_decode_dataclass_list(roi_block.get("groups"), AreaRoiGroup)),
        arrays=tuple(_decode_dataclass_list(roi_block.get("arrays"), RoiArrayGroup)),
        selected_cube=int(selection_block.get("cube_index", 0)),
        selected_wavelength=float(selection_block.get("wavelength_nm", 0.0)),
        selected_roi_ids=tuple(int(roi_id) for roi_id in selection_block.get("selected_roi_ids", ())),
        selection_locked=selection_block.get("locked", False) is True,  # a missing key (schema < 1.10), or anything but a true, is "free"
        hidden_roi_types=tuple(sorted(clean_types(selection_block.get("hidden_types") or ()))),  # a missing key (schema < 1.25): every ROI shown
        frame_roles=FrameRolesState.from_payload(payload.get("frames")),
        mask_pointers=mask_pointers_from_payload(payload.get("mask_pointers")),
        plan_edits=PlanEditsState.from_payload(payload.get("plan")),
        refractive_index=_decode_ri_table(payload.get("refractive_index")),
        spectral_correction=_decode_spectral_block(payload.get("spectral_correction")),
        plot_line_order=_decode_line_order(payload.get("plot_line_order")),
        lbl_fit=_decode_lbl_fit(payload.get("lbl_fit")),
        plot_axes=payload.get("plot_axes") if isinstance(payload.get("plot_axes"), dict) else None,  # the module reads it leniently and says what it left out
        position_correction=payload.get("position_correction") if isinstance(payload.get("position_correction"), dict) else None,  # read leniently by the module
        # Not lenient: without it every position could be read in the wrong window. A block that cannot be read fails the load (the file is kept).
        pixel_grid=None if payload.get("pixel_grid") is None else PixelGrid.from_payload(payload["pixel_grid"]),
    )


class LoadNotes(logging.Handler):
    """Collects the WARNINGs logged **by this thread** while a session is decoded (`docs/session_save_load_audit_2026-12-17.md` B3).

    The decoder is lenient on purpose: a ROI, mask, group, plan step or block it cannot read is left out with a WARNING, and the rest of the
    session opens. Those WARNINGs used to reach only the log, and the next autosave then wrote the session without the parts left out. Every
    lenient reader (here and in the modules' own ``from_payload``) already logs such a WARNING, so collecting them while the decode runs finds
    every part left out, including those of a reader added later, without a counter threaded through each one. Only records of the decoding
    thread count: another thread's warnings (a scan running meanwhile) are not about this file."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self._thread = threading.get_ident()
        self.notes: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread == self._thread:
            self.notes.append(record.getMessage())

    @classmethod
    @contextmanager
    def collect(cls) -> Iterator["LoadNotes"]:
        notes = cls()
        package_logger = logging.getLogger(__name__.split(".")[0])  # lspr_imaging_app: every module's logger is below it
        package_logger.addHandler(notes)
        try:
            yield notes
        finally:
            package_logger.removeHandler(notes)


AS_READ_PREFIX = "session_as_read_"
BEFORE_IMPORT_PREFIX = "session_before_import_"
BEFORE_GRID_MOVE_PREFIX = "session_before_grid_move_"


def keep_copy_as_read(root: Path) -> Path | None:
    """Copy ``root``'s session file, as it is on disk, to ``session/session_as_read_<UTC time>.json`` beside it, and return the copy's path
    (None: no file). Called after a load that left parts out (`SessionState.load_notes`), before anything can save over the file: the next
    autosave writes the session *without* those parts, and this copy is how to get them back."""
    return keep_session_copy(root, AS_READ_PREFIX)


def keep_session_copy(root: Path, prefix: str) -> Path | None:
    """Copy ``root``'s session file, as it is on disk, to ``session/<prefix><UTC time>.json`` beside it (``_2``, ``_3`` ... when that name is
    taken), and return the copy's path (None: no file). The app never deletes such a copy. The mask PNGs need no copy: old versions are never
    deleted. Used for the copy as read (`keep_copy_as_read`), the copy before a session-parts import (`BEFORE_IMPORT_PREFIX`) and the copy before a
    session is moved to the dataset's pixel grid (`BEFORE_GRID_MOVE_PREFIX`, `session_load_task`)."""
    source = session_path(root)
    if not source.is_file():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M%S")
    target = source.with_name(f"{prefix}{stamp}.json")
    suffix = 2
    while target.exists():
        target = source.with_name(f"{prefix}{stamp}_{suffix}.json")
        suffix += 1
    write_bytes_atomic(target, source.read_bytes())
    return target


def _decode_line_order(raw: object) -> dict | None:
    """Lenient like the other optional blocks: a plot whose list is not a list of names is dropped (the module says so when it restores), the rest of the session still loads."""
    if not isinstance(raw, dict):
        if raw is not None:
            logger.warning("The session's plot_line_order block could not be read; it was left out")
        return None
    kept = {str(plot): list(names) for plot, names in raw.items() if isinstance(names, list) and all(isinstance(k, str) for k in names)}
    for plot in raw.keys() - kept.keys():
        logger.warning("The line order of the %s plot in the session file could not be read; it was left out", plot)
    return kept or None


def _decode_lbl_fit(raw: object) -> dict | None:
    """Lenient: anything but {"options": {...}} is dropped with a WARNING (the defaults are used); the fields themselves are checked by `LblFitModule.restore_state`."""
    if isinstance(raw, dict) and isinstance(raw.get("options"), dict):
        return {"options": dict(raw["options"])}
    if raw is not None:
        logger.warning("The session's lbl_fit block could not be read; the LbL fit uses its default options")
    return None


def _decode_spectral_block(raw: object) -> dict | None:
    """Lenient like the RI block: anything but a dict with a file name or a camera response is dropped (the rest of the session still loads)."""
    if isinstance(raw, dict) and ((isinstance(raw.get("file"), str) and raw["file"]) or isinstance(raw.get("camera_response"), dict)):
        return dict(raw)
    if raw is not None:
        logger.warning("The session's spectral_correction block could not be read; it was left out")
    return None


def _decode_ri_table(raw: object) -> RiTable | None:
    """Lenient like the "plan" block: an unreadable RI block is dropped with a WARNING (the rest of the session still loads), and the
    app then offers RIs.txt from the dataset folder again (`ExperimentPlanModule.check_ri_file`)."""
    try:
        return RiTable.from_payload(raw)
    except (KeyError, TypeError, ValueError):
        logger.warning("The session's refractive_index block could not be read; it was left out", exc_info=True)
        return None
