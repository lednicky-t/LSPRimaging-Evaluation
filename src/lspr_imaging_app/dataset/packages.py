"""What belongs to a dataset, how two datasets are told apart, and the dataset package (2026-12-15). No Qt.
Design: `docs/packages_2026-12-15.md`.

**Dataset identity** (`dataset_identity`) is a short description that two copies of the same run share and two different runs do
not: format, raw image size, the (cube, wavelength) images, the image file names and the run's start time. It reads no pixels (one
image header for the size). It is deliberately not a checksum of every image: that would read the whole dataset (tens of GB) just to
open an import dialog. A session imported into a dataset with a different identity gets a warning (`compare_identities` says what
differs); a renamed or moved folder is still the same dataset.

**The dataset package** (`build_dataset_package`) is the images **byte for byte** plus every session, the app's saved state and the
files the metadata was read from, so everything in it, results included, stays valid: no pixel is resampled (unlike the OME-Zarr
export, whose rotated / cropped pixels need a re-scan). Only the files that make up *this* dataset are taken, never the rest of its
folder (another run, a MATLAB folder, an OME-Zarr export saved beside the images). Each file keeps its path relative to the common
base folder of all of them, so the copy's ``open_folder`` (the copy of the folder the dataset was opened from) finds its images,
metadata, RIs.txt and sessions exactly like the original does.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from lspr_core import ImagingAcquisitionMetadata

from ..io.evaluation_results_csv import find_evaluation_results_csv
from ..io.legacy_metadata import find_legacy_metadata_files
from ..io.pump_plan import find_pump_plan_csv
from ..plan.refractive_index import find_ri_file
from ..progress import Cancelled
from ..storage.package_files import (
    FileEntry,
    PackageError,
    check_free_space,
    copy_with_hash,
    discard_partial,
    finish_package_folder,
    new_package_folder,
    utc_stamp,
    walk_files,
    write_manifest,
)
from ..storage.session_index import sessions_root
from .io import experimental_data_dir, find_native_imaging_measurement_file
from .model import ImageDataset

FORMAT_NAME = "lspri_dataset_package"
FORMAT_VERSION = "1.0"

ROLE_IMAGES = "images"
ROLE_METADATA_SOURCE = "metadata_source"
ROLE_APP_STATE = "app_state"  # <home>/analysis: the saved metadata sidecar (and the old app's files, when there)
ROLE_SESSION = "session"

_IDENTITY_LABELS = {
    "format": "format",
    "plane_shape": "image size (height, width)",
    "image_count": "number of images",
    "cube_count": "number of cubes",
    "wavelengths_nm": "wavelengths",
    "images_sha256": "the (cube, wavelength) images",
    "file_names_sha256": "image file names",
    "started_at_utc": "acquisition start time",
}

Progress = Callable[[float, str], None]
Cancel = Callable[[], bool]


# -- identity ---------------------------------------------------------------------------------------------------------------


def _digest(lines: list[str]) -> str:
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _relative_name(path: Path, folder: Path) -> str:
    try:
        return Path(os.path.relpath(path, folder)).as_posix()
    except ValueError:  # another drive
        return path.name


def dataset_identity(dataset: ImageDataset, plane_shape: tuple[int, int] | None, metadata: ImagingAcquisitionMetadata | None = None) -> dict:
    """The identity described in the module docstring, as plain JSON data. `plane_shape`: the raw image size
    (`DatasetModule.raw_plane_shape`); `metadata`: the loaded acquisition metadata (default: the dataset's own)."""
    metadata = metadata if metadata is not None else dataset.acquisition_metadata
    keys = sorted((record.key.spectral_cube_index, float(record.key.wavelength_nm)) for record in dataset.records)
    cubes = dataset.spectral_cube_indices
    return {
        "folder_name": dataset.home.name,
        "format": str(dataset.source_format),
        "plane_shape": list(plane_shape) if plane_shape is not None else None,
        "image_count": len(dataset.records),
        "cube_count": len(cubes),
        "first_cube": cubes[0] if cubes else None,
        "last_cube": cubes[-1] if cubes else None,
        "wavelengths_nm": [float(wl) for wl in dataset.wavelengths_nm],
        "images_sha256": _digest([f"{cube}:{wl!r}" for cube, wl in keys]),
        "file_names_sha256": _digest(sorted(_relative_name(record.path, dataset.folder) for record in dataset.records)),
        "started_at_utc": metadata.started_at_utc if metadata is not None else None,
    }


def compare_identities(packed: dict, current: dict) -> list[str]:
    """One readable line per difference between two identities (empty: the same dataset). The folder name is not compared
    (a copy may be renamed); a field missing on either side is not counted as a difference."""
    differences = []
    for key, label in _IDENTITY_LABELS.items():
        a, b = packed.get(key), current.get(key)
        if a is None or b is None or a == b:
            continue
        if key.endswith("sha256"):
            differences.append(f"{label} differ")
        elif key == "wavelengths_nm":
            differences.append(f"{label}: {len(a)} in the package, {len(b)} here" if len(a) != len(b) else f"{label} differ")
        else:
            differences.append(f"{label}: {a} in the package, {b} here")
    return differences


# -- which files belong to the dataset --------------------------------------------------------------------------------------


def metadata_source_files(dataset: ImageDataset) -> list[Path]:
    """The files the acquisition metadata, plan and RIs come from, found the same way loading finds them (from the folder the
    dataset was opened from, and from the images' own folder): Experimental_data/, the native measurement file, the
    measuring-times / metaData.txt pair, the pump-plan CSV, EvaluationResults.csv and RIs.txt. Sorted, no duplicates."""
    found: set[Path] = set()
    for folder in dict.fromkeys((dataset.home, dataset.folder)):
        extra = experimental_data_dir(folder)
        if extra.is_dir():
            found.update(path for path in extra.iterdir() if path.is_file())
        native = find_native_imaging_measurement_file(folder)
        if native is not None:
            found.add(native)
        pair = find_legacy_metadata_files(folder)
        if pair is not None:
            found.update(pair)
        for finder in (find_pump_plan_csv, find_evaluation_results_csv):
            path = finder(folder)
            if path is not None:
                found.add(path)
    ri = find_ri_file(dataset.home)
    if ri is not None:
        found.add(ri)
    return sorted(path.resolve() for path in found)


def dataset_files(dataset: ImageDataset, cancelled: Cancel | None = None) -> list[tuple[Path, str]]:
    """Every file of the dataset with its role, sorted by path: the images (every file of an OME-Zarr folder; the image files of a
    TIFF stack or raw frames), the metadata sources, ``<home>/analysis`` and ``<home>/sessions``. A file is listed once (the first
    role wins in that order, except that session files inside an OME-Zarr folder count as session files)."""
    roles: dict[Path, str] = {}
    sessions = sessions_root(dataset.home).resolve()
    for path in walk_files(sessions) if sessions.is_dir() else []:
        roles[path.resolve()] = ROLE_SESSION
    if cancelled is not None and cancelled():
        raise Cancelled()
    if dataset.is_ome_zarr:
        images = walk_files(dataset.folder)
    else:
        images = [record.path for record in dataset.records]
    for path in images:
        roles.setdefault(Path(path).resolve(), ROLE_IMAGES)
    if cancelled is not None and cancelled():
        raise Cancelled()
    for path in metadata_source_files(dataset):
        roles.setdefault(path, ROLE_METADATA_SOURCE)
    state = (dataset.home / "analysis").resolve()
    for path in walk_files(state) if state.is_dir() else []:
        roles.setdefault(path.resolve(), ROLE_APP_STATE)
    return sorted(roles.items())


@dataclass(frozen=True)
class DatasetPackageResult:
    folder: Path  # the package
    open_folder: Path  # the folder inside it to open in the app
    file_count: int
    size_bytes: int


def build_dataset_package(
    dataset: ImageDataset,
    destination_parent: Path,
    *,
    identity: dict,
    sessions: list[dict],
    progress: Progress | None = None,
    cancelled: Cancel | None = None,
) -> DatasetPackageResult:
    """Copy the dataset (`dataset_files`) into ``destination_parent / <home name>_package_<UTC time>`` and write its `package.json`.
    `sessions`: the session records (for the manifest only). The destination may not lie inside the dataset (the copy would copy
    itself). Free space is checked before the first byte is written. Autosave must be flushed and no task writing (the caller)."""
    say = progress or (lambda _fraction, _message: None)
    say(0.0, "Listing the dataset's files...")
    files = dataset_files(dataset, cancelled)
    if not files:
        raise PackageError("The dataset has no files to copy.")
    home = dataset.home.resolve()
    base = Path(os.path.commonpath([str(path.parent) for path, _role in files] + [str(home)]))
    destination_parent = Path(destination_parent).resolve()
    if destination_parent == base or base in destination_parent.parents:
        raise PackageError(
            f"Pick a folder outside {base}: the package would be written into the dataset it copies."
        )
    sizes = [path.stat().st_size for path, _role in files]
    needed = sum(sizes)
    check_free_space(destination_parent, needed)
    final, partial = new_package_folder(destination_parent, f"{dataset.home.name}_package_{utc_stamp()}")
    done = [0]

    def advance(count: int) -> None:
        done[0] += count
        if needed > 0:
            say(min(done[0] / needed, 1.0), f"Copying the dataset: {done[0] / 1e9:.2f} of {needed / 1e9:.2f} GB")

    # The files the app writes itself (sessions: scan, autosave; <home>/analysis) are copied first, while the autosave still holds off
    # (`MAX_HOLD_S`), and re-checked after the copy (`copy_with_hash(recheck=True)`); the images and metadata files are only read.
    written_by_app = (ROLE_SESSION, ROLE_APP_STATE)
    order = sorted(files, key=lambda item: (item[1] not in written_by_app, item[0]))
    try:
        entries: list[FileEntry] = []
        for path, role in order:
            relative = path.relative_to(base)
            size, digest = copy_with_hash(path, partial / relative, cancelled, advance, recheck=role in written_by_app)
            entries.append(FileEntry(relative.as_posix(), size, digest, role))
        entries.sort(key=lambda entry: entry.path)  # package.json lists the files by path, whatever order they were copied in
        open_relative = home.relative_to(base).as_posix() if home != base else "."
        write_manifest(
            partial, FORMAT_NAME, FORMAT_VERSION, entries,
            open_folder=open_relative,
            source_folder=str(home),
            dataset=identity,
            sessions=sessions,
            total_bytes=needed,
        )
        (partial / "README.txt").write_text(
            "LSPR Imaging dataset package\n============================\n\n"
            f"A byte-for-byte copy of the dataset {dataset.home.name} with all its sessions and metadata.\n"
            f"Open this folder in LSPR Imaging Evaluation (File > Open Dataset...): {open_relative}\n"
            "package.json lists every file with its size and SHA-256 checksum.\n",
            encoding="utf-8",
        )
        finish_package_folder(partial, final)
    except BaseException:
        discard_partial(partial)
        raise
    return DatasetPackageResult(final, final / open_relative, len(entries), needed)
