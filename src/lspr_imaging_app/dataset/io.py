"""Dataset files on disk: finding a measurement in a folder, loading it (native HDF5 measurement, TIFF stack, raw camera
frames, OME-Zarr), per-plane access for a loaded dataset, the OME-Zarr export, and whole-image loading.

I/O only, no Qt; `dataset/module.py` (`DatasetModule`) is the Qt owner that calls it. Reading the pixels of one plane lives in
`plane_reader.py` (it sits lower in the import layers, so the scan and the export worker process can use it); this module
imports what it needs from there.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable
import os

import numpy as np
from PIL import Image

try:
    from tifffile import imread as _tifffile_imread
    from tifffile import imwrite as _tifffile_imwrite
    from tifffile import TiffFile as _tifffile_TiffFile
except Exception:  # pragma: no cover - optional acceleration path  # noqa: BLE001
    _tifffile_imread = None
    _tifffile_imwrite = None
    _tifffile_TiffFile = None

from lspr_core import ImagingAcquisitionMetadata
from lspr_io import is_imaging_measurement_file, read_imaging_acquisition_metadata

from lspr_imaging_app.io.evaluation_results_csv import (
    find_evaluation_results_csv,
    import_evaluation_results_metadata,
    is_evaluation_results_csv,
)
from lspr_imaging_app.io.image_naming import IMAGE_PATTERN
from lspr_imaging_app.io.legacy_metadata import find_legacy_metadata_files, import_legacy_imaging_metadata
from lspr_imaging_app.io.metadata_import import import_metadata_files
from lspr_imaging_app.io.pump_plan import attach_pump_plan, find_pump_plan_csv
from lspr_imaging_app.storage.workspace import (
    acquisition_metadata_from_payload,
    load_acquisition_metadata_sidecar,
)

from lspr_imaging_app.applog.events import emit_timing
from ..progress import ProgressCallback, StageProgress
from .model import ImageDataset, ImageKey, ImageRecord
from .plane_cache import PlaneCache
from .raw_stack import RAW_STACK_SOURCE_FORMAT, RawStackError, has_raw_stack, load_raw_stack_dataset
from ..raw_frame import RAW_SUFFIX, read_raw_frame, read_raw_header
from ..plane_reader import (
    OME_ZARR_ARRAY_DIRNAME,
    OME_ZARR_ARRAY_META_FILENAME,
    OME_ZARR_GROUP_FILENAME,
    OME_ZARR_LSPR_KEY,
    _apply_valid_mask,
    _load_image_array_uncached,
    _ome_zarr_array_cached,
    _ome_zarr_array_dir,
    _ome_zarr_fast_read_metadata,
    _ome_zarr_group_cached,
    _ome_zarr_root,
    _read_ome_zarr_plane_by_path,
    _read_tiff_fast,
    fast_tiff_decoder_active,
    ome_zarr_pixel_grid,
)
from ..pixel_grid import PixelGrid


OME_ZARR_ACQUISITION_METADATA_KEY = "lspr_acquisition_metadata"
EXPERIMENTAL_DATA_DIRNAME = "Experimental_data"



_LOGGER = logging.getLogger("lspr_imaging_app.workflow")


_ACQUISITION_METADATA_SEARCH_LEVELS_UP = 3


def find_native_imaging_measurement_file(dataset_folder: Path) -> Path | None:
    """Search `dataset_folder` and a few ancestor directories for a native
    `lspr_measurement` v6.4 HDF5 file (written by LSPRimaging Acquisition's
    `ImagingMeasurementWriter`, which stores camera/illumination setup and
    cube timing there but writes pixel data separately - see that writer's
    module docstring). There's no fixed naming/location convention verified
    against real acquisition-app output yet, so this takes the same
    "sidecar somewhere nearby" approach as `find_legacy_metadata_files` and
    validates each candidate's actual HDF5 content rather than trusting a
    filename pattern.
    """
    candidate = dataset_folder
    for _ in range(_ACQUISITION_METADATA_SEARCH_LEVELS_UP + 1):
        if candidate.is_dir():
            for extension in ("*.h5", "*.hdf5"):
                for path in sorted(candidate.glob(extension)):
                    if is_imaging_measurement_file(path):
                        return path
        if candidate.parent == candidate:
            break
        candidate = candidate.parent
    return None


def acquisition_metadata_sidecar_path(dataset_folder: Path) -> Path:
    return dataset_folder / "analysis" / "acquisition_metadata.json"


def experimental_data_dir(dataset_folder: Path) -> Path:
    return dataset_folder / EXPERIMENTAL_DATA_DIRNAME


def _no_step(_fraction: float, _message: str) -> None:
    return None


def load_acquisition_metadata(dataset_folder: Path, *, step: ProgressCallback | None = None) -> ImagingAcquisitionMetadata | None:
    """`_load_acquisition_metadata_sources` plus the experiment steps (`metadata.plan`): a plan that came with the
    metadata (a sidecar saved by this version) is kept when it already has its device settings. Otherwise the
    pump-plan CSV found near the dataset (`find_pump_plan_csv`) is joined to the measured steps, and without one the
    steps are built from the measured notes alone. A plan file that cannot be read is logged and skipped, the metadata
    still loads. Nothing is written here; the sidecar picks the plan up the next time the metadata is saved.

    `step(fraction, message)`, when given, is told which search or read is starting (fraction of this function, 0..1), so a
    slow disk shows where the time goes. It is also the caller's cancellation checkpoint: it may raise `progress.Cancelled`."""
    say = step or _no_step
    metadata = _load_acquisition_metadata_sources(dataset_folder, say)
    if metadata is None:
        return None
    if metadata.plan is not None and metadata.plan.source_file is not None:
        return metadata
    say(0.9, "looking for the pump-plan file")
    plan_csv = find_pump_plan_csv(dataset_folder)
    try:
        metadata, notes = attach_pump_plan(metadata, plan_csv)
    except (OSError, ValueError) as exc:
        _LOGGER.warning("Could not read the pump-plan file %s: %s", plan_csv, exc)
        metadata, notes = attach_pump_plan(metadata, None)
    for note in notes:
        (_LOGGER.warning if note.startswith("Plan warning") else _LOGGER.info)("%s", note)
    return metadata


def _load_acquisition_metadata_sources(dataset_folder: Path, say: ProgressCallback = _no_step) -> ImagingAcquisitionMetadata | None:
    """Load whatever camera/illumination/cube-timing metadata is available
    for `dataset_folder`, checking sources in order:

    1. `analysis/acquisition_metadata.json` - a previously saved sidecar
       (from an explicit "Import metadata..." action or edits made in the
       metadata preview dialog). Checked first so user edits persist across
       reloads instead of being silently overwritten by a fresh auto-detect.
    2. `Experimental_data/` - raw acquisition file(s) an export copied in
       (see `_export_experimental_data`), or that a maintainer dropped in by
       hand. Classified by content exactly like the manual "Import
       metadata..." action (`import_metadata_files`), so any mix of a
       native HDF5 file, a legacy CSV/TXT pair, or a previously exported
       sidecar JSON is recognized regardless of filename - and a file added
       here later (after the export that created the folder) is picked up
       on the next load too, not just what existed at export time.
    3. `EvaluationResults.csv` in the folder or directly above it (a raw-frame
       run, `io/evaluation_results_csv.py`). Before the two searches below
       because those reach several folders up and could find another run's file.
    4. A native v6.4 HDF5 file found nearby.
    5. The legacy `measureing_times.csv`/`metaData.txt` pair found nearby.
    6. None - most datasets (including every OME-Zarr export made before
       this existed) have none of the above, which is not an error.
    """
    say(0.0, "looking for saved metadata")
    sidecar_path = acquisition_metadata_sidecar_path(dataset_folder)
    if sidecar_path.exists():
        try:
            return load_acquisition_metadata_sidecar(sidecar_path)
        except (OSError, ValueError) as exc:
            _LOGGER.warning("Could not read acquisition metadata sidecar %s: %s", sidecar_path, exc)

    experimental_dir = experimental_data_dir(dataset_folder)
    if experimental_dir.is_dir():
        candidate_files = sorted(path for path in experimental_dir.iterdir() if path.is_file())
        if candidate_files:
            try:
                return import_metadata_files(candidate_files).metadata
            except ValueError:
                pass  # nothing recognized in there - fall through to the other sources

    run_csv = find_evaluation_results_csv(dataset_folder)
    if run_csv is not None and is_evaluation_results_csv(run_csv):
        try:
            return import_evaluation_results_metadata(
                run_csv, progress=lambda fraction, message: say(0.1 + 0.8 * fraction, message)
            )
        except (OSError, ValueError) as exc:
            _LOGGER.warning("Could not read %s: %s", run_csv, exc)

    say(0.2, "looking for a measurement file (.h5) near the images")
    native_path = find_native_imaging_measurement_file(dataset_folder)
    if native_path is not None:
        say(0.4, f"reading {native_path.name}")
        metadata = read_imaging_acquisition_metadata(native_path)
        if metadata is not None:
            return metadata
    say(0.4, "searching for metaData.txt and measureing_times.csv near the images")
    legacy_pair = find_legacy_metadata_files(dataset_folder)
    if legacy_pair is None:
        return None
    csv_path, txt_path = legacy_pair
    say(0.6, f"reading {csv_path.name} ({csv_path.stat().st_size / 1e6:.1f} MB) from {csv_path.parent.name}")
    return import_legacy_imaging_metadata(csv_path, txt_path)


def _has_tiff_stack(folder: Path) -> bool:
    return folder.is_dir() and any(IMAGE_PATTERN.search(path.stem) for path in folder.glob("*.tif*"))


def _load_tiff_stack_dataset(folder: Path) -> ImageDataset:
    """Load `folder` as a flat directory of TIFF files named like
    `WL500Frame3.tif` (wavelength in nm, spectral cube index), parsed by
    `IMAGE_PATTERN`. Raises `FileNotFoundError` if none match."""
    records: list[ImageRecord] = []
    for path in sorted(folder.glob("*.tif*")):
        match = IMAGE_PATTERN.search(path.stem)
        if not match:
            continue
        wl = float(match.group("wl"))
        spectral_cube_index = int(match.group("spectral_cube_index"))
        records.append(ImageRecord(ImageKey(wavelength_nm=wl, spectral_cube_index=spectral_cube_index), path))
    if not records:
        raise FileNotFoundError(f"No matching TIFF files found in {folder}")
    return ImageDataset(folder=folder, records=records, source_format="image_stack")


def _direct_dataset_candidate(folder: Path) -> ImageDataset | None:
    """`folder` as an `ImageDataset` if it directly (not in a subfolder) holds
    an OME-Zarr dataset, a TIFF stack or raw camera frames, else `None`.
    Raises `RawStackError` for raw frames that cannot be loaded."""
    if is_ome_zarr_dataset(folder):
        return load_ome_zarr_dataset(folder)
    if _has_tiff_stack(folder):
        return _load_tiff_stack_dataset(folder)
    if has_raw_stack(folder):
        return load_raw_stack_dataset(folder)
    return None


def discover_dataset_candidates(folder: Path) -> list[ImageDataset]:
    """Find the dataset(s) `folder` refers to: `folder` itself if it directly
    holds a TIFF stack, OME-Zarr dataset or raw frames, otherwise every such
    dataset found one level down, in
    `folder`'s immediate subfolders. Real datasets often keep the metadata
    files (`measureing_times.csv`/`metaData.txt`, a native v6.4 HDF5 file)
    directly in a parent folder with the actual image data one level below
    it, in a differently-named subfolder per dataset - this lets a caller
    point at that parent instead of having to browse into the image
    subfolder first (metadata is still found via `load_acquisition_metadata`
    starting from `folder`, regardless of where the images end up).

    Returns a list of fully-built `ImageDataset`s (records only - no pixel
    data read), so a caller with multiple candidates can inspect them (e.g.
    `summarize_dataset_candidate`) before picking one.
    """
    direct = _direct_dataset_candidate(folder)
    if direct is not None:
        return [direct]
    if not folder.is_dir():
        return []
    candidates: list[ImageDataset] = []
    refused: RawStackError | None = None
    for child in sorted((path for path in folder.iterdir() if path.is_dir()), key=lambda path: path.name):
        try:
            candidate = _direct_dataset_candidate(child)
        except RawStackError as exc:  # one unloadable raw folder must not hide the datasets beside it
            _LOGGER.warning("%s", exc)
            refused = refused or exc
            continue
        if candidate is not None:
            candidates.append(candidate)
    if not candidates and refused is not None:
        raise refused
    return candidates


@dataclass
class DatasetCandidateSummary:
    folder: Path
    source_format: str
    image_count: int
    spectral_cube_count: int
    wavelength_count: int
    total_bytes: int


def summarize_dataset_candidate(dataset: ImageDataset) -> DatasetCandidateSummary:
    """Cheap size/count summary of a discovered candidate, for a chooser UI
    to show when `discover_dataset_candidates` finds more than one - mirrors
    the size-on-disk logic `MainWindow._update_dataset_summary_labels` uses
    for the same two formats (real files summed for a TIFF stack, the whole
    dataset folder walked for OME-Zarr, since its records are synthetic
    per-plane paths rather than real files)."""
    if dataset.is_ome_zarr:
        total_bytes = 0
        for entry in dataset.folder.rglob("*"):
            if not entry.is_file():
                continue
            try:
                total_bytes += int(entry.stat().st_size)
            except OSError:
                continue
    else:
        total_bytes = 0
        for record in dataset.records:
            try:
                total_bytes += int(record.path.stat().st_size)
            except OSError:
                continue
    return DatasetCandidateSummary(
        folder=dataset.folder,
        source_format=dataset.source_format,
        image_count=len(dataset.records),
        spectral_cube_count=len(dataset.spectral_cube_indices),
        wavelength_count=len(dataset.wavelengths_nm),
        total_bytes=total_bytes,
    )


@dataclass
class DatasetLoadChoice:
    """Returned by `load_dataset` instead of an `ImageDataset` when more than
    one TIFF-stack/OME-Zarr candidate is found - the GUI must prompt the user
    to pick one of `candidates` (see `discover_dataset_candidates`) before
    loading can finish. `acquisition_metadata` is already resolved (from
    `parent_folder`, not any one candidate) since it doesn't depend on which
    candidate gets picked - but it may be `None` even when the chosen
    candidate has its own embedded metadata (an OME-Zarr export), so the
    caller must apply it the same "only overwrite if not None" way
    `load_dataset` does, not unconditionally."""

    parent_folder: Path
    candidates: list[ImageDataset]
    acquisition_metadata: ImagingAcquisitionMetadata | None


_DATASET_CHOICE_POINTER_NAME = "dataset_choice.txt"


def _dataset_choice_pointer_path(parent_folder: Path) -> Path:
    return parent_folder / "analysis" / _DATASET_CHOICE_POINTER_NAME


def save_dataset_choice(parent_folder: Path, candidate_folder_name: str) -> None:
    """Remember which candidate the user picked the last time `load_dataset`
    found more than one TIFF-stack/OME-Zarr dataset under `parent_folder`
    (see `DatasetLoadChoice`), so `resolve_remembered_dataset_choice` can
    apply it automatically next time instead of prompting again - most
    usefully during the startup session-restore flow, which otherwise would
    have to ask on every launch."""
    pointer = _dataset_choice_pointer_path(parent_folder)
    try:
        pointer.parent.mkdir(parents=True, exist_ok=True)
        pointer.write_text(candidate_folder_name, encoding="utf-8")
    except OSError:
        pass


def resolve_remembered_dataset_choice(choice: DatasetLoadChoice) -> ImageDataset | None:
    """Auto-pick the candidate remembered from a previous `save_dataset_choice`
    call for this same ambiguous folder. Returns None if nothing was
    remembered yet, or if the remembered candidate isn't among the ones found
    this time (e.g. it was deleted or renamed) - the caller must fall back to
    prompting the user in that case."""
    pointer = _dataset_choice_pointer_path(choice.parent_folder)
    if not pointer.exists():
        return None
    try:
        remembered_name = pointer.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not remembered_name:
        return None
    for candidate in choice.candidates:
        if candidate.folder.name == remembered_name:
            return candidate
    return None


_LOAD_STAGE_WEIGHTS = {"images": 1.7, "metadata": 1.3}
"""Shares of the load's progress bar, from the measured times of the 71,685-image LED_V2 dataset on a warm disk
(finding the images 1.7 s, reading the metadata 1.3 s; 2026-11-20). A cold or slow disk changes the split, not the order."""


def _found_message(candidates: list[ImageDataset]) -> str:
    if len(candidates) > 1:
        return f"found {len(candidates)} datasets to choose from"
    only = candidates[0]
    return " ".join([f"found {len(only.records):,} images in {only.folder.name}", *only.load_notes])


def load_dataset(
    folder: Path,
    *,
    progress: ProgressCallback | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> ImageDataset | DatasetLoadChoice:
    """Load `folder` as an `ImageDataset`, auto-detecting the format and
    searching one level deep for it if `folder` doesn't directly hold one
    (see `discover_dataset_candidates`).

    `progress(fraction, message)` and `cancelled()` (both optional) follow the project's heavy-work rule
    (`progress.py`): the message says which step is under way ("looking for images in ...", "searching for
    metaData.txt ...", "reading measureing_times.csv ..."), and `cancelled()` is checked at every report, so a
    cancel ends the load at the next step by raising `progress.Cancelled`. A single directory listing cannot be
    interrupted, so a cancel waits for the one that is running.

    Returns a `DatasetLoadChoice` instead of a single `ImageDataset` when
    more than one candidate is found (e.g. a TIFF-stack subfolder *and* an
    OME-Zarr subfolder) - the caller must resolve that before a dataset can
    actually be loaded.

    Either way, `load_acquisition_metadata` looks nearby (starting from
    `folder`, not wherever a candidate's images end up) for camera/
    illumination/cube-timing metadata (a native v6.4 file or legacy sidecar
    files) and attaches it to the result *if it finds something* - an OME-Zarr
    candidate may already carry its own embedded metadata (mirrored in at
    export time, see `OME_ZARR_ACQUISITION_METADATA_KEY`), and a `None` result
    from this external search must not stomp on that. The returned dataset's
    `home_folder` is always set to `folder` too - see `ImageDataset.home` -
    so this app's own saved state (analysis/, sessions, ROI table, masks)
    lands next to those metadata files instead of inside a discovered
    TIFF/OME-Zarr subfolder.
    """
    stages = StageProgress(_LOAD_STAGE_WEIGHTS, progress, cancelled)
    stages("images", 0.0, f"looking for images in {folder.name}")
    candidates = discover_dataset_candidates(folder)
    if not candidates:
        raise FileNotFoundError(
            f"No TIFF image stack, OME-Zarr dataset or raw camera frames found in {folder} or its immediate subfolders."
        )
    stages("images", 1.0, _found_message(candidates))

    def say(fraction: float, message: str) -> None:
        stages("metadata", fraction, message)

    metadata = load_acquisition_metadata(folder, step=say)
    if metadata is None:
        for candidate in candidates:
            # Raw frames kept in a subfolder with their EvaluationResults.csv: the search from `folder` does not look there.
            if candidate.source_format == RAW_STACK_SOURCE_FORMAT and candidate.folder != folder:
                candidate.acquisition_metadata = load_acquisition_metadata(candidate.folder, step=say)
    stages("metadata", 1.0, "acquisition metadata read" if metadata is not None else "no acquisition metadata found")
    for candidate in candidates:
        _note_untimed_raw_cubes(candidate, metadata or candidate.acquisition_metadata)
    if len(candidates) > 1:
        return DatasetLoadChoice(parent_folder=folder, candidates=candidates, acquisition_metadata=metadata)
    dataset = candidates[0]
    if metadata is not None:
        dataset.acquisition_metadata = metadata
    dataset.home_folder = folder
    return dataset


def _note_untimed_raw_cubes(dataset: ImageDataset, metadata: ImagingAcquisitionMetadata | None) -> None:
    """Raw frames only: say when cubes have images but no time (an `EvaluationResults.csv` that ends before the images)."""
    if dataset.source_format != RAW_STACK_SOURCE_FORMAT or metadata is None or not metadata.image_timings:
        return
    untimed = set(dataset.spectral_cube_indices) - {int(timing.spectral_cube_index) for timing in metadata.image_timings}
    if untimed:
        note = f"{len(untimed)} cube(s) have no time in the metadata (first: cube {min(untimed)})."
        dataset.load_notes += (note,)
        _LOGGER.warning("%s: %s", dataset.folder.name, note)


def dataset_record_map(dataset: ImageDataset) -> dict[tuple[int, float], ImageRecord]:
    return {(record.key.spectral_cube_index, record.key.wavelength_nm): record for record in dataset.records}


def dataset_is_ome_zarr(dataset: ImageDataset | None) -> bool:
    return bool(dataset is not None and dataset.is_ome_zarr)


def dataset_get_record(dataset: ImageDataset, spectral_cube_index: int, wavelength_nm: float) -> ImageRecord | None:
    for record in dataset.records:
        if int(record.key.spectral_cube_index) == int(spectral_cube_index) and float(record.key.wavelength_nm) == float(wavelength_nm):
            return record
    return None


def dataset_load_plane(dataset: ImageDataset, spectral_cube_index: int, wavelength_nm: float) -> np.ndarray:
    """Load one full (spectral_cube_index, wavelength_nm) plane as float32.

    For a scoped read of just part of a plane (e.g. around a small ROI on an
    OME-Zarr dataset), use `dataset_load_plane_roi` instead -- it only reads
    the zarr chunks the requested region actually touches.
    """
    record = dataset_get_record(dataset, spectral_cube_index, wavelength_nm)
    if record is None:
        raise KeyError(f"No record found for spectral_cube_index={spectral_cube_index}, wavelength={wavelength_nm}")
    return load_image_array(str(record.path))


def dataset_load_plane_roi(
    dataset: ImageDataset,
    spectral_cube_index: int,
    wavelength_nm: float,
    y_start: int,
    y_end: int,
    x_start: int,
    x_end: int,
    *,
    record: "ImageRecord | None" = None,
) -> np.ndarray:
    """Load a spatial tile from the given plane.

    For OME-Zarr datasets reads only the requested region from the chunked array,
    loading only the zarr chunks that intersect the bounding box — much faster than
    loading the full plane when only a small ROI is needed.

    For TIFF stacks, loads the full image and returns the crop (no partial TIFF reads).

    The optional *record* argument accepts a pre-looked-up ImageRecord to avoid the
    O(N) scan of dataset_get_record when the caller already holds the record map.
    """
    if record is None:
        record = dataset_get_record(dataset, spectral_cube_index, wavelength_nm)
    if record is None:
        raise KeyError(f"No record found for spectral_cube_index={spectral_cube_index}, wavelength={wavelength_nm}")
    path = record.path
    ome_root = _ome_zarr_root(
        path.parent.parent if path.parent.name == OME_ZARR_ARRAY_DIRNAME else path.parent
    )
    if ome_root is not None and path.parent == _ome_zarr_array_dir(ome_root):
        array = _ome_zarr_array_cached(str(ome_root))
        try:
            fi, wi, *_ = (int(part) for part in path.stem.split("."))
        except Exception:  # noqa: BLE001 - an unparsable file name just means the full-load path
            pass  # fall through to full load + crop
        else:
            # The region is in the plane as the app reads it (the export's measured window); the array is read at the stored pixels.
            window = ome_zarr_pixel_grid(str(ome_root))
            y0, y1 = max(int(y_start), 0), min(int(y_end), window.height)
            x0, x1 = max(int(x_start), 0), min(int(x_end), window.width)
            stored = array[fi, wi, window.y + y0:window.y + max(y1, y0), window.x + x0:window.x + max(x1, x0)]
            # Pixels without a source (rotated export: `valid_mask`) become NaN, never the stored 0.
            return _apply_valid_mask(np.asarray(stored, dtype=np.float32), str(ome_root), y0, x0)
    # Fallback: full load then crop (TIFF or unrecognised zarr layout)
    full = load_image_array(str(path))
    h, w = int(full.shape[0]), int(full.shape[1])
    y0, y1 = max(int(y_start), 0), min(int(y_end), h)
    x0, x1 = max(int(x_start), 0), min(int(x_end), w)
    return full[y0:y1, x0:x1].astype(np.float32, copy=False)


def dataset_plane_shape(dataset: ImageDataset, spectral_cube_index: int, wavelength_nm: float) -> tuple[int, int]:
    record = dataset_get_record(dataset, spectral_cube_index, wavelength_nm)
    if record is None:
        raise KeyError(f"No record found for spectral_cube_index={spectral_cube_index}, wavelength={wavelength_nm}")
    return load_image_shape(str(record.path))


def is_ome_zarr_dataset(folder: Path) -> bool:
    return folder.is_dir() and (
        (folder / OME_ZARR_GROUP_FILENAME).exists()
        or (folder / "zarr.json").exists()
        or (folder / OME_ZARR_ARRAY_DIRNAME / OME_ZARR_ARRAY_META_FILENAME).exists()
    )


def dataset_file_stats(dataset: ImageDataset) -> tuple[int, float | None]:
    """(total size in bytes, oldest file modification time or None) of the files a dataset is made of: every file under
    the folder for an OME-Zarr (its records are synthetic paths, not files), the image files for a TIFF stack.
    Unreadable files are skipped. One stat per file, so call it once per dataset (`DatasetModule.dataset_file_stats`)."""
    size_bytes = 0
    mtimes: list[float] = []
    if dataset.is_ome_zarr:
        # os.scandir hands over each file's size and time with the directory listing (free on Windows); `rglob` + `is_file()` +
        # `stat()` asked the file system two more times per file, and an OME-Zarr holds ten thousand or more chunk files.
        pending = [str(dataset.folder)]
        while pending:
            try:
                listing = os.scandir(pending.pop())
            except OSError:
                continue
            with listing:
                for entry in listing:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        elif entry.is_file():
                            stat_result = entry.stat()
                            size_bytes += int(stat_result.st_size)
                            mtimes.append(stat_result.st_mtime)
                    except OSError:
                        continue
    else:
        for record in dataset.records:
            try:
                stat_result = record.path.stat()
            except OSError:
                continue
            size_bytes += int(stat_result.st_size)
            mtimes.append(stat_result.st_mtime)
    return size_bytes, (min(mtimes) if mtimes else None)


def dataset_pixel_grid(dataset: ImageDataset | None) -> PixelGrid | None:
    """The window of the dataset's stored planes the app reads (`pixel_grid.py`): an OME-Zarr export's measured pixels, the whole plane of a
    TIFF stack or raw frames. None without a dataset or images. Reads one image header (cached), so cheap enough for the GUI thread."""
    if dataset is None or not dataset.records:
        return None
    if dataset.is_ome_zarr:
        return ome_zarr_pixel_grid(str(dataset.folder))
    return PixelGrid.whole(load_image_shape(str(dataset.records[0].path)))


def ome_zarr_chunk_shape(dataset: ImageDataset | None) -> tuple[int, int] | None:
    """The (height, width) of the loaded OME-Zarr's chunks (the inner chunks when the array is sharded), or None for a
    TIFF stack, no dataset, or metadata that cannot be read. The chunks start at stored pixel (0, 0), which is the app's pixel
    (-x, -y) of `dataset_pixel_grid` (an export padded to align its chunks with the ROIs)."""
    if dataset is None or not dataset.is_ome_zarr:
        return None
    root_str = str(dataset.folder)
    meta = _ome_zarr_fast_read_metadata(root_str)
    if meta is not None:
        return int(meta["ich"]), int(meta["icw"])
    try:
        chunks = _ome_zarr_array_cached(root_str).chunks
        return int(chunks[-2]), int(chunks[-1])
    except Exception:  # noqa: BLE001 - the chunk shape is only a hint (logged at debug)
        _LOGGER.debug("OME-Zarr chunk shape unavailable.", exc_info=True)
        return None


def _ome_zarr_plane_path(root: Path, spectral_cube_index: int, wavelength_index: int) -> Path:
    """Build the synthetic per-plane "path" this app uses as an `ImageRecord.path`
    for an OME-Zarr dataset. Not a real file on disk -- its stem
    `{spectral_cube_pos}.{wavelength_pos}.0.0` (positions within the sorted
    spectral_cube_indices/wavelengths_nm lists, not the raw index/nm values)
    is parsed back out by `_read_ome_zarr_plane_by_path` to know which plane
    to read, the same way a real TIFF path's filename is parsed by
    `IMAGE_PATTERN`.
    """
    return _ome_zarr_array_dir(root) / f"{int(spectral_cube_index)}.{int(wavelength_index)}.0.0"


def load_ome_zarr_dataset(folder: Path) -> ImageDataset:
    """Load an OME-Zarr export (from `export_ome_zarr_dataset`) as an `ImageDataset`.

    Reads the array shape (spectral_cube_count, wavelength_count, y, x) and
    the app's own `lspr` attrs group (spectral cube indices, wavelengths,
    written by `export_ome_zarr_dataset`) to reconstruct one `ImageRecord`
    per plane, with each record's `path` a synthetic, non-existent path (see
    `_ome_zarr_plane_path`) that later reads recognize and route through the
    zarr-aware loading path instead of a real file open.
    """
    root = _ome_zarr_root(folder)
    if root is None:
        raise FileNotFoundError(f"No OME-Zarr dataset found in {folder}")
    zarr_group = _ome_zarr_group_cached(str(root))
    if OME_ZARR_ARRAY_DIRNAME not in zarr_group:
        raise FileNotFoundError(f"OME-Zarr image array '{OME_ZARR_ARRAY_DIRNAME}' was not found in {folder}")
    array = zarr_group[OME_ZARR_ARRAY_DIRNAME]
    shape = list(getattr(array, "shape", []))
    if not (isinstance(shape, list) and len(shape) == 4):
        raise ValueError("OME-Zarr loader expects a 4D image stack shaped as [spectral_cube, wavelength, y, x].")
    spectral_cube_count, wavelength_count = int(shape[0]), int(shape[1])
    attrs = dict(zarr_group.attrs.asdict() if hasattr(zarr_group.attrs, "asdict") else dict(zarr_group.attrs))
    if OME_ZARR_LSPR_KEY not in attrs:
        # export_ome_zarr_dataset() creates the array (with its full declared
        # shape) before writing any pixel data, and only writes this "lspr"
        # attrs key at the very end, once every shard has been written
        # successfully. Its absence means a previous export was cancelled or
        # crashed partway through - the array shape/metadata looks complete,
        # but the pixel data may be entirely missing (reads back as zero
        # fill). Refuse to load it as if it were a finished dataset.
        raise FileNotFoundError(
            f"{folder} looks like an OME-Zarr export but is missing its completion metadata. "
            "This usually means a previous export was cancelled or crashed before it finished - "
            "delete this folder and export again."
        )
    lspr_meta = attrs.get(OME_ZARR_LSPR_KEY, {}) if isinstance(attrs.get(OME_ZARR_LSPR_KEY, {}), dict) else {}
    # "frame_indices" is the legacy key name from before the frame -> spectral cube rename.
    legacy_indices = lspr_meta.get("frame_indices", list(range(spectral_cube_count)))
    spectral_cube_indices = [int(value) for value in lspr_meta.get("spectral_cube_indices", legacy_indices)]
    wavelengths_nm = [float(value) for value in lspr_meta.get("wavelengths_nm", list(range(wavelength_count)))]
    if len(spectral_cube_indices) != spectral_cube_count:
        spectral_cube_indices = list(range(spectral_cube_count))
    if len(wavelengths_nm) != wavelength_count:
        wavelengths_nm = [float(index) for index in range(wavelength_count)]
    records: list[ImageRecord] = []
    for spectral_cube_pos, spectral_cube_index in enumerate(spectral_cube_indices):
        for wl_pos, wavelength_nm in enumerate(wavelengths_nm):
            plane_path = _ome_zarr_plane_path(root, spectral_cube_pos, wl_pos)
            records.append(ImageRecord(ImageKey(wavelength_nm=float(wavelength_nm), spectral_cube_index=int(spectral_cube_index)), plane_path))
    if not records:
        raise FileNotFoundError(f"No OME-Zarr planes found in {folder}")
    acquisition_metadata = None
    acquisition_metadata_payload = attrs.get(OME_ZARR_ACQUISITION_METADATA_KEY)
    if isinstance(acquisition_metadata_payload, dict):
        try:
            acquisition_metadata, _notes = attach_pump_plan(acquisition_metadata_from_payload(acquisition_metadata_payload))
        except ValueError:
            _LOGGER.warning("Ignoring malformed acquisition metadata in %s", folder)
    return ImageDataset(folder=root, records=records, source_format="ome_zarr", acquisition_metadata=acquisition_metadata)


def load_image_array(path_str: str) -> np.ndarray:
    # A cache *hit* is not logged (testing7): it was 46 % of all log records (about 3 per Play
    # frame: the render read plus the read-ahead checks) and told nothing a miss does not (`dataset.plane_read`,
    # source=disk, with its duration). The before/after `cache_info()` comparison it needed also took the cache
    # lock twice per read and was not reliable once two threads read.
    return _load_image_array_cached(path_str)


def _read_plane_for_cache(path_str: str) -> np.ndarray:
    started = time.perf_counter()
    array = _load_image_array_uncached(path_str)
    emit_timing(
        _LOGGER, "dataset.plane_read", (time.perf_counter() - started) * 1000.0,
        file=Path(path_str).name, source="disk", mb=round(array.nbytes / 1e6, 2),
    )
    try:
        array.setflags(write=False)
    except Exception:  # noqa: BLE001 - the read-only flag is best effort
        pass
    return array


# At most 160 planes (the Image panel reads the viewed cube's other wavelengths ahead, panels/image/prefetch.py, and
# with 27 wavelengths per cube 96 held only ~3.5 cubes) and,, at most a memory budget: 160 float32 planes are 0.75 GB at
# 900x1300 but 5.3 GB at 3840x2160. Policy and measurements: plane_cache.py.
_load_image_array_cached = PlaneCache(_read_plane_for_cache)


def _load_image_array_native(path_str: str) -> np.ndarray:
    """Load an image preserving its on-disk dtype (no float32 upcast).

    Used for OME-Zarr export, where the exported array should keep the same
    bit depth as the source files instead of the float32 used for display
    and analysis math elsewhere in the app.
    """
    path = Path(path_str)
    ome_root = _ome_zarr_root(path.parent.parent if path.parent.name == OME_ZARR_ARRAY_DIRNAME else path.parent)
    if ome_root is not None and path.parent == _ome_zarr_array_dir(ome_root):
        return _read_ome_zarr_plane_by_path(path, ome_root)
    if path.suffix.lower() == RAW_SUFFIX:
        return read_raw_frame(path)
    if path.suffix.lower() in {".tif", ".tiff"} and _tifffile_imread is not None and fast_tiff_decoder_active():
        fast = _read_tiff_fast(path_str)  # the same native decoder as the float32 reader above, dtype kept
        if fast is not None:
            return fast
    if path.suffix.lower() in {".tif", ".tiff"} and _tifffile_imread is not None:
        try:
            # maxworkers=2: inter-file parallelism comes from the export worker pool;
            # giving each file more threads causes N_workers × cpu_count thread pile-up.
            return np.asarray(_tifffile_imread(path_str, maxworkers=2))
        except TypeError:
            return np.asarray(_tifffile_imread(path_str))
    try:
        with Image.open(path_str) as image:
            return np.array(image)
    except Exception:
        if _tifffile_imread is None:
            raise
        return np.asarray(_tifffile_imread(path_str))


@lru_cache(maxsize=1024)
def load_image_shape(path_str: str) -> tuple[int, int]:
    path = Path(path_str)
    ome_root = _ome_zarr_root(path.parent.parent if path.parent.name == OME_ZARR_ARRAY_DIRNAME else path.parent)
    if ome_root is not None and path.parent == _ome_zarr_array_dir(ome_root):
        return ome_zarr_pixel_grid(str(ome_root)).shape  # the measured window, as every read returns it
    if path.suffix.lower() == RAW_SUFFIX:
        header = read_raw_header(path)
        return header.height, header.width
    if path.suffix.lower() in {".tif", ".tiff"} and _tifffile_TiffFile is not None:
        try:
            with _tifffile_TiffFile(path_str) as tif:
                series = tif.series[0] if tif.series else None
                if series is not None:
                    shape = getattr(series, "shape", None)
                    if isinstance(shape, tuple) and len(shape) >= 2:
                        return int(shape[-2]), int(shape[-1])
        except Exception:  # noqa: BLE001 - tifffile cannot read it: try Pillow below
            pass
    try:
        with Image.open(path_str) as image:
            return int(image.height), int(image.width)
    except Exception:  # noqa: BLE001 - Pillow cannot read it either: decode the whole image for its shape
        return tuple(int(v) for v in load_image_array(path_str).shape[:2])
