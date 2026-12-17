"""One app at a time saves a session: a lock file in the session folder (2026-12-17, `docs/session_save_load_audit_2026-12-17.md` S2, maintainer D3).

**Why:** two copies of the app with the same dataset open both autosaved into the same session, and whichever saved last silently replaced
the other's ROIs, masks and settings. Now the first to open a session holds it; a second one is told who holds it and offered a new session
or a read-only look (`app_wiring/session.wire_session_coordinator`).

**The file** ``<session folder>/.session.lock`` (JSON): the holder's process id, process start time, computer name, app version and since
when. The leading dot keeps it out of session and dataset packages (`storage/package_files.is_skipped`).

**A lock is stale** - and is simply taken - when it was left by a process of this computer that no longer runs (an id alone is not
enough, Windows reuses ids: `process_identity.is_running` compares start times too), or when it cannot be read (a crash while it was
written). A lock of **another computer** (a dataset on a shared network folder) cannot be checked from here: it counts as held, and the user
may take it over after being told.

**One process holds a session once.** A lock of this very process is this process's own (the app has one main window per process), so a
session re-opened in the same run is never refused.

Pure (no Qt).
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..atomic_files import write_json_atomic
from ..process_identity import host_name, is_running, this_process_started_s
from ..version import APP_VERSION

logger = logging.getLogger(__name__)

LOCK_NAME = ".session.lock"

LOCKED_NEW = "new"
LOCKED_READ_ONLY = "read_only"
LOCKED_TAKE_OVER = "take_over"
"""What to do with a session another copy of the app holds (the user's answer, `panels/session_prompts.SessionPrompts.ask_when_locked`):
open a new session instead, look at it read-only, or (only offered for a lock of another computer, which cannot be checked from here) take
it over (`app_wiring/session.wire_session_coordinator`)."""


@dataclass(frozen=True)
class LockHolder:
    """Who holds a session (read from its lock file)."""

    pid: int
    started_s: float
    host: str
    since_utc: str
    app_version: str

    @property
    def other_computer(self) -> bool:
        return self.host != host_name()

    def describe(self) -> str:
        since = self.since_utc.replace("T", " ")[:16] if self.since_utc else "an unknown time"
        where = f"on the computer {self.host}" if self.other_computer else "on this computer"
        return f"another copy of the app ({self.app_version or 'unknown version'}, process {self.pid}) {where}, since {since} UTC"


@dataclass(frozen=True)
class LockResult:
    """``acquired``: this process holds the session now. Otherwise ``holder`` says who does; ``holder`` None with ``acquired`` False means
    the lock could not be written at all (a read-only folder): nothing to refuse, and a save there fails and says so by itself."""

    acquired: bool
    holder: LockHolder | None = None


def lock_path(session_root: Path) -> Path:
    return Path(session_root) / LOCK_NAME


def _payload() -> dict:
    return {
        "pid": os.getpid(),
        "process_started_s": this_process_started_s(),
        "host": host_name(),
        "app_version": APP_VERSION,
        "since_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def read_holder(session_root: Path) -> LockHolder | None:
    """The holder written in the lock file, or None (no lock, or one that cannot be read)."""
    try:
        raw = json.loads(lock_path(session_root).read_text(encoding="utf-8"))
        return LockHolder(
            pid=int(raw["pid"]), started_s=float(raw["process_started_s"]), host=str(raw["host"]),
            since_utc=str(raw.get("since_utc", "")), app_version=str(raw.get("app_version", "")),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _held_by_someone_else(holder: LockHolder) -> bool:
    if holder.other_computer:
        return True  # cannot be checked from here
    if holder.pid == os.getpid():
        return False  # this process's own lock (a session opened again in the same run)
    return is_running(holder.pid, holder.started_s)


def acquire(session_root: Path) -> LockResult:
    """Take the lock of the session at ``session_root``, unless another running app holds it."""
    path = lock_path(session_root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        holder = read_holder(session_root)
        if holder is not None and _held_by_someone_else(holder):
            return LockResult(False, holder)
        if holder is not None and holder.pid != os.getpid():
            logger.info("Taking over the stale session lock of %s (process %d is gone)", session_root, holder.pid)
        return take_over(session_root)
    except OSError as exc:
        logger.warning("Could not write the session lock %s: %s", path, exc)
        return LockResult(False, None)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(_payload(), handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        logger.warning("Could not write the session lock %s: %s", path, exc)
        return LockResult(False, None)
    return LockResult(True)


def take_over(session_root: Path) -> LockResult:
    """Make this process the holder, whoever held it (a stale lock, or one of another computer the user chose to take over)."""
    try:
        write_json_atomic(lock_path(session_root), _payload())
    except OSError as exc:
        logger.warning("Could not write the session lock of %s: %s", session_root, exc)
        return LockResult(False, None)
    return LockResult(True)


def release(session_root: Path) -> None:
    """Remove the lock of ``session_root`` if this process holds it (never another's)."""
    holder = read_holder(session_root)
    if holder is None or holder.pid != os.getpid() or holder.other_computer:
        return
    try:
        lock_path(session_root).unlink()
    except OSError as exc:
        logger.warning("Could not remove the session lock of %s: %s", session_root, exc)
