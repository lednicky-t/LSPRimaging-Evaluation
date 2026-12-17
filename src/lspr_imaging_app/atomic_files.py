"""Write a file so that it is either the old one or the complete new one, even after a power cut (2026-12-17).

The one place the app writes its own small files (session JSON, mask PNGs, the session index, app settings, metadata sidecars,
package manifests). Before, two copies of a JSON writer existed (`storage/session.py`, `storage/workspace.py`) and mask PNGs
went straight to their final name through `cv2.imwrite` (`docs/session_save_load_audit_2026-12-17.md` S1, S9).

**How:** the bytes go to a temporary file in the same folder (``.<name>.<random>.tmp``: a leading dot, so packages skip it,
`storage/package_files.is_skipped`), are **flushed to the disk** (`os.fsync`), and the temporary file then replaces the target
with `os.replace` (atomic on Windows and POSIX).

**Why the fsync:** `os.replace` alone protects against the *app* stopping mid-write. After a power cut or an operating-system
crash, the file system may have recorded the rename but not yet the data, leaving a target of the right size full of zeros
(NTFS journals names, not file contents). The fsync makes the data reach the disk before the name does. Measured 2026-12-17 on the
maintainer's SSD: a 44 MB session JSON took 52-93 ms without and 59-65 ms with it; all callers run on a worker thread or at quit.

Pure (no Qt), bottom import layer.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

TEMP_SUFFIX = ".tmp"


def write_bytes_atomic(path: Path, data: bytes) -> int:
    """Write ``data`` to ``path`` (creating its folder), atomically and durably. Returns the number of bytes written."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=TEMP_SUFFIX, dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return len(data)


def write_text_atomic(path: Path, text: str) -> int:
    """`write_bytes_atomic` for text (UTF-8). Returns the number of characters written."""
    write_bytes_atomic(path, text.encode("utf-8"))
    return len(text)


def write_json_atomic(path: Path, payload: object) -> int:
    """``payload`` as indented JSON, written with `write_text_atomic`. Returns the number of characters written."""
    return write_text_atomic(path, json.dumps(payload, indent=2))
