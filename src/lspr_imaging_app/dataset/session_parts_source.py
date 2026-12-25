"""The disk side of the session-parts import (`storage/session_parts.py`): reading the source session with what can be learned about its dataset,
the record of each import, and a new session filled with an import. Every function here is a job for a worker thread (no Qt). In `dataset/` because it reads another dataset's file list (import layers).
Design: `docs/session_parts_import_design_2026-12-22.md`.

**What is known about the source's dataset** decides how ROIs can be placed: its raw image size (the rotation turns about the image
centre) and its cubes and wavelengths. In order:

1. The source is a session of the open dataset: the open dataset's facts; the same dataset.
2. A session package: its `package.json` holds the dataset's identity (image size, wavelengths), compared with the open dataset.
3. A session of another dataset folder: that dataset's file list is read (`dataset.io.load_dataset`, no pixels; one image header for the
   size) and its identity compared. A dataset that cannot be read leaves the facts unknown, said in ``dataset_note``.

**The source's pixel grid** (`pixel_grid.py`): a session made in another window of its dataset's stored planes (a file from before schema
1.26 on a padded OME-Zarr export) is moved onto its dataset's grid first (`storage/session_grid.move_session`), as opening it would, so
its positions are those the readers hand out. A package's state is taken as it is: its dataset's grid is not known.
"""

from __future__ import annotations

import json
import logging
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..atomic_files import write_json_atomic
from ..frame_naming import FrameNamingScheme
from ..progress import Cancelled
from ..storage import session_index
from ..storage.session import SessionState, SessionWriter, load_session, prepare_session, session_path
from ..pixel_grid import PixelGrid
from ..storage.session_grid import move_session, source_grid
from ..storage.session_package import read_session_package
from ..storage.session_parts import DatasetFacts
from ..version import APP_NAME, APP_VERSION
from .io import dataset_pixel_grid, load_dataset, load_image_shape
from .model import ImageDataset
from .packages import compare_identities, dataset_identity

logger = logging.getLogger(__name__)

RECORD_FILE = "imported_parts.json"
RECORD_SCHEMA_NAME = "lspri_imported_parts"
RECORD_SCHEMA_VERSION = "1.0"

Progress = Callable[[float, str], None]
Cancel = Callable[[], bool]


@dataclass(frozen=True)
class SourceRead:
    """A source session as read, with what is known about its dataset."""

    root: Path  # the session folder that was read
    label: str  # "<dataset folder> / <session label or id>", for the dialog and the record
    state: SessionState
    facts: DatasetFacts | None  # None: the source's dataset could not be read
    same_dataset: bool
    differences: tuple[str, ...]  # how its dataset differs from the open one (empty: the same, or not known)
    dataset_note: str  # why the facts are not known, or ""
    dataset_folder: Path | None  # the source's dataset folder (None: a package)
    session_id: str | None


def session_home(root: Path) -> Path:
    """The dataset folder a session folder belongs to (``<home>/sessions/<id>``)."""
    return Path(root).parent.parent


def is_package(folder: Path) -> bool:
    return (Path(folder) / "package.json").is_file()


def dataset_facts(dataset: ImageDataset, raw_shape: tuple[int, int] | None) -> DatasetFacts:
    by_cube: dict[int, set[float]] = {}
    for record in dataset.records:
        by_cube.setdefault(int(record.key.spectral_cube_index), set()).add(float(record.key.wavelength_nm))
    return DatasetFacts(raw_shape, {cube: tuple(sorted(wavelengths)) for cube, wavelengths in by_cube.items()})


def read_source(
    folder: Path,
    *,
    target_home: Path | None,
    target_identity: dict,
    target_facts: DatasetFacts,
    target_grid: PixelGrid | None = None,
    progress: Progress | None = None,
    cancelled: Cancel | None = None,
) -> SourceRead:
    """Read the session in ``folder`` (a session folder, or a session package) and learn what can be learned about its dataset.
    ``target_grid``: the open dataset's pixel grid, which a session of the same dataset is moved onto (module docstring).
    Raises `ValueError` when there is no saved session there, or when a session of the open dataset was made on stored planes of
    another size (`session_grid.check_same_planes`)."""
    report = progress or (lambda _f, _m: None)
    folder = Path(folder)
    package = read_session_package(folder) if is_package(folder) else None
    root = folder / "session" if package is not None else folder
    if not session_path(root).is_file():
        raise ValueError(f"There is no saved session in {folder}.")
    report(0.0, "Reading the session...")
    state = load_session(root, progress=lambda f, m: report(0.6 * f, m), cancelled=cancelled)
    if state is None:
        raise ValueError(f"There is no saved session in {folder}.")
    if cancelled is not None and cancelled():
        raise Cancelled()

    if package is not None:
        identity = dict(package.dataset)
        differences = tuple(compare_identities(identity, target_identity))
        shape = identity.get("plane_shape")
        facts = DatasetFacts(tuple(shape) if shape else None)
        name = package.session.get("label") or package.session.get("session_id") or folder.name
        return SourceRead(root, f"{folder.name} / {name}", state, facts, not differences, differences, "", None,
                          package.session.get("session_id"))

    home = session_home(root)
    session_id = root.name
    name = f"{home.name} / {_session_label(home, session_id)}"
    if target_home is not None and _same_folder(home, target_home):
        if target_grid is not None:
            state = _on_grid(state, target_grid, root)
        return SourceRead(root, name, state, target_facts, True, (), "", home, session_id)

    report(0.6, "Reading the source dataset's list of images...")
    note = ""
    facts: DatasetFacts | None = None
    differences: tuple[str, ...] = ()
    try:
        loaded = load_dataset(home, cancelled=cancelled)
        if not isinstance(loaded, ImageDataset) or not loaded.records:
            note = "The source dataset needs a choice to open (or has no images); its image size is not known."
        else:
            shape = load_image_shape(str(loaded.records[0].path))
            raw_shape = (int(shape[0]), int(shape[1]))
            grid = dataset_pixel_grid(loaded)
            if grid is not None and source_grid(state, grid.plane_shape).plane_shape == grid.plane_shape:
                state = _on_grid(state, grid, root)
            elif grid is not None:
                logger.warning("The source session %s was made on images of another size than its dataset's; its positions are taken as they are", root)
            facts = dataset_facts(loaded, raw_shape)
            differences = tuple(compare_identities(dataset_identity(loaded, raw_shape), target_identity))
    except Cancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - any failure to read another dataset leaves its facts unknown, said to the user
        logger.warning("The dataset of the source session %s could not be read: %s", root, exc)
        note = f"The source dataset could not be read ({exc}); its image size is not known."
    same = facts is not None and not differences
    report(1.0, "")
    return SourceRead(root, name, state, facts, same, differences, note, home, session_id)


def _on_grid(state: SessionState, grid: PixelGrid, root: Path) -> SessionState:
    """``state`` on ``grid`` (`session_grid.move_session`); the move is logged, the source's files are not touched."""
    move = move_session(state, grid)
    if move.moved:
        logger.info("Source session %s moved from pixel grid %s to %s (raw shift %s px) for the import", root, move.source, move.target, move.shift)
    for note in move.notes:
        logger.warning("Source session %s: %s", root, note)
    return move.state


def _same_folder(a: Path, b: Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return Path(a) == Path(b)


def _session_label(home: Path, session_id: str) -> str:
    try:
        record = session_index.load_session_index(home).get(session_id)
    except (OSError, ValueError, session_index.NewerIndexError):
        record = None
    return (record.label if record is not None and record.label else session_id)


# -- the record -------------------------------------------------------------------------------------------------------------


def record_path(session_root: Path) -> Path:
    """`imported_parts.json` sits in the session folder, next to `session/`: the autosave never touches it."""
    return Path(session_root) / RECORD_FILE


def append_record(session_root: Path, entry: dict) -> Path:
    """Add one import to the session's record (atomic write). An unreadable record is kept beside it, never overwritten."""
    path = record_path(session_root)
    imports: list = []
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("schema_name") != RECORD_SCHEMA_NAME:
                raise ValueError("not an imported-parts record")
            imports = list(payload.get("imports", []))
        except (OSError, ValueError, AttributeError) as exc:
            kept = path.with_name(f"{path.stem}_unreadable_{_stamp()}.json")
            logger.warning("The import record %s could not be read (%s); it is kept as %s", path, exc, kept.name)
            shutil.copy2(path, kept)
    imports.append(entry)
    write_json_atomic(path, {
        "schema_name": RECORD_SCHEMA_NAME,
        "schema_version": RECORD_SCHEMA_VERSION,
        "app_name": APP_NAME,
        "app_version": APP_VERSION,
        "created_at_utc": imports[0].get("at_utc", _now()),
        "imports": imports,
    })
    return path


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M%S")


# -- a new session ----------------------------------------------------------------------------------------------------------


def write_new_session(
    home: Path, label: str, state: SessionState, naming: FrameNamingScheme, entry: dict, cancelled: Cancel | None = None
) -> str:
    """A new session in the dataset ``home`` holding ``state``, with its import record; listed but **not** made active (the caller
    switches to it). A failure or a cancel takes the half-written session away again and restores the index."""
    home = Path(home)
    index_before = session_index.load_session_index(home)
    session_dir: Path | None = None
    try:
        record = session_index.create_session(home, label=label, activate=False)
        session_dir = session_index.session_dir_for(home, record.session_id)
        if cancelled is not None and cancelled():
            raise Cancelled()
        SessionWriter().write(session_dir, prepare_session(state, naming))
        append_record(session_dir, entry)
    except BaseException:
        try:
            if session_dir is not None:
                shutil.rmtree(session_dir, ignore_errors=True)
            session_index.save_session_index(home, index_before)
        except Exception:  # noqa: BLE001 - nothing more can be done; the log has the rest
            logger.warning("Could not take a half-written imported session in %s away again", home, exc_info=True)
        raise
    return record.session_id
