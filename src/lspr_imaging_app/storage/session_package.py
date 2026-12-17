"""The session package: one session, with the dataset's metadata, as a plain folder that can be imported again (2026-12-15). No Qt.
Design: `docs/packages_2026-12-15.md`.

**Layout** (``<dataset>_session_<id>_<UTC time>/``)::

    package.json                         format lspri_session_package 1.0: the session record, the dataset's identity, every file + SHA-256
    README.txt                           what this is and how to import it, for a person who opens the folder
    session/...                          the session folder as it is on disk (session.json, masks, analysis/scan.h5, analysis/position.h5,
                                         spectral_correction/, exports/, derived_from.json), caches left out
    dataset_metadata/acquisition_metadata.json   the metadata as loaded (camera, illumination, times, plan), re-importable
    dataset_metadata/source_files/...    the files the metadata came from (metaData.txt, measuring times, pump plan, RIs.txt, ...)

**Nothing is recalculated or converted**: every session file is copied byte for byte, so an import into the same dataset gives back
exactly the session that was packed, results included (priority 2, reproducibility).

**Import** (`install_session_package`) makes a *new* session in the open dataset and fills it from the package; it never replaces
an existing one. The maintainer approved it on 2026-12-15 as the second exception to "new sessions start blank" (the first is the
export's session carry). The package is checked first (every file's checksum); a package of *another* dataset is allowed after a
warning (the maintainer's choice), and then the results (`analysis/`, `exports/`) can be left out: they were calculated from other
images. The new session is created **without** becoming active and the caller switches to it only after everything is in; a failure
or Cancel removes the folder and its index entry again.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..progress import Cancelled
from ..version import version_string
from . import session_index
from .package_files import (
    FileEntry,
    PackageError,
    check_free_space,
    copy_with_hash,
    discard_partial,
    finish_package_folder,
    hash_file,
    new_package_folder,
    read_manifest,
    total_size,
    verify_files,
    walk_files,
    write_manifest,
)
from ..atomic_files import write_json_atomic

FORMAT_NAME = "lspri_session_package"
FORMAT_VERSION = "1.0"
SESSION_FOLDER = "session"
METADATA_FOLDER = "dataset_metadata"
SOURCE_FILES_FOLDER = f"{METADATA_FOLDER}/source_files"
METADATA_JSON = f"{METADATA_FOLDER}/acquisition_metadata.json"
RESULT_FOLDERS = ("analysis", "exports")
"""Session subfolders holding numbers calculated from the images (scan, position check, plot exports): left out on request when
the package comes from another dataset."""
IMPORT_RECORD = "imported_from.json"

ROLE_SESSION = "session"
ROLE_RESULT = "session_result"
ROLE_METADATA = "metadata"
ROLE_METADATA_SOURCE = "metadata_source"

Progress = Callable[[float, str], None]
Cancel = Callable[[], bool]

_README = """LSPR Imaging session package
============================

Session {session}, of the dataset "{dataset}", packed {created} by {app}.

session/            the session as the app keeps it (ROIs, masks, settings, analysis/scan.h5 results, ...)
dataset_metadata/   the dataset's acquisition metadata and the files it was read from
package.json        the list of every file with its size and SHA-256 checksum

To use it: open the dataset in LSPR Imaging Evaluation, then File > Import > Session Package... and pick this folder.
The images themselves are not in this package.
"""


@dataclass(frozen=True)
class SessionPackage:
    """A package read back (`read_session_package`)."""

    folder: Path
    session: dict  # session_id, label, created_at_utc of the packed session
    dataset: dict  # the source dataset's identity (`dataset/packages.py` `dataset_identity`)
    files: tuple[FileEntry, ...]
    app_version: str
    created_at_utc: str

    def session_files(self, include_results: bool) -> list[FileEntry]:
        roles = {ROLE_SESSION, ROLE_RESULT} if include_results else {ROLE_SESSION}
        return [entry for entry in self.files if entry.role in roles]

    def has_results(self) -> bool:
        return any(entry.role == ROLE_RESULT for entry in self.files)

    def describe(self) -> str:
        label = self.session.get("label") or self.session.get("session_id", "?")
        return f"session {label} of {self.dataset.get('folder_name', '?')}"


def _role_of(relative: Path) -> str:
    return ROLE_RESULT if relative.parts and relative.parts[0] in RESULT_FOLDERS else ROLE_SESSION


def _unique_names(paths: list[Path]) -> list[tuple[Path, str]]:
    """(file, name inside source_files/): two files with one name (from different folders) get a numbered prefix."""
    seen: dict[str, int] = {}
    named = []
    for path in paths:
        count = seen.get(path.name.casefold(), 0)
        seen[path.name.casefold()] = count + 1
        named.append((path, path.name if count == 0 else f"{count + 1}_{path.name}"))
    return named


def build_session_package(
    session_dir: Path,
    destination_parent: Path,
    *,
    package_name: str,
    session: dict,
    dataset: dict,
    metadata_payload: dict | None,
    metadata_files: list[Path],
    progress: Progress | None = None,
    cancelled: Cancel | None = None,
) -> Path:
    """Write the package of the session in `session_dir` to ``destination_parent / package_name`` and return that folder.

    `session`: the session record (id, label, created); `dataset`: the dataset's identity; `metadata_payload`: the acquisition
    metadata as the JSON sidecar writes it (None: none loaded); `metadata_files`: the files that metadata came from. The session's
    autosave must be flushed and no task may be writing into the session while this runs (the caller makes sure)."""
    session_dir = Path(session_dir)
    if not session_dir.is_dir():
        raise PackageError("This session has nothing saved yet (no ROIs, masks or settings): there is nothing to pack.")
    session_files = walk_files(session_dir)
    sources = [path for path in metadata_files if path.is_file()]
    needed = total_size(session_files) + total_size(sources)
    check_free_space(Path(destination_parent), needed)
    final, partial = new_package_folder(Path(destination_parent), package_name)
    done = [0]

    def advance(count: int) -> None:
        done[0] += count
        if progress is not None and needed > 0:
            progress(min(done[0] / needed, 1.0), f"Copying the session: {done[0] / 1e6:.0f} of {needed / 1e6:.0f} MB")

    try:
        entries: list[FileEntry] = []
        for source in session_files:
            relative = source.relative_to(session_dir)
            target = Path(SESSION_FOLDER) / relative
            size, digest = copy_with_hash(source, partial / target, cancelled, advance, recheck=True)  # a scan / autosave may write
            entries.append(FileEntry(target.as_posix(), size, digest, _role_of(relative)))
        for source, name in _unique_names(sources):
            target = Path(SOURCE_FILES_FOLDER) / name
            size, digest = copy_with_hash(source, partial / target, cancelled, advance)
            entries.append(FileEntry(target.as_posix(), size, digest, ROLE_METADATA_SOURCE))
        if metadata_payload is not None:
            write_json_atomic(partial / METADATA_JSON, metadata_payload)
            size, digest = hash_file(partial / METADATA_JSON)
            entries.append(FileEntry(METADATA_JSON, size, digest, ROLE_METADATA))
        if cancelled is not None and cancelled():
            raise Cancelled()
        write_manifest(
            partial, FORMAT_NAME, FORMAT_VERSION, entries,
            session=session, dataset=dataset,
            metadata_sources=[{"file": f"{SOURCE_FILES_FOLDER}/{name}", "original_path": str(path)} for path, name in _unique_names(sources)],
        )
        (partial / "README.txt").write_text(
            _README.format(
                session=session.get("label") or session.get("session_id", "?"), dataset=dataset.get("folder_name", "?"),
                created=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), app=version_string(),
            ),
            encoding="utf-8",
        )
        return finish_package_folder(partial, final)
    except BaseException:
        discard_partial(partial)
        raise


def read_session_package(folder: Path) -> SessionPackage:
    """The package in `folder`, or `PackageError` with a readable reason. Reads only `package.json` (fast; the files are checked by
    `install_session_package`)."""
    payload = read_manifest(Path(folder), FORMAT_NAME, FORMAT_VERSION)
    raw_files = payload.get("files")
    if not isinstance(raw_files, list):
        raise PackageError(f"{folder}'s package.json has no file list.")
    session = payload.get("session") if isinstance(payload.get("session"), dict) else {}
    dataset = payload.get("dataset") if isinstance(payload.get("dataset"), dict) else {}
    files = tuple(FileEntry.from_json(raw) for raw in raw_files)  # refuses a path leading outside the package
    if not any(entry.role == ROLE_SESSION for entry in files):
        raise PackageError(f"{folder} holds no session files.")
    misplaced = [entry.path for entry in files if entry.role in (ROLE_SESSION, ROLE_RESULT) and Path(entry.path).parts[0] != SESSION_FOLDER]
    if misplaced:  # an import copies these into the new session folder, relative to session/
        raise PackageError(f"{folder}'s package.json lists session files outside {SESSION_FOLDER}/: {misplaced[0]}")
    return SessionPackage(
        folder=Path(folder), session=session, dataset=dataset, files=files,
        app_version=str(payload.get("app_version", "?")), created_at_utc=str(payload.get("created_at_utc", "")),
    )


def install_session_package(
    package: SessionPackage,
    home: Path,
    *,
    label: str,
    include_results: bool,
    identity_differences: list[str],
    progress: Progress | None = None,
    cancelled: Cancel | None = None,
) -> str:
    """Make a new session in the dataset `home` from `package` and return its id. The session is listed but **not** made active
    (the caller switches to it). Every file used is checked against its checksum first: a missing or damaged file stops the import
    before anything is written. `identity_differences` (empty = same dataset) is written into the session's `imported_from.json`."""
    home = Path(home)
    wanted = package.session_files(include_results)
    needed = sum(entry.size_bytes for entry in wanted)
    done = [0]

    def advance(stage: str, weight: float, offset: float) -> Callable[[int], None]:
        def step(count: int) -> None:
            done[0] += count
            if progress is not None and needed > 0:
                progress(min(offset + weight * done[0] / needed, 1.0), f"{stage}: {done[0] / 1e6:.0f} of {needed / 1e6:.0f} MB")

        return step

    problems = verify_files(package.folder, wanted, cancelled, advance("Checking the package", 0.5, 0.0))
    if problems:
        shown = "\n".join(problems[:10]) + ("\n..." if len(problems) > 10 else "")
        raise PackageError(f"The package is incomplete or damaged; nothing was imported.\n{shown}")
    check_free_space(home, needed)
    done[0] = 0
    index_before = session_index.load_session_index(home)
    session_dir: Path | None = None
    try:
        record = session_index.create_session(home, label=label, activate=False)
        session_dir = session_index.session_dir_for(home, record.session_id)
        copy_step = advance("Copying the session", 0.5, 0.5)
        for entry in wanted:
            relative = Path(entry.path).relative_to(SESSION_FOLDER)
            copy_with_hash(package.folder / entry.path, session_dir / relative, cancelled, copy_step)
        write_json_atomic(
            session_dir / IMPORT_RECORD,
            {
                "schema_name": "lspri_session_import",
                "schema_version": "1.0",
                "imported_at_utc": datetime.now(timezone.utc).isoformat(),
                "package_folder": str(package.folder),
                "package_app_version": package.app_version,
                "package_created_at_utc": package.created_at_utc,
                "source_session": package.session,
                "source_dataset": package.dataset,
                "same_dataset": not identity_differences,
                "dataset_differences": identity_differences,
                "results_included": bool(include_results and package.has_results()),
            },
        )
        return record.session_id
    except BaseException:
        _roll_back(home, session_dir, index_before)
        raise


def _roll_back(home: Path, session_dir: Path | None, index_before: session_index.SessionIndex) -> None:
    """A half-imported session is worse than none: its folder and index entry go again (same as the session carry's roll-back)."""
    if session_dir is not None:
        shutil.rmtree(session_dir, ignore_errors=True)
    try:
        session_index.save_session_index(home, index_before)
    except OSError:
        pass


def read_import_record(session_dir: Path) -> dict | None:
    """The `imported_from.json` of a session, or None (not imported, or unreadable)."""
    try:
        return json.loads((Path(session_dir) / IMPORT_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
