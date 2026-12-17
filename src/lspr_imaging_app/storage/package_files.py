"""File helpers shared by the session package and the dataset package (2026-12-15). No Qt. Design: `docs/packages_2026-12-15.md`.

Both packages are **plain folders** (the maintainer's choice, 2026-12-15: easier to look into than a zip, and the HDF5 files would not
shrink in one) with a `package.json` at the top that lists every file with its size and SHA-256 checksum. The checksum is worked out
while the file is copied (each block is hashed as it passes through), so it costs no extra read; it lets a package be checked later
(an import checks it before anything is used).

**Writing is all-or-nothing.** A package is written into `<name>.partial` and renamed to `<name>` only when every file is in; a failure
or Cancel removes the `.partial` folder (made by this code a moment earlier, never anything of the user's). The sources are only read.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

from ..progress import Cancelled
from ..version import APP_NAME, APP_VERSION
from ..atomic_files import write_json_atomic

MANIFEST_NAME = "package.json"
PARTIAL_SUFFIX = ".partial"
_BLOCK_BYTES = 8 * 1024 * 1024
_FREE_SPACE_MARGIN_BYTES = 256 * 1024 * 1024  # left free on the destination drive after the package is in
CACHE_FILE_NAMES = frozenset({"sensorgram_traces.npz"})
"""Files the app rebuilds by itself (`analysis/trace_disk_cache.py`): never packed, they are not part of the result."""

Cancel = Callable[[], bool]
BytesDone = Callable[[int], None]


class PackageError(Exception):
    """A package that cannot be written or read, with a message for the user."""


@dataclass(frozen=True)
class FileEntry:
    """One packed file: its path inside the package (forward slashes), its size, its SHA-256 and what it is (`role`)."""

    path: str
    size_bytes: int
    sha256: str
    role: str

    def as_json(self) -> dict:
        return {"path": self.path, "size_bytes": self.size_bytes, "sha256": self.sha256, "role": self.role}

    @classmethod
    def from_json(cls, raw: object) -> "FileEntry":
        """One entry of a `package.json`, checked: a path that could lead outside the package, or a size that is not a whole number,
        is refused with `PackageError` (the file list is read from disk and may be damaged or edited by hand)."""
        if not isinstance(raw, dict) or not isinstance(raw.get("path"), str):
            raise PackageError("The package's file list has an entry without a path.")
        path = check_inside_path(raw["path"])
        try:
            size = int(raw.get("size_bytes", -1))
        except (TypeError, ValueError):
            raise PackageError(f"The package's file list gives {path} a size that is not a number: {raw.get('size_bytes')!r}.") from None
        return cls(path, size, str(raw.get("sha256", "")), str(raw.get("role", "")))


def check_inside_path(path: str) -> str:
    """`path` if it is a plain relative path that stays inside the package folder, else `PackageError`. Refused: an absolute path,
    a drive (``C:``), ``..`` anywhere, an empty path and a ``:`` (a Windows alternate data stream). Both ``/`` and ``\\`` count as
    separators (`PureWindowsPath`), so ``session\\..\\x`` is caught the same as ``session/../x``."""
    parts = PureWindowsPath(path).parts
    if (
        not path.strip()
        or PureWindowsPath(path).drive
        or PureWindowsPath(path).root
        or any(part in ("", ".", "..") or ":" in part for part in parts)
    ):
        raise PackageError(f"The package's file list holds a path that would lead outside the package: {path!r}. Nothing was imported.")
    return path


def is_skipped(path: Path) -> bool:
    """Caches and half-written temporary files (`atomic_files`' `.<name>.<random>.tmp`) are never packed."""
    name = path.name
    return name in CACHE_FILE_NAMES or name.endswith(".tmp") or name.startswith(".")


def walk_files(folder: Path) -> list[Path]:
    """Every file under `folder`, sorted, skipping `is_skipped` ones. `os.scandir`: one listing per folder, no stat per file on Windows."""
    found: list[Path] = []
    pending = [str(folder)]
    while pending:
        with os.scandir(pending.pop()) as listing:
            for entry in listing:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                elif entry.is_file() and not is_skipped(Path(entry.path)):
                    found.append(Path(entry.path))
    return sorted(found)


def copy_with_hash(
    source: Path, target: Path, cancelled: Cancel | None = None, on_bytes: BytesDone | None = None, *, recheck: bool = False,
) -> tuple[int, str]:
    """Copy `source` to `target` (folders made), hashing the bytes as they pass; keeps the modification time. Returns (size, sha256).
    Checks `cancelled` after every block, so a large file can be stopped. The copied size is compared with the source's.

    `recheck`: for a file the app itself may write while the copy runs (session files: a scan writing ``scan.h5``, the autosave).
    The source is hashed once more after the copy and must give the same checksum, else `PackageError`: a file written to during
    the copy would otherwise be packed half old, half new, with a checksum that matches those mixed bytes. Comparing the
    modification time is not enough on Windows: it is not updated while the writer keeps the file open (`GetFileTime` docs)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with open(source, "rb") as reader, open(target, "wb") as writer:
        while True:
            if cancelled is not None and cancelled():
                raise Cancelled()
            block = reader.read(_BLOCK_BYTES)
            if not block:
                break
            digest.update(block)
            writer.write(block)
            size += len(block)
            if on_bytes is not None:
                on_bytes(len(block))
    shutil.copystat(source, target)
    expected = source.stat().st_size
    if size != expected:
        raise PackageError(f"{source} changed while it was copied ({size} bytes copied, {expected} bytes now).")
    copied = digest.hexdigest()
    if recheck and hash_file(source, cancelled)[1] != copied:
        raise PackageError(
            f"{source} was written to while it was copied (a scan or an autosave), so the copy would mix old and new contents; "
            "nothing was kept. Try again when no task is running."
        )
    return size, copied


def hash_file(path: Path, cancelled: Cancel | None = None, on_bytes: BytesDone | None = None) -> tuple[int, str]:
    """(size, sha256) of a file, read block by block."""
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as reader:
        while True:
            if cancelled is not None and cancelled():
                raise Cancelled()
            block = reader.read(_BLOCK_BYTES)
            if not block:
                break
            digest.update(block)
            size += len(block)
            if on_bytes is not None:
                on_bytes(len(block))
    return size, digest.hexdigest()


def total_size(paths: list[Path]) -> int:
    return sum(path.stat().st_size for path in paths)


def check_free_space(destination_parent: Path, needed_bytes: int) -> None:
    """Raise `PackageError` when the destination drive has less room than the package plus a margin (checked before any copy)."""
    existing = Path(destination_parent)
    while not existing.exists() and existing.parent != existing:  # a dataset's sessions/ folder may not exist yet
        existing = existing.parent
    free = shutil.disk_usage(existing).free
    if free < needed_bytes + _FREE_SPACE_MARGIN_BYTES:
        raise PackageError(
            f"Not enough free space on the destination drive: the package needs {needed_bytes / 1e9:.2f} GB, "
            f"{free / 1e9:.2f} GB are free."
        )


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M%S")


def new_package_folder(destination_parent: Path, name: str) -> tuple[Path, Path]:
    """(final folder, `.partial` folder to write into) for a package called `name` in `destination_parent`. Neither may exist yet:
    nothing already there is ever written into or replaced."""
    final = Path(destination_parent) / name
    partial = final.with_name(final.name + PARTIAL_SUFFIX)
    if final.exists() or partial.exists():
        raise PackageError(f"{final} already exists; nothing was written.")
    partial.mkdir(parents=True)
    return final, partial


def finish_package_folder(partial: Path, final: Path) -> Path:
    os.replace(partial, final)
    return final


def discard_partial(partial: Path) -> None:
    """Remove a `.partial` folder this code made (failure or Cancel). Only ever called with such a folder."""
    if partial.name.endswith(PARTIAL_SUFFIX):
        shutil.rmtree(partial, ignore_errors=True)


def write_manifest(folder: Path, format_name: str, format_version: str, files: list[FileEntry], **fields: object) -> Path:
    """`package.json`: format, app and time first (`docs/schemas/hdf_standard.md`'s stamp), then the caller's fields, then the files."""
    payload: dict[str, object] = {
        "schema_name": format_name,
        "schema_version": format_version,
        "app_name": APP_NAME,
        "app_version": APP_VERSION,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    payload.update(fields)
    payload["files"] = [entry.as_json() for entry in files]
    path = Path(folder) / MANIFEST_NAME
    write_json_atomic(path, payload)
    return path


def read_manifest(folder: Path, format_name: str, supported_version: str) -> dict:
    """The `package.json` of `folder`, checked: another format, or a newer major version, is refused with a readable message."""
    path = Path(folder) / MANIFEST_NAME
    if not path.is_file():
        raise PackageError(f"{folder} has no {MANIFEST_NAME}: it is not a package made by this app.")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PackageError(f"{path} cannot be read: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema_name") != format_name:
        found = payload.get("schema_name") if isinstance(payload, dict) else None
        raise PackageError(f"{path} is a {found!r} file, not a {format_name!r} package.")
    version = str(payload.get("schema_version", "0"))
    if version.split(".")[0] != supported_version.split(".")[0]:
        raise PackageError(f"{path} is format version {version}; this app reads version {supported_version}.")
    return payload


def verify_files(folder: Path, entries: list[FileEntry], cancelled: Cancel | None = None, on_bytes: BytesDone | None = None) -> list[str]:
    """Each listed file present with the listed size and checksum; returns one line per problem (empty: all good)."""
    problems: list[str] = []
    for entry in entries:
        path = Path(folder) / entry.path
        if not path.is_file():
            problems.append(f"missing: {entry.path}")
            continue
        size, digest = hash_file(path, cancelled, on_bytes)
        if size != entry.size_bytes or digest != entry.sha256:
            problems.append(f"changed or damaged: {entry.path}")
    return problems
