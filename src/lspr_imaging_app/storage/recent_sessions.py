"""The sessions opened last, over every dataset (2026-12-03; File -> Session -> Recent Sessions). Plain data, no Qt.

The list is an app-level convenience kept in the app's remembered UI state (`storage/ui_state_keys.RECENT_SESSIONS`), never in a dataset. An entry holds what is
needed to open the session again (the dataset's home folder and the session id) and what the menu prints, so building the menu reads no file: a folder on a drive
that is not connected cannot hold the window up.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

RECENT_LIMIT = 10


def folder_path(folder: str | Path) -> str:
    """The folder written in full, as it is kept in the list. No disk access."""
    return os.path.abspath(str(folder))


def folder_key(folder: str | Path) -> str:
    """The same folder written two ways (case, slashes, a trailing separator) gives the same key. No disk access."""
    return os.path.normcase(folder_path(folder))


@dataclass(frozen=True)
class RecentSession:
    home: str  # the dataset's home folder, absolute
    session_id: str
    label: str = ""  # the session's name as the session menu prints it

    def is_same(self, home: str | Path, session_id: str) -> bool:
        return self.session_id == session_id and folder_key(self.home) == folder_key(home)


def decode(raw: object) -> tuple[RecentSession, ...]:
    """The saved list. The settings file can be edited by hand: an entry without a folder and a session id is left out."""
    if not isinstance(raw, list):
        return ()
    entries: list[RecentSession] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        home, session_id, label = item.get("home"), item.get("session_id"), item.get("label", "")
        if isinstance(home, str) and home and isinstance(session_id, str) and session_id:
            entries.append(RecentSession(home, session_id, label if isinstance(label, str) else ""))
    return tuple(entries[:RECENT_LIMIT])


def encode(entries: Sequence[RecentSession]) -> list[dict]:
    return [asdict(entry) for entry in entries]


def with_opened(entries: Sequence[RecentSession], opened: RecentSession, limit: int = RECENT_LIMIT) -> tuple[RecentSession, ...]:
    """`opened` first, its earlier place removed, at most `limit` entries."""
    others = [entry for entry in entries if not entry.is_same(opened.home, opened.session_id)]
    return tuple([opened, *others][:limit])
