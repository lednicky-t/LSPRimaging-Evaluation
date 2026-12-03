"""Find the saved sessions under a folder and say what each holds (2026-12-03; File -> Session -> Find Sessions). No Qt. **Reads only: nothing is written.**

A dataset's home folder is one that holds ``sessions/index.json`` (`storage/session_index.py`). For each one found:

* the **dataset** is described by loading it exactly as File -> Open Dataset does (`dataset.io.load_dataset`: file names, array shape and metadata, no pixels), so type,
  size, cube count and the experiment plan are the ones opening it would give;
* each **session** is read from its ``session.json`` (ROIs, groups, plan edits; the mask images are not read) and its folder is measured.

The **experiment plan length** is that of the plan as the session would show it (the measured steps with the session's edits, `plan.edits.apply_edits`): from the
start of the first step to the end of the last one, in seconds, or in cubes for a dataset without image timestamps.

Work and progress: the folder walk lists every folder once (a folder of 70,000 images is one listing; the inside of an OME-Zarr store and of a ``sessions`` folder
is not walked), then each dataset found is loaded. `search_sessions` hands over each dataset's sessions as soon as they are read, reports through ``progress`` and
raises `Cancelled` when ``cancelled()`` turns true. It runs on a plain thread (`dataset/session_search_task.py`), never on a ``QThreadPool`` (it may open OME-Zarr).
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from ..analysis.scan_store import FILE_NAME as SCAN_FILE_NAME
from ..domain.roi_links import ROLE_REFERENCE
from ..plan.clock import PlanClock, cube_at
from ..plan.edits import apply_edits
from ..plan.state import PlanEditsState
from ..progress import Cancelled, ProgressCallback
from ..storage.session import SESSION_SCHEMA_NAME, SESSION_SCHEMA_VERSION, is_newer_than_this_build, session_path
from ..storage.session_index import SessionRecord, index_path, load_session_index, session_dir_for, sessions_root
from .io import DatasetLoadChoice, load_dataset, resolve_remembered_dataset_choice
from .model import ImageDataset, compact_dataset_image_timings

logger = logging.getLogger(__name__)

TYPE_LABELS = {"image_stack": "TIFF stack", "ome_zarr": "OME-Zarr", "raw_stack": "Raw frames"}
_ZARR_MARKERS = frozenset({".zgroup", ".zarray", "zarr.json"})  # a folder holding one of these is (part of) a Zarr store: thousands of chunk folders, no sessions
_OWN_FOLDERS = frozenset({"sessions", "analysis"})  # what the app writes beside the images: not part of the dataset's size
_REPORT_EVERY_S = 0.2


@dataclass(frozen=True)
class DatasetFacts:
    type_label: str = ""  # "" when no dataset was found
    data_folder: Path | None = None
    images: int = 0
    cubes: int = 0
    wavelengths: int = 0
    wavelength_span_nm: tuple[float, float] | None = None
    data_bytes: int | None = None  # the image files on disk
    recorded_s: float | None = None  # first to last image; None without timestamps
    problem: str = ""  # why the dataset could not be described


@dataclass(frozen=True)
class PlanFacts:
    known: bool = True  # False: the dataset was not found, so the measured steps are not known
    steps: int = 0
    seconds: float | None = None  # first step's start to last step's end; None when counted in cubes or without steps
    cubes: int | None = None  # the same length in cubes, for a dataset without timestamps
    notes: tuple[str, ...] = ()  # the steps' notes in time order


@dataclass(frozen=True)
class FoundSession:
    home: Path
    record: SessionRecord
    active: bool  # the one that opens with the dataset
    saved_unix_s: float | None  # when session.json was last written; None: never saved
    session_bytes: int
    has_scan: bool
    rois: int | None  # sample ROIs; None: the session file could not be read
    reference_rois: int
    group_names: tuple[str, ...] | None
    masks: int
    dataset: DatasetFacts
    plan: PlanFacts
    problem: str = ""  # about the session file


@dataclass(frozen=True)
class SearchReport:
    root: Path
    folders: int  # folders listed
    datasets: int  # folders with sessions
    sessions: int
    problems: tuple[str, ...] = ()  # folders and session lists that could not be read


def _is_link(entry: os.DirEntry) -> bool:
    junction = getattr(entry, "is_junction", None)  # Windows junctions: following one can walk a loop
    return entry.is_symlink() or bool(junction is not None and junction())


def _walk(root: Path, problems: list[str], cancelled: Callable[[], bool], listed: Callable[[int], None]) -> Iterator[Path]:
    """Every folder under `root` (itself included) that holds ``sessions/index.json``, in name order, depth first."""
    pending = [root]
    folders = 0
    while pending:
        if cancelled():
            raise Cancelled()
        folder = pending.pop()
        subfolders: list[str] = []
        zarr = False
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name in _ZARR_MARKERS:
                        zarr = True
                    elif entry.is_dir(follow_symlinks=False) and not _is_link(entry):
                        subfolders.append(entry.name)
        except OSError as exc:
            problems.append(f"{folder}: not read ({exc.strerror or exc})")
            continue
        folders += 1
        listed(folders)
        if "sessions" in subfolders and index_path(folder).is_file():
            subfolders.remove("sessions")
            yield folder
        if not zarr:
            pending.extend(folder / name for name in sorted(subfolders, reverse=True))


def _folder_bytes(folder: Path, cancelled: Callable[[], bool], skip_top: frozenset[str] = frozenset()) -> int:
    total = 0
    pending = [folder]
    while pending:
        if cancelled():
            raise Cancelled()
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        if not (current == folder and entry.name in skip_top) and not _is_link(entry):
                            pending.append(Path(entry.path))
                    else:
                        total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return total


def _data_bytes(dataset: ImageDataset, cancelled: Callable[[], bool]) -> int | None:
    """The size of the image data: the whole store for OME-Zarr, else the image files of the dataset (one listing, which on Windows carries the sizes)."""
    if dataset.is_ome_zarr:
        return _folder_bytes(dataset.folder, cancelled, skip_top=_OWN_FOLDERS)
    names = {record.path.name for record in dataset.records}
    try:
        with os.scandir(dataset.folder) as entries:
            return sum(entry.stat().st_size for entry in entries if entry.name in names)
    except OSError:
        return None


def _plan_facts(dataset: ImageDataset | None, edits: PlanEditsState) -> tuple[PlanFacts, float | None]:
    """(the plan as the session shows it, the recording time in seconds). The clock is made as `ExperimentPlanModule.clock` makes it."""
    if dataset is None:
        return PlanFacts(known=False), None
    compact = compact_dataset_image_timings(dataset)  # first: it may replace the metadata object
    metadata = dataset.acquisition_metadata
    cubes = list(dataset.spectral_cube_indices)
    if not cubes:
        return PlanFacts(known=False), None
    ends = [compact.latest_ms_by_cube[cube] for cube in cubes if cube in compact.latest_ms_by_cube]
    end = max(ends) + 1 if ends and metadata is not None else None
    recorded = None
    if end is None:
        clock = PlanClock.counting_cubes(cubes)
    else:
        starts = [compact.earliest_ms_by_cube.get(cube) for cube in cubes]
        clock = PlanClock.timed(cubes, starts, end)
        known = [start for start in starts if start is not None]
        recorded = (end - min(known)) / 1000.0 if known else None
    steps = apply_edits(None if metadata is None else metadata.plan, edits, clock).steps
    if not steps:
        return PlanFacts(), recorded
    first, last = min(step.start_unix_ms for step in steps), max(step.end_unix_ms for step in steps)
    notes = tuple(step.label for step in steps)
    if clock.by_cube:
        return PlanFacts(steps=len(steps), cubes=cube_at(last) - cube_at(first), notes=notes), recorded
    return PlanFacts(steps=len(steps), seconds=(last - first) / 1000.0, notes=notes), recorded


def _load(home: Path, say: Callable[[str], None], cancelled: Callable[[], bool]) -> tuple[ImageDataset | None, str, str]:
    """(the dataset of `home`, what to add to its type, the problem). Where the folder holds several datasets: the one picked there last, else the first."""
    try:
        result = load_dataset(home, progress=lambda _fraction, message: say(message), cancelled=cancelled)
    except Cancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - one unreadable dataset must not end the search; it is said in its rows
        logger.warning("Find Sessions: the dataset of %s could not be read", home, exc_info=True)
        return None, "", str(exc)
    if not isinstance(result, DatasetLoadChoice):
        return result, "", ""
    dataset = resolve_remembered_dataset_choice(result) or result.candidates[0]
    if result.acquisition_metadata is not None:
        dataset.acquisition_metadata = result.acquisition_metadata
    return dataset, f" (1 of {len(result.candidates)}: {dataset.folder.name})", ""


def _read_session(path: Path) -> tuple[dict | None, str]:
    """(the session file's content, the problem). A missing file is a session that was never saved: ({}, "")."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, ""
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"the session file could not be read: {exc}"
    try:
        payload = json.loads(text)
    except ValueError as exc:
        return None, f"the session file is damaged: {exc}"
    if not isinstance(payload, dict) or payload.get("schema_name") != SESSION_SCHEMA_NAME:
        return None, "the session file is not a session of this app"
    version = str(payload.get("schema_version", "0.0"))
    if version.split(".")[0] != SESSION_SCHEMA_VERSION.split(".")[0]:
        return None, f"session format {version}: this version of the app cannot open it"
    if is_newer_than_this_build(version):
        return payload, f"saved by a newer version of the app (format {version}): it opens without what is new, and is not saved over"
    return payload, ""


def _block(payload: dict, key: str) -> dict:
    value = payload.get(key)
    return value if isinstance(value, dict) else {}


def _dicts(value: object) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def describe_home(home: Path, say: Callable[[str], None] = lambda _message: None, cancelled: Callable[[], bool] = lambda: False) -> list[FoundSession]:
    """Every session of the dataset whose home is `home`. Raises `ValueError` / `OSError` when its session list cannot be read."""
    index = load_session_index(home)
    if not index.sessions:
        return []
    dataset, extra, problem = _load(home, say, cancelled)
    facts_by_dataset: dict = {}
    if dataset is not None:
        facts_by_dataset = dict(
            type_label=TYPE_LABELS.get(dataset.source_format, dataset.source_format) + extra,
            data_folder=dataset.folder,
            images=len(dataset.records),
            cubes=len(dataset.spectral_cube_indices),
            wavelengths=len(dataset.wavelengths_nm),
            wavelength_span_nm=(min(dataset.wavelengths_nm), max(dataset.wavelengths_nm)) if dataset.wavelengths_nm else None,
            data_bytes=_data_bytes(dataset, cancelled),
        )
    found: list[FoundSession] = []
    for record in index.sessions:
        if cancelled():
            raise Cancelled()
        folder = session_dir_for(home, record.session_id)
        path = session_path(folder)
        payload, session_problem = _read_session(path)
        if not folder.is_dir():
            session_problem = session_problem or "never saved"
        try:
            saved = path.stat().st_mtime
        except OSError:
            saved = None
        readable = payload is not None
        payload = payload or {}
        roi_block = _block(payload, "roi")
        rois = _dicts(roi_block.get("rois"))
        references = sum(roi.get("role") == ROLE_REFERENCE for roi in rois)
        groups = tuple(str(group.get("name") or f"group {group.get('group_id', '?')}") for group in _dicts(roi_block.get("groups")))
        try:
            plan, recorded = _plan_facts(dataset, PlanEditsState.from_payload(payload.get("plan")))
        except Exception:  # noqa: BLE001 - a plan that cannot be read leaves the rest of the row
            logger.warning("Find Sessions: the experiment plan of %s could not be read", folder, exc_info=True)
            plan, recorded = PlanFacts(known=False), None
        changes = _block(payload, "mask").get("changes")
        found.append(
            FoundSession(
                home=home, record=record, active=record.session_id == index.active_session_id, saved_unix_s=saved,
                session_bytes=_folder_bytes(folder, cancelled) if folder.is_dir() else 0,
                has_scan=(folder / "analysis" / SCAN_FILE_NAME).is_file(),
                rois=len(rois) - references if readable else None, reference_rois=references,
                group_names=groups if readable else None, masks=len(changes) if isinstance(changes, list) else 0,
                dataset=DatasetFacts(**facts_by_dataset, recorded_s=recorded, problem=problem), plan=plan, problem=session_problem,
            )
        )
    return found


def search_sessions(
    root: Path,
    found: Callable[[list[FoundSession]], None],
    *,
    progress: ProgressCallback | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> SearchReport:
    """Every session under `root`; `found(rows)` gets each dataset's sessions as soon as they are read. The fraction of ``progress`` is -1 (unknown: the number of
    folders is not known before they are walked)."""
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"Folder not found: {root}")
    stop = cancelled or (lambda: False)
    problems: list[str] = []
    counts = {"folders": 0, "datasets": 0, "sessions": 0}
    last = [0.0]

    def say(what: str, *, now: bool = False) -> None:
        if progress is None or (not now and time.monotonic() - last[0] < _REPORT_EVERY_S):
            return
        last[0] = time.monotonic()
        progress(-1.0, f"{counts['sessions']} sessions found in {counts['folders']} folders · {what}")

    def listed(folders: int) -> None:
        counts["folders"] = folders
        say("searching")

    say(f"searching {root.name}", now=True)
    for home in _walk(root, problems, stop, listed):
        say(f"reading {home.name}", now=True)
        try:
            rows = describe_home(home, lambda message, name=home.name: say(f"{name}: {message}"), stop)
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - one damaged dataset must not end the search
            logger.warning("Find Sessions: the sessions of %s could not be read", home, exc_info=True)
            problems.append(f"{sessions_root(home)}: not read ({exc})")
            continue
        if rows:
            counts["datasets"] += 1
            counts["sessions"] += len(rows)
            found(rows)
    return SearchReport(root, counts["folders"], counts["datasets"], counts["sessions"], tuple(problems))
