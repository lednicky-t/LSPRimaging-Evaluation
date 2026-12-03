"""One "Import metadata..." entry point that accepts any mix of recognized
acquisition-metadata files - a legacy `measureing_times.csv`, a legacy
`metaData.txt`, a pump-plan CSV (the per-step pump/valve settings, see `io/pump_plan.py`), a raw-frame run's
`EvaluationResults.csv` (see `io/evaluation_results_csv.py`), a native
`lspr_measurement` v6.4 HDF5 file, or a previously exported `acquisition_metadata.json` sidecar (see
`storage/workspace.py`) -
and figures out from each file's actual content (not its name or extension)
which importer it belongs to. This is what lets the GUI's file dialog just
say "pick your metadata file(s)" instead of asking the user to know which
importer to use.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from lspr_core import ImagingAcquisitionMetadata
from lspr_io import is_imaging_measurement_file, is_pump_plan_csv, read_imaging_acquisition_metadata

from lspr_imaging_app.io.evaluation_results_csv import import_evaluation_results_metadata, is_evaluation_results_csv
from lspr_imaging_app.io.legacy_metadata import import_legacy_imaging_metadata
from lspr_imaging_app.io.pump_plan import attach_pump_plan
from lspr_imaging_app.storage.workspace import ACQUISITION_METADATA_SCHEMA_NAME, load_acquisition_metadata_sidecar

CLASSIFICATION_LEGACY_CSV = "legacy_csv"
CLASSIFICATION_LEGACY_TXT = "legacy_txt"
CLASSIFICATION_NATIVE_HDF5 = "native_hdf5"
CLASSIFICATION_SIDECAR_JSON = "sidecar_json"
CLASSIFICATION_PUMP_PLAN_CSV = "pump_plan_csv"
CLASSIFICATION_EVALUATION_CSV = "evaluation_results_csv"
CLASSIFICATION_UNKNOWN = "unknown"

_KIND_LABELS = {
    CLASSIFICATION_NATIVE_HDF5: "native measurement file",
    CLASSIFICATION_SIDECAR_JSON: "exported metadata file",
    CLASSIFICATION_EVALUATION_CSV: "evaluation-results file",
}


def classify_metadata_file(path: Path) -> str:
    """Sniff *path*'s actual content to decide which importer it belongs to.

    Extension is used only to pick which parser to try (HDF5 vs JSON vs
    text), never to decide "this is a metadata file" on its own - a renamed
    or oddly-extensioned file is still recognized as long as its content
    matches.
    """
    if not path.is_file():
        return CLASSIFICATION_UNKNOWN

    suffix = path.suffix.lower()
    if suffix in (".h5", ".hdf5"):
        return CLASSIFICATION_NATIVE_HDF5 if is_imaging_measurement_file(path) else CLASSIFICATION_UNKNOWN

    if suffix == ".json":
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return CLASSIFICATION_UNKNOWN
        if isinstance(payload, dict) and payload.get("schema_name") == ACQUISITION_METADATA_SCHEMA_NAME:
            return CLASSIFICATION_SIDECAR_JSON
        return CLASSIFICATION_UNKNOWN

    if is_pump_plan_csv(path):
        return CLASSIFICATION_PUMP_PLAN_CSV

    if is_evaluation_results_csv(path):  # header row only: this file can be over 100 MB
        return CLASSIFICATION_EVALUATION_CSV

    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:2000]
    except OSError:
        return CLASSIFICATION_UNKNOWN
    first_line = head.splitlines()[0].lower() if head else ""
    if "measuring time" in first_line and "image" in first_line:
        return CLASSIFICATION_LEGACY_CSV
    if "Date and time:" in head and "Wavelength and exposure time camera" in head:
        return CLASSIFICATION_LEGACY_TXT
    return CLASSIFICATION_UNKNOWN


@dataclass(slots=True)
class MetadataImportResult:
    metadata: ImagingAcquisitionMetadata
    notes: list[str] = field(default_factory=list)


def _apply_plan(metadata: ImagingAcquisitionMetadata, plan_paths: list[Path], notes: list[str]) -> ImagingAcquisitionMetadata:
    """Attach the experiment steps: joined with the chosen pump-plan CSV when one was selected, else built from the
    measured notes if the metadata has no steps yet. A plan file that cannot be read stops the import (the
    ValueError names the line)."""
    chosen, *extra = plan_paths or [None]
    notes.extend(f"Skipped extra pump-plan file (only one is used): {path.name}" for path in extra)
    updated, plan_notes = attach_pump_plan(metadata, chosen)
    notes.extend(plan_notes)
    return updated


def import_metadata_files(
    paths: list[Path], base_metadata: ImagingAcquisitionMetadata | None = None
) -> MetadataImportResult:
    """Classify every path in *paths* and import whichever are recognized
    into one `ImagingAcquisitionMetadata` - any mix of legacy CSV/TXT, a
    native HDF5 file, or a sidecar JSON export, in any combination. Returns
    the merged metadata plus a human-readable note per file (what was
    loaded, skipped, or ignored) for the caller to show the user.

    A pump-plan CSV needs measured step changes to be placed in time: select it together with the measuring-times
    file, a sidecar or a native file, or pass the already loaded metadata as *base_metadata* (the plan is then
    attached to it and nothing else changes).

    Raises ValueError if none of *paths* are recognized, or a pump-plan file is the only one and there is no
    *base_metadata*.
    """
    by_kind: dict[str, list[Path]] = {
        CLASSIFICATION_LEGACY_CSV: [],
        CLASSIFICATION_LEGACY_TXT: [],
        CLASSIFICATION_NATIVE_HDF5: [],
        CLASSIFICATION_SIDECAR_JSON: [],
        CLASSIFICATION_PUMP_PLAN_CSV: [],
        CLASSIFICATION_EVALUATION_CSV: [],
        CLASSIFICATION_UNKNOWN: [],
    }
    for path in paths:
        by_kind[classify_metadata_file(path)].append(path)

    notes: list[str] = [f"Skipped (not a recognized metadata file): {path.name}" for path in by_kind[CLASSIFICATION_UNKNOWN]]

    # A native file or a previous export is already a complete,
    # self-contained ImagingAcquisitionMetadata - use it outright rather
    # than trying to merge it with partial legacy data selected alongside it.
    readers = {
        CLASSIFICATION_SIDECAR_JSON: load_acquisition_metadata_sidecar,
        CLASSIFICATION_NATIVE_HDF5: read_imaging_acquisition_metadata,
        CLASSIFICATION_EVALUATION_CSV: import_evaluation_results_metadata,
    }
    for kind, reader in readers.items():
        candidates = by_kind[kind]
        if not candidates:
            continue
        chosen, *extra = candidates
        notes.extend(f"Skipped extra {_KIND_LABELS[kind]} (only one is used): {path.name}" for path in extra)
        metadata = reader(chosen)
        if metadata is None:
            notes.append(f"Could not read {chosen.name} as imaging acquisition metadata.")
            continue
        # Anything else that was selected alongside the winner is ignored,
        # including a file of the *other* winner-eligible kind (e.g. both a
        # sidecar JSON and a native HDF5 file picked together) - not just the
        # legacy CSV/TXT candidates, so nothing is silently dropped without
        # a note.
        other_reader_candidates = [path for other_kind in readers if other_kind != kind for path in by_kind[other_kind]]
        notes.extend(
            f"Ignored (a {_KIND_LABELS[kind]} was also selected): {path.name}"
            for path in by_kind[CLASSIFICATION_LEGACY_CSV] + by_kind[CLASSIFICATION_LEGACY_TXT] + other_reader_candidates
        )
        notes.append(f"Loaded from {chosen.name}.")
        metadata = _apply_plan(metadata, by_kind[CLASSIFICATION_PUMP_PLAN_CSV], notes)
        return MetadataImportResult(metadata=metadata, notes=notes)

    csv_candidates = by_kind[CLASSIFICATION_LEGACY_CSV]
    txt_candidates = by_kind[CLASSIFICATION_LEGACY_TXT]
    if not csv_candidates and not txt_candidates:
        if by_kind[CLASSIFICATION_PUMP_PLAN_CSV] and base_metadata is not None:
            metadata = _apply_plan(base_metadata, by_kind[CLASSIFICATION_PUMP_PLAN_CSV], notes)
            return MetadataImportResult(metadata=metadata, notes=notes)
        if by_kind[CLASSIFICATION_PUMP_PLAN_CSV]:
            raise ValueError(
                "A pump-plan file needs the measuring times to place its steps in time. Select it together with "
                "measureing_times.csv, or import it into a dataset that already has them."
            )
        raise ValueError("None of the selected files were recognized as acquisition metadata.")

    csv_path, *extra_csv = csv_candidates or [None]
    txt_path, *extra_txt = txt_candidates or [None]
    notes.extend(f"Skipped extra measuring-times file (only one is used): {path.name}" for path in extra_csv)
    notes.extend(f"Skipped extra metaData.txt file (only one is used): {path.name}" for path in extra_txt)

    metadata = import_legacy_imaging_metadata(csv_path, txt_path)
    if csv_path is not None and txt_path is None:
        notes.append(
            f"Loaded timing/comments from {csv_path.name} - no metaData.txt selected, "
            "so times are relative to acquisition start, not an absolute date."
        )
    elif txt_path is not None and csv_path is None:
        notes.append(f"Loaded camera/illumination settings from {txt_path.name} - no measuring-times file selected.")
    else:
        notes.append(f"Loaded from {csv_path.name} + {txt_path.name}.")
    metadata = _apply_plan(metadata, by_kind[CLASSIFICATION_PUMP_PLAN_CSV], notes)
    return MetadataImportResult(metadata=metadata, notes=notes)
