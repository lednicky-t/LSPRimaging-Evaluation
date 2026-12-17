"""Where an OME-Zarr export is written, and what an interrupted one leaves behind (2026-12-17, `docs/ome_zarr_tab_audit_2026-12-17.md` B1, B2).
Pure (no Qt).

**Every export is written to a temporary sibling first** (``<name>.exporting-<pid>-<hex>.ome.zarr``) and renamed to its real name only when it
has finished, so a half-written export never carries the real name. On Cancel or an error the writer deletes the temporary folder itself. If
the app is killed or the computer loses power, the temporary folder stays: `find_interrupted` finds such folders in a parent folder so the
user can delete them (the OME-Zarr tab asks before every export into that folder).

**Whether a temporary folder is still being written** comes from its name: it holds the writing process's id. A folder is "interrupted" when
that process no longer runs, or when a process with that id started *after* the folder was made (the id was reused). Folders of the earlier
naming (``.exporting-<hex>``, before 2026-12-17) hold no id and count as interrupted.

**Replacing an export** renames the old one aside (``<name>.ome.zarr.replaced-tmp-<hex>``) before the new one takes its name, and deletes it
after. If that deletion fails, or the app stops in between, the folder stays. With the new export in place it is an old copy the user chose
to replace (offered for deletion); without it, it is **the only copy of the old export** and is never offered for deletion (the message says
how to restore it).
"""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

_OME_ZARR = ".ome.zarr"
_TEMP_RE = re.compile(r"^(?P<base>.+)\.exporting-(?:(?P<pid>\d+)-)?[0-9a-f]{8}(?P<ext>\.ome\.zarr|\.zarr)$")
_BACKUP_RE = re.compile(r"^(?P<final>.+(?:\.ome\.zarr|\.zarr))\.replaced-tmp-[0-9a-f]{8}$")
_CLOCK_SLACK_S = 2.0
"""How much later than the folder a process may have started and still be its writer (file-system and process clocks differ slightly)."""

KIND_PARTIAL = "partial"
KIND_REPLACED = "replaced"
KIND_ONLY_COPY = "only_copy"


def split_name(name: str) -> tuple[str, str]:
    """(stem, extension) of an export folder name, the extension being ``.ome.zarr`` or ``.zarr``."""
    if name.endswith(_OME_ZARR):
        return name[: -len(_OME_ZARR)], _OME_ZARR
    if name.endswith(".zarr"):
        return name[: -len(".zarr")], ".zarr"
    return name, _OME_ZARR


def free_name(parent: Path, name: str) -> str:
    """``name`` if nothing in ``parent`` has it, else the first free ``<stem>_2<ext>``, ``_3``, ... ("Keep both")."""
    if not (Path(parent) / name).exists():
        return name
    stem, ext = split_name(name)
    number = 2
    while (Path(parent) / f"{stem}_{number}{ext}").exists():
        number += 1
    return f"{stem}_{number}{ext}"


def temp_target(destination: Path) -> Path:
    """The temporary sibling an export to ``destination`` is written to. The suffix stays at the very end, so the writer's own suffix
    normalisation leaves the name alone."""
    stem, ext = split_name(destination.name)
    return destination.with_name(f"{stem}.exporting-{os.getpid()}-{uuid.uuid4().hex[:8]}{ext}")


def backup_target(destination: Path) -> Path:
    """Where the old export is moved while a replacement takes its name."""
    return destination.with_name(f"{destination.name}.replaced-tmp-{uuid.uuid4().hex[:8]}")


@dataclass(frozen=True)
class Leftover:
    """A folder an export left behind. ``kind``: `KIND_PARTIAL` (a half-written export), `KIND_REPLACED` (an old export that was replaced;
    the new one is in place) or `KIND_ONLY_COPY` (an old export moved aside whose replacement never arrived: never delete it)."""

    path: Path
    kind: str
    final_name: str  # the export's real name (where an `KIND_ONLY_COPY` folder is restored to)
    size_bytes: int

    @property
    def deletable(self) -> bool:
        return self.kind != KIND_ONLY_COPY


def _process_started_s(pid: int) -> float | None:
    """When process ``pid`` started (seconds since the epoch); None when no such process runs."""
    try:
        import psutil
    except ImportError:  # psutil is a dependency; without it nothing can be told apart, so every temporary folder counts as in use
        return 0.0
    try:
        return float(psutil.Process(pid).create_time())
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, ValueError):
        return None


def _still_written(path: Path, pid: int | None) -> bool:
    if pid is None:
        return False
    if pid == os.getpid():
        return True  # this app: an export of its own may be running (the tab never offers a running export's folder anyway)
    started = _process_started_s(pid)
    if started is None:
        return False
    try:
        made = path.stat().st_ctime  # creation time on Windows
    except OSError:
        return False
    return started <= made + _CLOCK_SLACK_S


def folder_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                pass
    return total


def find_interrupted(parent: Path) -> list[Leftover]:
    """The folders interrupted exports left in ``parent`` (not recursive). Temporary folders whose writer still runs are left out."""
    parent = Path(parent)
    try:
        entries = [entry for entry in parent.iterdir() if entry.is_dir()]
    except OSError:
        return []
    found: list[Leftover] = []
    for entry in sorted(entries):
        temp = _TEMP_RE.match(entry.name)
        if temp is not None:
            pid = int(temp["pid"]) if temp["pid"] else None
            if not _still_written(entry, pid):
                found.append(Leftover(entry, KIND_PARTIAL, temp["base"] + temp["ext"], folder_size(entry)))
            continue
        backup = _BACKUP_RE.match(entry.name)
        if backup is not None:
            final = backup["final"]
            kind = KIND_REPLACED if (parent / final).exists() else KIND_ONLY_COPY
            found.append(Leftover(entry, kind, final, folder_size(entry)))
    return found


def session_count(export: Path) -> int:
    """How many sessions an export holds (folders under ``sessions/``): what a Replace would delete with it."""
    sessions = Path(export) / "sessions"
    try:
        return sum(1 for entry in sessions.iterdir() if entry.is_dir())
    except OSError:
        return 0


def describe_size(size_bytes: int) -> str:
    if size_bytes >= 1e9:
        return f"{size_bytes / 1e9:.1f} GB"
    return f"{size_bytes / 1e6:.0f} MB" if size_bytes >= 1e6 else f"{max(size_bytes, 0) / 1e3:.0f} kB"
