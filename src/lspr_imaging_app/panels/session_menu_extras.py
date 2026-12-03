"""The lower part of File -> Session (2026-12-03): Recent Sessions (over every dataset) and Find Sessions.

Holds the two menu entries and what they need (the remembered list, the search and its window). Opening is the owner's: both end in ``open_requested(home, session id)``,
which the File menu handles (`panels/file_menu.py`: switch, or load the dataset with that session).
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QMenu, QWidget

from ..dataset.session_search_task import SessionSearchTask
from ..storage import recent_sessions
from ..storage.recent_sessions import RecentSession
from ..storage.session_index import SessionRecord
from ..storage.ui_state_keys import RECENT_SESSIONS, read
from .dataset_manager.sessions import session_label
from .menu_icons import give_persistent_icon
from .session_finder import SessionFinderDialog
from .ui_state import UiStateStore

_FOLDER_PARTS = 2  # an entry names the dataset folder and the one it is in
OPEN_NOW = "open now"


def short_folder(home: str) -> str:
    parts = Path(home).parts
    return "\\".join(parts[-_FOLDER_PARTS:]) if parts else home


class SessionMenuExtras(QObject):
    open_requested = pyqtSignal(object, str)  # (dataset home: Path, session id)

    def __init__(self, menu: QMenu, window: QWidget, ui_state: UiStateStore, suggested_folder, parent: QObject | None = None) -> None:
        """Appends the two entries to `menu`. `suggested_folder()`: where Find Sessions starts when nothing was searched before (a Path or None)."""
        super().__init__(parent)
        self._window = window
        self._ui_state = ui_state
        self._suggested_folder = suggested_folder
        self._current: tuple[Path, str] | None = None
        self.search_task = SessionSearchTask(self)
        self.finder: SessionFinderDialog | None = None  # made when first asked for
        self.recent_menu = give_persistent_icon(menu.addMenu("Recent Sessions"), "recent_sessions")
        self.recent_menu.setToolTipsVisible(True)
        self.find_action = give_persistent_icon(menu.addAction("Find Sessions..."), "find_sessions")
        self.find_action.setToolTip("Look through a folder and its subfolders for saved sessions, and open one.")
        self.find_action.triggered.connect(lambda _checked=False: self.show_finder())
        self._rebuild()

    def entries(self) -> tuple[RecentSession, ...]:
        return recent_sessions.decode(read(self._ui_state, RECENT_SESSIONS))

    def note_active(self, home: Path | None, record: SessionRecord | None) -> None:
        """The session that is open now (None: none). It goes to the top of the list."""
        self._current = None if home is None or record is None else (home, record.session_id)
        if home is not None and record is not None:
            opened = RecentSession(recent_sessions.folder_path(home), record.session_id, session_label(record))
            self._store(recent_sessions.with_opened(self.entries(), opened))
        self._rebuild()

    def clear(self) -> None:
        """Empty the list; the session that is open now stays (it is the one opened last)."""
        self._store(tuple(entry for entry in self.entries() if self._is_current(entry)))
        self._rebuild()

    def show_finder(self) -> None:
        if self.finder is None:
            self.finder = SessionFinderDialog(self.search_task, self._ui_state, self._window)
            self.finder.open_requested.connect(self.open_requested)
        suggested = self._suggested_folder()
        self.finder.present(None if suggested is None else suggested.parent)

    def _store(self, entries: tuple[RecentSession, ...]) -> None:
        self._ui_state.set(RECENT_SESSIONS.key, recent_sessions.encode(entries))

    def _is_current(self, entry: RecentSession) -> bool:
        return self._current is not None and entry.is_same(*self._current)

    def _rebuild(self) -> None:
        self.recent_menu.clear()
        entries = self.entries()
        for entry in entries:
            current = self._is_current(entry)
            text = f"{short_folder(entry.home)}  —  {entry.label or entry.session_id}" + (f"   ({OPEN_NOW})" if current else "")
            action = give_persistent_icon(self.recent_menu.addAction(text.replace("&", "&&")), "session")
            action.setToolTip(f"{entry.home}\nsession {entry.session_id}")
            action.setEnabled(not current)
            action.triggered.connect(lambda _checked=False, e=entry: self.open_requested.emit(Path(e.home), e.session_id))
        if any(not self._is_current(entry) for entry in entries):
            self.recent_menu.addSeparator()
            clear = give_persistent_icon(self.recent_menu.addAction("Clear List"), "delete")
            clear.triggered.connect(lambda _checked=False: self.clear())
        self.recent_menu.setEnabled(bool(entries))
