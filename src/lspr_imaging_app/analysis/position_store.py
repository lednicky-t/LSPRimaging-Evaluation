"""The position result file ``analysis/position.h5`` of a session (schema ``lspri_position`` 1.0, 2026-12-05). No Qt. Layout: `docs/format_versioning.md`.

It holds the last **quick** check and the last **full** check side by side (groups ``quick`` and ``full``), so a quick look never throws away a long
full run. Saving one rewrites the file through a temporary one and keeps the other. It is a derived result: nothing reads it to change a number yet,
and raw data is never touched. A file this version cannot read is set aside as ``position.previous.h5``, never overwritten.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import h5py
import numpy as np

from ..image_tools.geometry.model import GeometrySettings
from ..image_tools.geometry.transform import spatial_transform_is_identity
from ..image_tools.position import engine
from ..version import APP_NAME, APP_VERSION

logger = logging.getLogger(__name__)

FILE_NAME = "position.h5"
BACKUP_NAME = "position.previous.h5"
SCHEMA_NAME = "lspri_position"
SCHEMA_VERSION = "1.0"
SCHEMA_MAJOR, SCHEMA_MINOR = 1, 0
FORMAT_NAME = "lspri_position_hdf5"
FORMAT_VERSION = 1
QUICK, FULL = "quick", "full"
DEPTHS = (QUICK, FULL)
FLAG_BITS = (engine.NOT_MEASURED, engine.DISAGREE, engine.BLURRED, engine.POOR_MATCH)  # bit k of ``flags``; only ever append


class PositionFileError(Exception):
    """The file is not a position file this version can read."""


@dataclass(frozen=True)
class PositionResult:
    depth: str  # QUICK or FULL
    run: engine.PositionRun
    geometry: str  # `geometry_key` of the settings the planes were measured with
    created_at_utc: str
    algorithm_version: int = engine.ALGORITHM_VERSION
    params_json: str = ""


def geometry_key(settings: GeometrySettings) -> str:
    """What decides the processed image the shifts are coordinates in."""
    if spatial_transform_is_identity(settings):
        return "identity"
    crop = settings.crop
    cropped = bool(crop.enabled and crop.width > 0 and crop.height > 0)
    return json.dumps({
        "rotation_deg": float(settings.rotation_angle_deg), "flip_horizontal": bool(settings.flip_horizontal),
        "flip_vertical": bool(settings.flip_vertical), "crop": [int(crop.x), int(crop.y), int(crop.width), int(crop.height)] if cropped else None,
    }, sort_keys=True)


def new_result(depth: str, run: engine.PositionRun, geometry: GeometrySettings, params: engine.PositionParams = engine.DEFAULTS) -> PositionResult:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return PositionResult(depth, run, geometry_key(geometry), now, engine.ALGORITHM_VERSION, json.dumps(asdict(params), sort_keys=True))


def _write_group(group: h5py.Group, result: PositionResult) -> None:
    run = result.run
    records = run.records
    n, t = len(records), len(run.tiles)
    group.attrs.update({
        "reference_cube": run.reference_cube, "image_height": run.shape[0], "image_width": run.shape[1], "geometry": result.geometry,
        "created_at_utc": result.created_at_utc, "algorithm_version": result.algorithm_version, "params": result.params_json,
        "flag_names": json.dumps(list(FLAG_BITS)),
    })
    group.create_dataset("tiles", data=np.array([(tile.x, tile.y, tile.size) for tile in run.tiles], dtype=np.int32).reshape(t, 3))
    positions = [r.position for r in records]

    def column(name: str, values, dtype, shape: tuple) -> None:
        group.create_dataset(name, data=np.array(values, dtype=dtype).reshape(shape), compression="gzip", compression_opts=1, shuffle=True)

    column("cube_index", [r.cube_index for r in records], np.int32, (n,))
    column("wavelength_nm", [r.wavelength_nm for r in records], np.float64, (n,))
    column("shift_px", [m.shift for m in positions], np.float64, (n, 2))
    column("angle_rad", [m.angle_rad for m in positions], np.float64, (n,))
    column("matrix", [m.matrix for m in positions], np.float64, (n, 2, 3))
    column("scale", [m.scale for m in positions], np.float64, (n,))
    column("spread_px", [m.spread_px for m in positions], np.float64, (n,))
    column("correlation", [m.correlation for m in positions], np.float64, (n,))
    column("sharpness", [m.sharpness for m in positions], np.float64, (n,))
    column("n_used", [m.n_used for m in positions], np.int16, (n,))
    column("searched", [m.searched for m in positions], np.uint8, (n,))
    column("flags", [sum(1 << FLAG_BITS.index(f) for f in m.flags) for m in positions], np.uint8, (n,))
    column("tile_shift_px", [m.tile_shifts for m in positions], np.float32, (n, t, 2))
    column("tile_used", [m.tile_used for m in positions], np.uint8, (n, t))


def _read_group(group: h5py.Group, depth: str) -> PositionResult:
    tiles = tuple(engine.Tile(int(x), int(y), int(size)) for x, y, size in group["tiles"][()])
    names = json.loads(group.attrs["flag_names"])
    data = {name: group[name][()] for name in group if name != "tiles"}
    records = []
    for i in range(len(data["cube_index"])):
        flags = tuple(names[k] for k in range(len(names)) if int(data["flags"][i]) >> k & 1)
        position = engine.FramePosition(
            (float(data["shift_px"][i, 0]), float(data["shift_px"][i, 1])), float(data["angle_rad"][i]), float(data["scale"][i]), len(tiles),
            int(data["n_used"][i]), float(data["spread_px"][i]), float(data["correlation"][i]), float(data["sharpness"][i]),
            bool(data["searched"][i]), np.asarray(data["tile_shift_px"][i], dtype=np.float64), np.asarray(data["tile_used"][i], dtype=bool),
            np.asarray(data["matrix"][i], dtype=np.float64), flags,
        )
        records.append(engine.PositionRecord(int(data["cube_index"][i]), float(data["wavelength_nm"][i]), position))
    run = engine.PositionRun(int(group.attrs["reference_cube"]), tiles, tuple(records),
                           (int(group.attrs["image_height"]), int(group.attrs["image_width"])))
    return PositionResult(depth, run, str(group.attrs["geometry"]), str(group.attrs["created_at_utc"]), int(group.attrs["algorithm_version"]),
                        str(group.attrs["params"]))


def read_results(path: Path) -> dict[str, PositionResult]:
    """``depth -> result`` of every check the file holds; empty when there is no file. Raises `PositionFileError`."""
    path = Path(path)
    if not path.exists():
        return {}
    try:
        with h5py.File(path, "r") as f:
            if f.attrs.get("schema_name") != SCHEMA_NAME or int(f.attrs.get("schema_major", -1)) != SCHEMA_MAJOR:
                raise PositionFileError(f"{path.name} is not a position file this version reads ({SCHEMA_NAME} {SCHEMA_MAJOR}.x)")
            return {depth: _read_group(f[depth], depth) for depth in DEPTHS if depth in f}
    except (OSError, KeyError, ValueError) as exc:
        raise PositionFileError(f"cannot read {path}: {exc}") from exc


def save_result(path: Path, result: PositionResult, *, dataset_label: str = "") -> None:
    """Store ``result`` as the file's check of its depth, keeping the other depth. Atomic: the old file stays until the new one is complete."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        results = read_results(path)
    except PositionFileError as exc:
        backup = path.with_name(BACKUP_NAME)
        logger.warning("%s; the file is kept as %s", exc, backup.name)
        os.replace(path, backup)
        results = {}
    results[result.depth] = result
    tmp = path.with_name(path.name + ".tmp")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with h5py.File(tmp, "w") as f:
        f.attrs.update({
            "schema_name": SCHEMA_NAME, "schema_version": SCHEMA_VERSION, "schema_major": SCHEMA_MAJOR, "schema_minor": SCHEMA_MINOR,
            "format_name": FORMAT_NAME, "format_version": FORMAT_VERSION, "app_name": APP_NAME, "app_version": APP_VERSION,
            "created_by": f"{APP_NAME} position check", "created_at_utc": now, "started_at_utc": result.created_at_utc, "dataset": dataset_label,
        })
        for depth, stored in results.items():
            _write_group(f.create_group(depth), stored)
    os.replace(tmp, path)
