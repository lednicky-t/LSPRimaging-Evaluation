"""Writes a dataset as an OME-Zarr v3 export (`export_ome_zarr_dataset`): sharded, written by worker processes, renamed into place
only when complete. What the export would look like before it is written (shape, folder name, summary): `ome_zarr_export_summary.py`.
Loading an export back: `dataset/io.py` `load_ome_zarr_dataset`.
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait

import numpy as np

from lspr_core import software_stamp
from lspr_core.perf import get_runtime, lower_process_priority
from lspr_imaging_app.parent_watch import parent_info, start_parent_watch

from lspr_imaging_app.domain.exclusions import ImageExclusionRule, is_excluded
from lspr_imaging_app.io.evaluation_results_csv import (
    find_evaluation_results_csv,
)
from lspr_imaging_app.io.legacy_metadata import find_legacy_metadata_files
from lspr_imaging_app.io.pump_plan import find_pump_plan_csv
from lspr_imaging_app.storage.workspace import (
    build_acquisition_metadata_payload,
    save_acquisition_metadata_sidecar,
)
from lspr_imaging_app.image_tools.geometry.model import GeometrySettings
from lspr_imaging_app.image_tools.geometry.transform import (
    _combined_export_transform,
    _outside_source_mask,
    _rotation_active,
    apply_spatial_mask,
)

from lspr_imaging_app.applog.events import log_event
from ..export_stats import ExportStats
from ..pixel_grid import measured_region
from . import export_destination
from .model import ImageDataset, ImageRecord, compact_dataset_image_timings, rehydrated_acquisition_metadata
from .ome_metadata import (
    build_axes,
    build_omero_channels,
    build_scale,
    PLANE_TIMES_ARRAY,
    display_window,
    plane_times_s,
    valid_pixel_size,
)
from ..version import APP_VERSION
from ..plane_reader import (
    OME_ZARR_ARRAY_DIRNAME,
    OME_ZARR_LSPR_KEY,
    VALID_MASK_ARRAY,
    _ome_zarr_root,
    _ome_zarr_valid_mask_cached,
    _require_ome_zarr_support,
)
from .io import (
    OME_ZARR_ACQUISITION_METADATA_KEY,
    _load_image_array_native,
    acquisition_metadata_sidecar_path,
    dataset_record_map,
    experimental_data_dir,
    find_native_imaging_measurement_file,
    load_image_shape,
)
from .ome_zarr_export_summary import probe_ome_zarr_export_shape

_LOGGER = logging.getLogger("lspr_imaging_app.workflow")  # the same logger as dataset/io.py: the export's records keep their name

# Memory one export worker process needs, for `lspr_core.perf`'s worker limit (free memory / this = most workers): the interpreter
# with numpy, numcodecs and the TIFF decoder loaded, plus _EXPORT_WORKER_PLANE_BUFFERS float32 planes (decode, rotate, round,
# compress) and the shard being built. Checked against the measured resident size of real workers (docs/performance_tuning.md);
# on the safe side, because a worker that does not fit costs far more than one worker too few.
_EXPORT_WORKER_BASE_BYTES = 250 * 1024 * 1024
_EXPORT_WORKER_PLANE_BUFFERS = 6


def _format_seconds(seconds: float) -> str:
    seconds = max(float(seconds), 0.0)
    total_seconds = int(round(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours > 0:
        return f"{hours:d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def _export_worker_init(low_priority: bool, parent: tuple[int, float] | None) -> None:
    """Worker-process initializer of the export pool: the export's usual start-up (single-threaded Blosc), the parent watch (the worker ends
    itself when the application is gone; a hard kill leaves it running otherwise) and, when the user keeps background work at low priority
    (Preferences, default on), below-normal process priority so the window keeps its turn."""
    from lspr_imaging_app.io._zarr_export_worker import _worker_init

    _worker_init()
    if parent is not None:
        start_parent_watch(parent[0], parent[1])
    if low_priority:
        lower_process_priority()


def _export_executor(perf_run) -> ProcessPoolExecutor:
    """The export's process pool (a function of its own so that a test can see what it is made with)."""
    return ProcessPoolExecutor(
        max_workers=perf_run.maximum, initializer=_export_worker_init, initargs=(bool(perf_run.low_priority), parent_info()),
    )


def export_ome_zarr_dataset(
    dataset: ImageDataset,
    destination: Path,
    *,
    chunk_size_px: int = 64,
    compression_enabled: bool = True,
    shard_mode: str = "per_image",
    preprocessing: GeometrySettings | None = None,
    progress_callback: Callable[[int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    excluded_rules: list[ImageExclusionRule] | None = None,
    skip_excluded: bool = False,
    adaptive_workers_enabled: bool = True,
    adaptive_batch_mb: int = 1024,
    pixel_size_um: tuple[float, float] | None = None,
    chunk_shape: tuple[int, int] | None = None,
    frame: tuple[int, int, int, int] | None = None,
    export_stats: ExportStats | None = None,
    only_spectral_cubes: Sequence[int] | None = None,
    only_wavelengths_nm: Sequence[float] | None = None,
    replace_existing: bool = False,
) -> Path:
    """Export `dataset` to `destination` as OME-Zarr - see
    `_export_ome_zarr_dataset_to_path` for what actually writes it.

    **Always written to a temporary sibling first** (`export_destination.temp_target`) and renamed to `destination` only once it has
    fully succeeded, so a half-written export never carries the real name (audit B2 of `docs/ome_zarr_tab_audit_2026-12-17.md`;
    before, only a replacement went this way). Any failure, cancellation included, deletes the temporary folder; a killed app leaves it, and
    `export_destination.find_interrupted` finds it.

    **An existing `destination` is refused** (`FileExistsError`) unless `replace_existing` is True (the user chose Replace: the old export,
    and the sessions inside it, are deleted). The old export is never touched until the new one is complete (whole_app_bug_audit_2026-09.md
    finding 1.1).

    `export_stats`, when given, is filled in as the export runs (`dataset/export_stats.py`: images written, bytes on disk, workers);
    the caller times the whole run.

    `adaptive_workers_enabled`: True lets `lspr_core.perf` tune the number of worker processes while the export runs; False runs
    at its starting count (every core but the reserved ones). The user's Preferences (automatic / a fixed count, cores kept free,
    low priority) apply either way. `only_spectral_cubes` / `only_wavelengths_nm` (None: all) export a part: a shorter stack that keeps
    its own cube numbers and wavelengths; a value the dataset does not have is refused. `adaptive_batch_mb` is no longer used (the old tuner's window size) and is kept only so existing
    callers keep working. Neither changes the exported files.
    """
    normalized_destination = (
        destination
        if destination.suffix == ".zarr" or destination.name.endswith(".ome.zarr")
        else destination.with_suffix(".ome.zarr")
    )
    kwargs = dict(
        chunk_size_px=chunk_size_px,
        compression_enabled=compression_enabled,
        shard_mode=shard_mode,
        preprocessing=preprocessing,
        progress_callback=progress_callback,
        cancel_event=cancel_event,
        excluded_rules=excluded_rules,
        skip_excluded=skip_excluded,
        adaptive_workers_enabled=adaptive_workers_enabled,
        adaptive_batch_mb=adaptive_batch_mb,
        pixel_size_um=pixel_size_um,
        chunk_shape=chunk_shape,
        frame=frame,
        export_stats=export_stats,
        only_spectral_cubes=only_spectral_cubes,
        only_wavelengths_nm=only_wavelengths_nm,
    )
    replacing = normalized_destination.exists()
    if replacing and not replace_existing:
        raise FileExistsError(f"{normalized_destination.name} already exists in {normalized_destination.parent}.")
    write_target = export_destination.temp_target(normalized_destination)
    try:
        _export_ome_zarr_dataset_to_path(dataset, write_target, **kwargs)
    except BaseException:
        if write_target.exists():
            shutil.rmtree(write_target, ignore_errors=True)
        raise
    if not replacing:
        write_target.rename(normalized_destination)
        return normalized_destination

    # The new export fully succeeded - only now does the old one get
    # replaced. Two plain renames (old -> a fresh backup name, new -> the
    # final name) rather than one directory-replace call, since neither
    # os.rename nor os.replace can atomically overwrite an existing
    # *directory* on Windows the way they can a file. Each rename here
    # targets a name that does not yet exist, which is an ordinary, fast
    # rename on both platforms - and at every point in the sequence the old
    # export's data still exists on disk somewhere (nothing is deleted until
    # the very end), so a crash here loses nothing; at worst it leaves a
    # "<name>.replaced-tmp-XXXXXXXX" folder next to the dataset, which
    # `export_destination.find_interrupted` reports (and never offers to delete while it is the only copy).
    backup_path = export_destination.backup_target(normalized_destination)
    normalized_destination.rename(backup_path)
    try:
        write_target.rename(normalized_destination)
    except BaseException:
        backup_path.rename(normalized_destination)
        raise
    shutil.rmtree(backup_path, ignore_errors=True)
    return normalized_destination


def _export_ome_zarr_dataset_to_path(
    dataset: ImageDataset,
    destination: Path,
    *,
    chunk_size_px: int = 64,
    compression_enabled: bool = True,
    shard_mode: str = "per_image",
    preprocessing: GeometrySettings | None = None,
    progress_callback: Callable[[int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
    excluded_rules: list[ImageExclusionRule] | None = None,
    skip_excluded: bool = False,
    adaptive_workers_enabled: bool = True,
    adaptive_batch_mb: int = 1024,
    pixel_size_um: tuple[float, float] | None = None,
    chunk_shape: tuple[int, int] | None = None,
    frame: tuple[int, int, int, int] | None = None,
    export_stats: ExportStats | None = None,
    only_spectral_cubes: Sequence[int] | None = None,
    only_wavelengths_nm: Sequence[float] | None = None,
) -> Path:
    """Export `dataset` (a TIFF stack or another OME-Zarr dataset) as a new
    OME-Zarr v3 dataset at `destination`, using zarr's sharding codec (Zarr
    core protocol v3.0: https://zarr-specs.readthedocs.io/en/latest/v3/codecs/sharding-indexed/index.html)
    so many small logical chunks (`chunk_size_px` x `chunk_size_px`, what
    readers see) are physically grouped into one shard file per plane
    (`shard_mode="per_image"`) or one shard file per spectral cube covering
    all its wavelengths (`shard_mode="per_spectral_cube"`) -- far fewer
    files on disk, and readers can still fetch just the chunks they need.

    The actual shard bytes are written directly by worker processes
    (`ProcessPoolExecutor`) using `numcodecs`' Blosc compressor and a
    hand-built CRC32C-checksummed index, bypassing zarr's own async
    write API entirely -- ~119 MB/s at a 64px chunk size in benchmarking,
    vs. ~21 MB/s writing through zarr's API at the same chunk size, because
    zarr dispatches every chunk's compression and write as its own
    `asyncio.to_thread` call. Written this way, the shards are still fully
    standard zarr v3 sharded arrays: any zarr-v3-compliant reader (including
    zarr's own generic array API) can read them back with no special
    knowledge of how they were produced -- `_fast_read_zarr_plane` is purely
    a *read-side* speed optimization for this app's own loading path, not a
    requirement for the file format to be valid.

    When `preprocessing.image_tools_enabled` is set, rotation/flip/crop (and
    physical pixel-size calibration, meaningful only in that same processed
    coordinate space) are baked into the exported pixel data rather than
    left for a reader to apply -- see `docs/image_tools_coordinate_spaces.md`.

    `chunk_shape` (height, width) overrides the square `chunk_size_px` (rectangular chunks). `frame` (x0, y0, width,
    height), in the exported image's own space (after image tools), is the window that is stored: a negative x0/y0
    pads the left/top with the fill value (lossless; moves the chunk grid onto the ROIs), a window inside the image
    trims it (lossy). See `dataset/chunk_plan.export_frame`. The origin is written as an OME-NGFF `translation`
    (after `scale`, so in um when calibrated), and as `lspr.export_frame` with the stored pixels that have a source
    pixel behind them (`valid_region`).

    Four stages: `_plan_export` (what is stored and how it is laid out), `_create_array` (the empty zarr array),
    `_write_shards` (the worker processes write every shard), `_write_metadata` (OME-NGFF and `lspr` attributes);
    then the experimental-data files are copied along.
    """
    zarr, _, _, write_multiscales_metadata = _require_ome_zarr_support()
    try:
        from zarr.codecs import BloscCodec
        from zarr.storage import LocalStore
    except ImportError as exc:
        raise ImportError("OME-Zarr export requires zarr 3.x (zarr.codecs.BloscCodec).") from exc
    destination = destination if destination.suffix == ".zarr" or destination.name.endswith(".ome.zarr") else destination.with_suffix(".ome.zarr")
    plan = _plan_export(
        dataset, preprocessing, chunk_size_px=chunk_size_px, chunk_shape=chunk_shape, shard_mode=shard_mode, frame=frame,
        only_spectral_cubes=only_spectral_cubes, only_wavelengths_nm=only_wavelengths_nm,
    )
    destination.mkdir(parents=True, exist_ok=True)
    group = zarr.open_group(store=LocalStore(str(destination)), mode="w", zarr_format=3)
    _create_array(group, plan, BloscCodec(cname="lz4", clevel=1, shuffle="bitshuffle") if compression_enabled else None)
    off_step_planes = _write_shards(
        plan, destination,
        compression_enabled=compression_enabled,
        excluded=(excluded_rules or []) if skip_excluded else None,
        progress_callback=progress_callback,
        cancel_event=cancel_event,
        adaptive_workers_enabled=adaptive_workers_enabled,
        export_stats=export_stats,
    )
    _write_metadata(
        group, write_multiscales_metadata, dataset, plan,
        pixel_size_um=pixel_size_um, frame=frame, shard_mode=shard_mode, compression_enabled=compression_enabled,
        off_step_planes=off_step_planes,
    )
    _export_experimental_data(dataset, destination)
    return destination


@dataclass(frozen=True)
class _ExportPlan:
    """Everything decided before a pixel is written: what is stored, and how it is laid out on disk (`_plan_export`)."""

    records: list[ImageRecord]  # the planes exported, sorted by (cube, wavelength)
    record_map: dict[tuple[int, float], ImageRecord]  # every plane of the dataset, by (cube, wavelength)
    spectral_cubes: list  # the cube numbers stored, in order
    wavelengths: list  # the wavelengths stored (nm), in order
    preprocessing: GeometrySettings | None  # as the caller passed it
    apply_image_tools: bool  # rotation / flip / crop baked into the pixels
    source_height: int  # the exported image's size before the frame (after image tools)
    source_width: int
    target_dtype: np.dtype
    frame_x0: int  # the stored window, in that image's space
    frame_y0: int
    width: int
    height: int
    valid_mask: np.ndarray | None  # stored pixels that have a source pixel behind them (None: all)
    value_step: int  # rotated integers are rounded onto this step (1: nothing rounded)
    chunk_h: int  # the logical (inner) chunk, what readers see
    chunk_w: int
    shard_h: int  # the shard's plane size: whole inner chunks
    shard_w: int
    n_cy: int  # inner chunks per plane, down and across
    n_cx: int
    per_spectral_cube: bool  # one shard per cube (all its wavelengths) instead of one per plane

    @property
    def n_wl(self) -> int:
        return len(self.wavelengths)

    @property
    def shard_shape(self) -> tuple[int, int, int, int]:
        return (1, self.n_wl, self.shard_h, self.shard_w) if self.per_spectral_cube else (1, 1, self.shard_h, self.shard_w)

    @property
    def inner_chunks_per_shard(self) -> int:
        return (self.n_wl if self.per_spectral_cube else 1) * self.n_cy * self.n_cx

    @property
    def is_integer(self) -> bool:
        return bool(np.issubdtype(self.target_dtype, np.integer))


def _plan_export(
    dataset: ImageDataset,
    preprocessing: GeometrySettings | None,
    *,
    chunk_size_px: int,
    chunk_shape: tuple[int, int] | None,
    shard_mode: str,
    frame: tuple[int, int, int, int] | None,
    only_spectral_cubes: Sequence[int] | None,
    only_wavelengths_nm: Sequence[float] | None,
) -> _ExportPlan:
    """Decide what is stored and how it is laid out; reads the first plane (for the valid mask and the value step), writes nothing.
    Raises ``ValueError`` for an export that cannot be made (no images, an empty range, a frame off the image)."""
    records = sorted(dataset.records, key=lambda record: (int(record.key.spectral_cube_index), float(record.key.wavelength_nm)))
    if not records:
        raise ValueError("No images are available for OME-Zarr export.")

    # Image tools (rotation/flip/crop) are baked into the exported pixels only when
    # they are "applied/linked" in the GUI. Calibration (um/px) is only meaningful
    # in that same processed coordinate space, so it rides along with the same flag.
    apply_image_tools = preprocessing is not None and bool(getattr(preprocessing, "image_tools_enabled", False))
    source_height, source_width, target_dtype = probe_ome_zarr_export_shape(dataset, preprocessing)
    # A part of the dataset (the cube / wavelength range): a shorter stack that keeps its own cube numbers and wavelengths.
    spectral_cubes = _only(dataset.spectral_cube_indices, only_spectral_cubes, "cube")
    wavelengths = _only(dataset.wavelengths_nm, only_wavelengths_nm, "wavelength")
    if only_spectral_cubes is not None or only_wavelengths_nm is not None:
        cube_set, wavelength_set = set(spectral_cubes), set(wavelengths)
        records = [r for r in records if r.key.spectral_cube_index in cube_set and r.key.wavelength_nm in wavelength_set]
        if not records:
            raise ValueError("No images lie in the chosen cube and wavelength range.")
    record_map = dataset_record_map(dataset)

    frame_x0, frame_y0, width, height = (0, 0, source_width, source_height) if frame is None else (int(v) for v in frame)
    if width <= 0 or height <= 0:
        raise ValueError(f"Export frame must have a positive size, got {width} x {height} px.")
    if not (frame_x0 < source_width and frame_y0 < source_height and frame_x0 + width > 0 and frame_y0 + height > 0):
        raise ValueError("Export frame does not overlap the image.")
    valid_mask = _export_valid_mask(
        dataset, str(records[0].path), preprocessing if apply_image_tools else None,
        (frame_x0, frame_y0, width, height), target_dtype,
    )
    # Rotated integer values are rounded onto the camera's value step (16 for 12-bit data in 16-bit files;
    # maintainer decision, see `_zarr_export_worker._to_stored`). Detected on the first plane; every plane
    # is checked against it in the worker. Flip and crop alone copy values, so nothing is rounded then.
    from lspr_imaging_app.io._zarr_export_worker import value_step as _detect_value_step

    rounds_values = apply_image_tools and _rotation_active(preprocessing) and np.issubdtype(target_dtype, np.integer)
    value_step = _detect_value_step(_load_image_array_native(str(records[0].path))) if rounds_values else 1

    # Inner chunk (logical, what readers see).
    if chunk_shape is not None:
        ich, icw = max(int(chunk_shape[0]), 4), max(int(chunk_shape[1]), 4)
    else:
        ich = icw = max(int(chunk_size_px), 4)
    # Shard dimensions must be exact multiples of inner chunk.
    sh = ((height + ich - 1) // ich) * ich
    sw = ((width + icw - 1) // icw) * icw
    return _ExportPlan(
        records=records, record_map=record_map, spectral_cubes=spectral_cubes, wavelengths=wavelengths,
        preprocessing=preprocessing, apply_image_tools=apply_image_tools,
        source_height=source_height, source_width=source_width, target_dtype=target_dtype,
        frame_x0=frame_x0, frame_y0=frame_y0, width=width, height=height,
        valid_mask=valid_mask, value_step=value_step,
        chunk_h=ich, chunk_w=icw, shard_h=sh, shard_w=sw, n_cy=sh // ich, n_cx=sw // icw,
        # per_image: one shard = one wavelength x spectral cube -> shard (1, 1, sh, sw);
        # per_spectral_cube: one shard = all wavelengths of one spectral cube -> shard (1, n_wl, sh, sw)
        per_spectral_cube=shard_mode == "per_spectral_cube",
    )


def _create_array(group, plan: _ExportPlan, compressor) -> None:
    """The empty array (declared shape, chunks, shards, codec); the shards themselves are written by `_write_shards`."""
    group.create_array(
        OME_ZARR_ARRAY_DIRNAME,
        shape=(len(plan.spectral_cubes), plan.n_wl, plan.height, plan.width),
        chunks=(1, 1, plan.chunk_h, plan.chunk_w),  # logical inner chunk - what readers see
        shards=plan.shard_shape,  # physical shard on disk
        dtype=plan.target_dtype,
        fill_value=0 if plan.is_integer else np.nan,
        compressors=compressor,
    )


def _shard_jobs(plan: _ExportPlan, shard_base_dir: Path, *, compression_enabled: bool, excluded: list[ImageExclusionRule] | None):
    """``(number of jobs, an iterator of one `ShardWriteSpec` per shard)``, made lazily as the pool asks for them. ``excluded``:
    the rules whose planes are left out (stored as fill), or None to export every plane."""
    from lspr_imaging_app.io._zarr_export_worker import ShardWriteSpec

    fill_value = float(0 if plan.is_integer else float("nan"))
    compression_cname = "lz4" if compression_enabled else None

    def plane_excluded(fi: int, wn: float) -> bool:
        return excluded is not None and is_excluded(excluded, fi, wn)

    def spec(record_paths: list[str], shard_path: Path) -> ShardWriteSpec:
        """One shard's job; everything but the planes it reads and the file it writes is the same for every shard."""
        return ShardWriteSpec(
            record_paths=record_paths,
            shard_path=str(shard_path),
            inner_chunk_h=plan.chunk_h, inner_chunk_w=plan.chunk_w,
            image_height=plan.height, image_width=plan.width,
            shard_h=plan.shard_h, shard_w=plan.shard_w, n_cy=plan.n_cy, n_cx=plan.n_cx,
            n_inner=plan.inner_chunks_per_shard,
            dtype_str=plan.target_dtype.str,
            fill_value=fill_value, compression_cname=compression_cname,
            apply_image_tools=plan.apply_image_tools,
            preprocessing=plan.preprocessing if plan.apply_image_tools else None,
            frame_x0=plan.frame_x0, frame_y0=plan.frame_y0,
            value_step=plan.value_step,
        )

    def path_of(fi: int, wn: float) -> str:
        record = plan.record_map.get((int(fi), float(wn)))
        return str(record.path) if record is not None and not plane_excluded(fi, wn) else ""

    if plan.per_spectral_cube:
        jobs = (
            spec([path_of(fi, wn) for wn in plan.wavelengths], shard_base_dir / str(fp) / "0" / "0" / "0")
            for fp, fi in enumerate(plan.spectral_cubes)
        )
        return len(plan.spectral_cubes), jobs
    jobs = (
        spec([path_of(fi, wn)], shard_base_dir / str(fp) / str(wp) / "0" / "0")
        for fp, fi in enumerate(plan.spectral_cubes)
        for wp, wn in enumerate(plan.wavelengths)
    )
    return len(plan.spectral_cubes) * plan.n_wl, jobs


def _write_shards(
    plan: _ExportPlan,
    destination: Path,
    *,
    compression_enabled: bool,
    excluded: list[ImageExclusionRule] | None,
    progress_callback: Callable[[int, str], None] | None,
    cancel_event: threading.Event | None,
    adaptive_workers_enabled: bool,
    export_stats: ExportStats | None,
) -> int:
    """Every shard written by the worker processes; returns how many planes had values off the camera step (rounded to whole
    counts instead). Raises ``RuntimeError`` when cancelled.

    How many workers run at once is decided by `lspr_core.perf`: the limits come from the machine (cores minus the ones kept
    free for the window, free memory, one worker per task at most); the tuner measures planes per second while the export runs
    and settles on the cheapest count within noise of the best. The pool is created ONCE at the largest size and the number of
    tasks in flight is the worker count: a ProcessPoolExecutor starts a process only when a task has no idle one to take it, so
    raising the count starts processes (once) and lowering it just stops submitting. Only scheduling changes: every shard is
    written by one task, independently, so the files are identical at any count. Each worker is its own interpreter (own GIL),
    so the window stays responsive at any count."""
    from lspr_imaging_app.io._zarr_export_worker import write_shard

    n_tasks, jobs = _shard_jobs(plan, destination / OME_ZARR_ARRAY_DIRNAME / "c", compression_enabled=compression_enabled, excluded=excluded)
    total_planes = max(int(len(plan.spectral_cubes) * plan.n_wl), 1)
    total_units = max(total_planes * plan.n_cy * plan.n_cx, 1)
    completed_units = 0
    last_percent = -1
    started_at = time.perf_counter()

    def report_progress(force: bool = False) -> None:
        nonlocal last_percent
        if progress_callback is None:
            return
        percent = int(round((completed_units / total_units) * 100.0))
        if not force and percent == last_percent:
            return
        last_percent = percent
        elapsed = max(time.perf_counter() - started_at, 1e-6)
        eta_text = "ETA: --:--"
        if 0 < completed_units < total_units:
            remaining = max(total_units - completed_units, 0)
            eta_text = f"ETA: {_format_seconds(elapsed / completed_units * remaining)}"
        progress_callback(percent, f"Exporting {completed_units}/{total_units} tiles | {eta_text}")

    plane_bytes_f32 = max(int(plan.source_height) * int(plan.source_width), int(plan.height) * int(plan.width)) * 4
    shard_bytes = (plan.n_wl if plan.per_spectral_cube else 1) * int(plan.height) * int(plan.width) * int(plan.target_dtype.itemsize)
    perf_run = get_runtime().begin(
        "export.ome_zarr",
        total_units=total_planes,
        per_worker_bytes=_EXPORT_WORKER_BASE_BYTES + _EXPORT_WORKER_PLANE_BUFFERS * plane_bytes_f32 + shard_bytes,
        max_useful=n_tasks,
        destination=destination,
        allow_tuning=adaptive_workers_enabled,
        on_change=lambda old, new, why: _LOGGER.debug("OME-Zarr export: %d -> %d workers (%s)", old, new, why),
    )
    pending: dict = {}
    planes_written = 0
    shard_bytes_written = 0
    off_step_planes = 0

    report_progress(force=True)
    executor = _export_executor(perf_run)

    def submit_next() -> bool:
        spec = next(jobs, None)
        if spec is None:
            return False
        future = executor.submit(write_shard, spec)
        pending[future] = sum(1 for record_path in spec.record_paths if record_path)  # images this task writes
        return True

    def fill_pipeline() -> None:
        """Keep exactly `perf_run.workers` tasks in flight (fewer only when the work is running out)."""
        while len(pending) < perf_run.workers and submit_next():
            pass

    try:
        fill_pipeline()
        while pending:
            if cancel_event is not None and cancel_event.is_set():
                # Drop the queued shards and wait for the running ones (one shard each, short) in this same call: after a
                # `shutdown(wait=False)` the pool forgets its manager thread, so the `shutdown(wait=True)` below could no longer wait, and the
                # export returned while workers still wrote into the temporary folder that is deleted next.
                executor.shutdown(wait=True, cancel_futures=True)
                raise RuntimeError("OME-Zarr export cancelled.")
            done, _ = wait(list(pending.keys()), return_when=FIRST_COMPLETED)
            for future in done:
                images = pending.pop(future, 0)
                planes_written += images
                result = future.result()
                shard_bytes_written += int(result.bytes_written)
                if export_stats is not None:
                    # As results arrive, not only at the end: a cancelled export keeps its numbers (the log's `dataset.export_stages`).
                    export_stats.planes, export_stats.bytes_written = planes_written, shard_bytes_written
                    export_stats.add_stage_seconds(
                        result.read_s, result.compress_s, getattr(result, "mkdir_s", 0.0), result.write_s
                    )
                completed_units = min(total_units, completed_units + result.n_inner)
                off_step_planes += int(getattr(result, "off_step_planes", 0))
                report_progress()
                perf_run.unit_done(max(images, 1))
            fill_pipeline()
    finally:
        executor.shutdown(wait=True)
        perf_run.close()  # a cancelled or failed export gives its share of the cores back (a finished one is reported just below)
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("OME-Zarr export cancelled.")
    tuning = perf_run.finish()  # remembers the count this run settled on (automatic mode only)
    log_event(_LOGGER, "perf.run", logging.INFO, **tuning.as_fields())
    if export_stats is not None:
        export_stats.planes = planes_written
        export_stats.bytes_written = shard_bytes_written
        export_stats.stored_plane_bytes = int(plan.height) * int(plan.width) * int(plan.target_dtype.itemsize)
        export_stats.workers = tuning.workers
        export_stats.worker_mode = tuning.mode
    if off_step_planes:
        _LOGGER.warning(
            "OME-Zarr export: %d plane(s) had values off the camera step %d and were rounded to whole counts instead",
            off_step_planes, plan.value_step,
        )
    return off_step_planes


def _write_metadata(
    group,
    write_multiscales_metadata,
    dataset: ImageDataset,
    plan: _ExportPlan,
    *,
    pixel_size_um: tuple[float, float] | None,
    frame: tuple[int, int, int, int] | None,
    shard_mode: str,
    compression_enabled: bool,
    off_step_planes: int,
) -> None:
    """The OME-NGFF metadata (multiscales, omero channels), the `lspr` attributes, the valid-pixel mask and plane-time arrays,
    and the acquisition metadata."""
    # Physical pixel size (um/px, x then y) for the y/x axes. `pixel_size_um` is
    # the calibration passed by the caller and is valid for the raw pixels
    # (rotation/flip/crop never change the scale). The older rule - read it
    # from `preprocessing` only when image tools were baked in - stays as a
    # fallback for callers that still pass settings.
    pixel_size = _export_pixel_size(pixel_size_um, plan.apply_image_tools, plan.preprocessing)

    scale = build_scale(pixel_size)
    transforms: list[dict] = [{"type": "scale", "scale": scale}]
    if (plan.frame_x0, plan.frame_y0) != (0, 0):
        # NGFF applies the translation after the scale, so it is in physical units: stored pixel (0, 0) sits at
        # source pixel (frame_x0, frame_y0) of the exported (image-tools) space.
        transforms.append({"type": "translation", "translation": [0.0, 0.0, plan.frame_y0 * scale[2], plan.frame_x0 * scale[3]]})
    write_multiscales_metadata(
        group,
        datasets=[{"path": OME_ZARR_ARRAY_DIRNAME, "coordinateTransformations": transforms}],
        axes=build_axes(pixel_size),
        name="LSPR image stack",
    )
    _write_omero_channels(group, plan.record_map, plan.spectral_cubes, plan.wavelengths, plan.target_dtype)
    lspr_attrs: dict = {
        "spectral_cube_indices": [int(value) for value in plan.spectral_cubes],
        "wavelengths_nm": [float(value) for value in plan.wavelengths],
        "source_folder": str(dataset.folder),
        # `chunk_size_px` stays for square chunks; 0 for rectangular ones, which makes readers that only know a
        # square size (the stable app's fast reader) fall back to the standard zarr reader instead of misreading.
        "chunk_size_px": int(plan.chunk_h) if plan.chunk_h == plan.chunk_w else 0,
        "chunk_shape_px": [int(plan.chunk_h), int(plan.chunk_w)],
        "shard_mode": shard_mode,
        "compression": "lz4+bitshuffle" if compression_enabled else "none",
        "dtype": str(plan.target_dtype),
        "image_tools_applied": bool(plan.apply_image_tools),
    }
    if plan.valid_mask is not None:
        mask_array = group.create_array(VALID_MASK_ARRAY, shape=plan.valid_mask.shape, dtype=np.uint8, fill_value=0)
        mask_array[:] = plan.valid_mask
        lspr_attrs["valid_mask"] = {
            "array": VALID_MASK_ARRAY,
            "applies_to": "every plane",
            "measured": 1,
            "no_source_pixel": 0,
            "stored_value_without_source": 0,
        }
    if plan.apply_image_tools and plan.preprocessing is not None:
        lspr_attrs["image_tools"] = _image_tools_attrs(plan.preprocessing, plan.value_step, off_step_planes)
    if frame is not None:
        lspr_attrs["export_frame"] = _export_frame_attrs(
            plan.frame_x0, plan.frame_y0, plan.width, plan.height, plan.source_width, plan.source_height
        )
    plane_times = _write_plane_times(group, dataset, plan.spectral_cubes, plan.wavelengths)
    if plane_times is not None:
        lspr_attrs["plane_times"] = {
            "array": PLANE_TIMES_ARRAY,
            "unit": "second",
            "axes": ["cube_index", "wavelength"],
            "origin_unix_ms": plane_times,
            "missing": "NaN",
        }
    if pixel_size is not None:
        lspr_attrs["pixel_size_um"] = {"x": pixel_size[0], "y": pixel_size[1]}
    # How to cite the software that wrote this export (informational; no reader interprets it): lspr_core.citation.
    lspr_attrs["software"] = software_stamp("LSPRimaging Evaluation", APP_VERSION)
    group.attrs[OME_ZARR_LSPR_KEY] = lspr_attrs

    # Mirror any loaded acquisition metadata (camera/illumination settings, per-image timing, comment events - see
    # `Dataset > Metadata`) into the export, in the same payload shape as the standalone sidecar file
    # (`storage/workspace.py`'s `build_acquisition_metadata_payload`), so `load_ome_zarr_dataset` can restore it on a later
    # re-import without the original files nearby. `rehydrated_...`, not `dataset.acquisition_metadata`: the live object has
    # its per-image timings moved out into `compact_image_timings` (and `_write_plane_times` above forces that), so the live
    # one would be saved without times.
    metadata = rehydrated_acquisition_metadata(dataset)
    if metadata is not None:
        group.attrs[OME_ZARR_ACQUISITION_METADATA_KEY] = build_acquisition_metadata_payload(metadata)


def _only(values: Sequence, chosen: Sequence | None, what: str) -> list:
    """`values` (a dataset axis) cut to `chosen` (None: all), in the axis's own order."""
    if chosen is None:
        return list(values)
    wanted = set(chosen)
    unknown = wanted - set(values)
    if unknown:
        raise ValueError(f"Not in the dataset: {what} {sorted(unknown)[:5]}")
    kept = [value for value in values if value in wanted]
    if not kept:
        raise ValueError(f"The export has no {what} left.")
    return kept


def _export_pixel_size(
    pixel_size_um: tuple[float, float] | None, apply_image_tools: bool, preprocessing: GeometrySettings | None
) -> tuple[float, float] | None:
    """Physical pixel size (um/px, x then y) for the exported y/x axes, or None.

    `pixel_size_um` is the calibration passed by the caller and is valid for the raw pixels (rotation/flip/crop never
    change the scale). The older rule, reading it from `preprocessing` only when image tools were baked in, stays as a
    fallback for callers that still pass settings."""
    if pixel_size_um is not None:
        return valid_pixel_size(*pixel_size_um)
    if apply_image_tools and preprocessing is not None and bool(getattr(preprocessing, "calibration_enabled", False)):
        return valid_pixel_size(float(preprocessing.microns_per_pixel_x), float(preprocessing.microns_per_pixel_y))
    return None


def _image_tools_attrs(preprocessing: GeometrySettings, value_step: int, off_step_planes: int) -> dict:
    """The `lspr.image_tools` record of an export whose pixels had rotation / flip / crop baked in."""
    crop = preprocessing.crop
    return {
        # Rotation resamples the raw pixels (Lanczos4, `geometry/transform.py` `_cv2_affine`); flip and crop do not.
        "interpolation": "lanczos4" if _rotation_active(preprocessing) else "none",
        # Rotated values rounded onto this step (the camera's; 1 = whole counts). Planes whose source was not on
        # it were rounded to whole counts instead: `planes_not_on_value_step`.
        "value_step": int(value_step),
        "planes_not_on_value_step": int(off_step_planes),
        "rotation_angle_deg": float(preprocessing.rotation_angle_deg),
        "flip_horizontal": bool(preprocessing.flip_horizontal),
        "flip_vertical": bool(preprocessing.flip_vertical),
        "crop": (
            {"x": int(crop.x), "y": int(crop.y), "width": int(crop.width), "height": int(crop.height)}
            if crop.enabled and crop.width > 0 and crop.height > 0
            else None
        ),
    }


def _export_frame_attrs(frame_x0: int, frame_y0: int, width: int, height: int, source_width: int, source_height: int) -> dict:
    """The `lspr.export_frame` record: the stored window, and which of its pixels have a source pixel behind them."""
    return {
        "origin_x": frame_x0,
        "origin_y": frame_y0,
        "width": width,
        "height": height,
        "source_width": int(source_width),
        "source_height": int(source_height),
        # Stored pixels that hold source pixels; everything else is fill (padding). The readers hand out only this window
        # (`plane_reader.ome_zarr_pixel_grid`), and the session carry counts its positions from it.
        "valid_region": measured_region((frame_x0, frame_y0, width, height), (source_height, source_width)).window_payload(),
        "lossless": frame_x0 <= 0 and frame_y0 <= 0 and frame_x0 + width >= source_width and frame_y0 + height >= source_height,
    }


def _export_valid_mask(
    dataset: ImageDataset,
    first_record_path: str,
    preprocessing: GeometrySettings | None,
    frame: tuple[int, int, int, int],
    target_dtype: np.dtype,
) -> np.ndarray | None:
    """The `valid_mask` of an integer export (uint8, stored height x width; 1 = measured), or None when every
    stored pixel has a source pixel (nothing to write) or the export is float (NaN marks those pixels itself).

    Geometry only, so one mask serves every plane: the pixels a rotation creates (`_outside_source_mask`, the same
    test the image warp uses for its NaN pixels), then the frame (lossless padding is 0). A source that is itself
    an export with a mask carries it over through flip/crop (exact array operations). Rotating such a source again
    is refused: its stored 0 corners would be interpolated into the pixels next to them."""
    from lspr_imaging_app.io._zarr_export_worker import _place_in_frame

    if not np.issubdtype(np.dtype(target_dtype), np.integer):
        return None
    source_mask = None
    if dataset.is_ome_zarr:
        root = _ome_zarr_root(Path(dataset.folder))
        source_mask = _ome_zarr_valid_mask_cached(str(root)) if root is not None else None
    raw_shape = tuple(int(v) for v in load_image_shape(first_record_path)[:2])
    if preprocessing is not None and _rotation_active(preprocessing):
        if source_mask is not None and not source_mask.all():
            raise ValueError(
                "This dataset is already a rotated export (it has pixels without a source). Rotating it again would "
                "mix those empty pixels into their neighbours: switch 'Apply rotation/crop' off, or export from the "
                "original images."
            )
        matrix, offset, shape = _combined_export_transform(raw_shape, preprocessing)
        valid = ~_outside_source_mask(matrix, offset, shape, raw_shape)
    else:
        valid = source_mask if source_mask is not None else np.ones(raw_shape, dtype=bool)
        if preprocessing is not None:
            valid = apply_spatial_mask(valid, preprocessing)
    x0, y0, width, height = frame
    framed = _place_in_frame(valid.astype(np.uint8), x0, y0, height, width, 0)
    return None if bool(framed.all()) else framed


def _write_plane_times(group, dataset: ImageDataset, spectral_cubes, wavelengths) -> int | None:
    """Store when each (cube, wavelength) plane was acquired as a small float64
    array `plane_times_s` (seconds from the earliest plane; NaN = no recorded
    time) next to the image in the same group. Returns the origin in unix ms,
    or `None` (nothing written) when the dataset has no acquisition timing."""
    compact = compact_dataset_image_timings(dataset)
    result = plane_times_s(compact.per_frame_ms, [int(c) for c in spectral_cubes], [float(w) for w in wavelengths])
    if result is None:
        return None
    times, origin_ms = result
    array = group.create_array(PLANE_TIMES_ARRAY, shape=times.shape, dtype=np.float64, fill_value=float("nan"))
    array[:] = times
    return int(origin_ms)


def _write_omero_channels(group, record_map, spectral_cubes, wavelengths, target_dtype) -> None:
    """Add the omero `channels` block (one per wavelength: label, colour,
    display window) to the group's `ome` attributes. The window is measured
    from the first spectral cube's plane at each wavelength (every 4th pixel -
    cheap, and a display hint only). Any failure to read a plane falls back to
    the dtype's full range for that channel: this block is a viewer
    convenience and must never fail an export whose pixels are already
    written."""
    windows: list[dict[str, float]] = []
    for wavelength in wavelengths:
        plane = np.array([])
        for cube in spectral_cubes:
            record = record_map.get((cube, wavelength))
            if record is None:
                continue
            try:
                plane = _load_image_array_native(str(record.path))[::4, ::4]
            except Exception:  # noqa: BLE001 - see docstring
                _LOGGER.warning("Could not read %s for the OME-Zarr display window", record.path, exc_info=True)
            break
        windows.append(display_window(plane, target_dtype))
    ome = dict(group.attrs.get("ome", {}))
    ome["omero"] = {"channels": build_omero_channels([float(w) for w in wavelengths], windows)}
    group.attrs["ome"] = ome


def _export_experimental_data(dataset: ImageDataset, destination: Path) -> None:
    """Carry the source dataset's raw acquisition file(s) into the export,
    at ``experimental_data_dir(destination)`` - archival copies a maintainer
    (or another tool) can open directly, on top of the ``lspr_acquisition_
    metadata`` zarr attrs above (machine-readable) and the
    ``analysis/acquisition_metadata.json`` sidecar this also writes below
    (human-readable, and the thing `load_acquisition_metadata` actually
    auto-loads first on the next open).

    Three cases, in order:

    1. The source already has an `Experimental_data/` folder (a prior
       export being re-chunked, or a TIFF-stack folder someone populated by
       hand) - copied forward verbatim. Never re-derived, so re-exporting a
       dataset any number of times never loses or regenerates this.
    2. Otherwise, whichever real file(s) back the source's metadata -
       a native v6.4 HDF5 file, or the legacy CSV/TXT pair, and the
       pump-plan CSV (the per-step pump/valve settings) - found nearby
       exactly like `load_acquisition_metadata`'s own discovery, then
       copied in (not moved - the originals stay where they were).
    3. Nothing found in either of the above: no `Experimental_data/` is
       created - there is nothing to preserve.

    Failure here (a locked file, a permissions error) is logged and
    swallowed rather than failing the whole export - the pixel data is what
    actually matters and has already been written successfully by the time
    this runs.
    """
    try:
        source_dir = experimental_data_dir(dataset.folder)
        dest_dir = experimental_data_dir(destination)
        if source_dir.is_dir():
            shutil.copytree(source_dir, dest_dir, dirs_exist_ok=True)
        else:
            source_files: list[Path] = []
            native_path = find_native_imaging_measurement_file(dataset.folder)
            if native_path is not None:
                source_files.append(native_path)
            else:
                legacy_pair = find_legacy_metadata_files(dataset.folder)
                if legacy_pair is not None:
                    source_files.extend(legacy_pair)
            plan_csv = find_pump_plan_csv(dataset.folder)
            if plan_csv is not None:
                source_files.append(plan_csv)
            run_csv = find_evaluation_results_csv(dataset.folder)  # raw-frame runs: wavelengths, times, the other software's results
            if run_csv is not None:
                source_files.append(run_csv)
            if source_files:
                dest_dir.mkdir(parents=True, exist_ok=True)
                for path in source_files:
                    shutil.copy2(path, dest_dir / path.name)

        metadata = rehydrated_acquisition_metadata(dataset)  # with the per-image times, see the zarr attrs write above
        if metadata is not None:
            sidecar_path = acquisition_metadata_sidecar_path(destination)
            sidecar_path.parent.mkdir(parents=True, exist_ok=True)
            save_acquisition_metadata_sidecar(sidecar_path, metadata)
    except OSError as exc:
        _LOGGER.warning("Could not copy experimental data/metadata sidecar into %s: %s", destination, exc)
