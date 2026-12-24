"""Room on the drive of ``scan.h5``: checked before a scan starts, and named when a write fails because the drive is full. No Qt.

Why: a scan that runs out of space part-way loses more than its last cube. HDF5 cannot finish the file, so the whole ``scan.h5`` is left
unreadable ("truncated file"), and the run says only "Can't decrement id ref count (unable to extend file properly)". That happened on
2026-12-23 after 30 minutes and 1,931 of 1,973 cubes (3,754 ROIs, a 10.9 GB file on a full drive E:).

* **Before a run** (:func:`room_shortfall`): the scan file grows by whole chunks (one per cube in each big array, ``scan_store``). A plain chunk
  takes its place when it is first written and is rewritten in place later, so its growth is exact: the chunks the file does not hold yet. A
  compressed chunk can come out a different size each time it is written and may then be put somewhere new, so every compressed chunk a run
  writes counts, held or not, at the largest size gzip can make of it (:func:`_deflate_bound`). That is an upper bound: the usual growth is about
  a third of it, and a refresh of cubes already on disk mostly reuses their old space (``scan_store`` persists the free-space list). The run is
  refused when the drive has less than the bound plus :data:`SPARE_BYTES`.
* **After a failure** (:func:`disk_full_error`): a write error is put down to a full drive when the error says so (``ENOSPC``, "No space left")
  or the drive has less than :data:`SPARE_BYTES` free. HDF5 often reports only "unable to extend file properly" and keeps the operating system's
  reason for a log line of its own, so the free space is the reliable sign.
"""

from __future__ import annotations

import errno
import math
import shutil
from pathlib import Path

import h5py

SPARE_BYTES = 256 * 1024**2
"""Free space a run keeps on top of what the scan file needs: HDF5's own bookkeeping, and the session's autosave and the Sensorgram's trace cache,
which are written beside ``scan.h5``. Also the level below which a failed write is put down to a full drive."""


class ScanDiskFull(OSError):
    """The drive of the scan file has no room for it. The message is meant for the status bar as it is."""


def free_bytes(path: Path) -> int:
    """Free bytes on the drive that holds ``path`` (or would: the nearest folder that exists is asked)."""
    folder = Path(path)
    while not folder.exists() and folder.parent != folder:
        folder = folder.parent
    return int(shutil.disk_usage(folder).free)


def size_text(n_bytes: float) -> str:
    """``10.9 GB`` / ``250 MB``: the unit people read on a drive."""
    if n_bytes >= 1e9:
        return f"{n_bytes / 1e9:.1f} GB"
    return f"{n_bytes / 1e6:.0f} MB"


def drive_name(path: Path) -> str:
    """``E:\\`` for a path on a Windows drive, else the folder that holds the file."""
    path = Path(path)
    return path.anchor if path.drive else str(path.parent)


def _deflate_bound(n_bytes: int) -> int:
    """The largest output zlib can make of ``n_bytes`` (its ``compressBound``): data that does not compress grows by a few bytes per 16 kB."""
    return n_bytes + (n_bytes >> 12) + (n_bytes >> 14) + (n_bytes >> 25) + 13


def growth_bound_bytes(path: Path, rows) -> int:
    """At most the bytes the HDF5 file at ``path`` grows by when rows ``rows`` (positions on the first axis) of its chunked arrays are written,
    in every chunked array whose first axis is that long: for a plain array the chunks those rows touch that the file does not hold yet (exact),
    for a compressed array every chunk those rows touch at its largest compressed size (see the module docstring). Unchunked arrays (written whole
    when the file is made) and smaller tables are left out: they take no new room. Reads only the chunk index (~35 ms for nine arrays of 1,973
    chunks)."""
    rows = sorted({int(r) for r in rows})
    if not rows:
        return 0
    total = 0
    with h5py.File(path, "r") as f:
        arrays: list[h5py.Dataset] = []
        f.visititems(lambda _name, obj: arrays.append(obj) if isinstance(obj, h5py.Dataset) and obj.chunks is not None else None)
        n_rows = max((a.shape[0] for a in arrays if a.ndim), default=0)
        for array in arrays:
            if array.ndim == 0 or array.shape[0] != n_rows:
                continue
            chunk_bytes = math.prod(array.chunks) * array.dtype.itemsize
            per_row = math.prod(math.ceil(n / c) for n, c in zip(array.shape[1:], array.chunks[1:]))  # chunks side by side in one chunk row
            wanted = {r // array.chunks[0] for r in rows}
            if array.compression is not None:
                total += len(wanted) * per_row * _deflate_bound(chunk_bytes)
                continue
            held: dict[int, int] = {}
            for i in range(array.id.get_num_chunks()):
                chunk_row = array.id.get_chunk_info(i).chunk_offset[0] // array.chunks[0]
                held[chunk_row] = held.get(chunk_row, 0) + 1
            missing = sum(per_row - held.get(chunk_row, 0) for chunk_row in wanted)
            total += missing * chunk_bytes
    return total


def room_shortfall(path: Path, needed_bytes: int) -> str | None:
    """None when the drive of ``path`` has room for ``needed_bytes`` plus :data:`SPARE_BYTES`; else the message that refuses the run."""
    if needed_bytes <= 0:
        return None
    free = free_bytes(path)
    if free >= needed_bytes + SPARE_BYTES:
        return None
    return (
        f"Not enough space on {drive_name(path)} for the scan file: this run adds up to {size_text(needed_bytes)}, {size_text(free)} is free "
        f"(and {size_text(SPARE_BYTES)} is kept spare). Free some space, then click Update again. Nothing was scanned."
    )


def disk_full_error(path: Path, error: BaseException) -> ScanDiskFull | None:
    """``error`` explained as a full drive, when that is what it was (see the module docstring); else None (the error is reported as it is)."""
    said_so = False
    seen: set[int] = set()
    link: BaseException | None = error
    while link is not None and id(link) not in seen:  # the reason may sit on an exception this one was raised from
        seen.add(id(link))
        if (isinstance(link, OSError) and link.errno == errno.ENOSPC) or "No space left" in str(link):
            said_so = True
            break
        link = link.__cause__ or link.__context__
    try:
        free = free_bytes(path)
    except OSError:  # the drive itself is gone: not a question of room
        return None
    if not said_so and free >= SPARE_BYTES:
        return None
    return ScanDiskFull(
        f"Drive {drive_name(path)} is full ({size_text(free)} free), so the scan file could not be written and may be damaged. "
        "Free some space, then click Update again."
    )
