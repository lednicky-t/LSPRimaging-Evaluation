"""``SessionCoordinator`` - which named session is active for the currently
loaded dataset, and the Qt signal that tells the rest of the app to restore
into it (2026-09-26).

Lives beside ``session_autosave.py`` rather than under ``dataset/``: like
that class, this is a ``QObject`` coordinating *around* the dataset, not a
piece of the Dataset stage's own state (``dataset/module.py``'s "no other
module may read dataset state any other way" rule is about the loaded
dataset itself - which images exist - not about which derived-data folder
a session lives in).

This class knows nothing about the scientific modules a session restore
touches (geometry, ROIs, masks, ...) - same reason ``SessionAutosave`` (and the former
``AnalysisEngine``) take callables instead of holding module references:
``app_rewrite.py`` stays the one place that knows about every module,
subscribing to :attr:`active_session_changed` to actually run a restore
(see ``app_wiring/session.wire_session_coordinator``). This class only ever touches
``storage/session_index.py``'s plain-data functions and its own signals.

**Sessions always start blank** (maintainer's explicit decision,
2026-09-26) - :meth:`create_new` never copies a prior session's settings,
so there is no "clone" method here to be tempted into adding without
checking that decision again first.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal

from . import session_index
from .recent_sessions import folder_key
from .session_index import SessionRecord

logger = logging.getLogger(__name__)


class SessionCoordinator(QObject):
    """Owns "which session is active for this dataset." Construct once per
    window; call :meth:`bind_dataset`/:meth:`unbind` from `DatasetModule`'s
    `dataset_loaded`/`dataset_cleared` signals.

    **Never raises into a slot** (2026-12-17, `docs/session_save_load_audit_2026-12-17.md` B1): an index that cannot be read or written
    is reported through :attr:`failed`, and the dataset is then open with **no session** (blank, nothing saved), never with the previous
    dataset's session still attached. Before, `bind_dataset` raised after taking the new dataset, so nothing was restored and the previous
    dataset's ROIs and masks stayed in place - and were autosaved into the previous dataset."""

    #: Every known session for the current dataset, and which one is active
    #: (``None`` when no dataset is loaded) - a UI session picker redraws
    #: from this.
    sessions_changed = pyqtSignal(tuple, object)  # tuple[SessionRecord, ...], str | None

    #: The active session's own folder (``sessions/<id>/`` under the
    #: dataset's ``home``), or ``None`` when no dataset is loaded. This is
    #: the one signal `app_rewrite.py` actually restores from.
    active_session_changed = pyqtSignal(object)  # Path | None

    #: A session asked for with :meth:`open_on_next_bind` is not among the dataset's
    #: sessions any more; the dataset opened with its active one.
    requested_session_missing = pyqtSignal(object, str)  # dataset home, session id

    #: The dataset's list of sessions could not be read or changed (the text says why and what happens now). Shown to the user.
    failed = pyqtSignal(str)

    #: Something the user should know that is not a failure (another session than the one marked active was opened). Status bar.
    notice = pyqtSignal(str)

    #: Why no session is open although a dataset is (the index could not be read), or "" once one is. For the lasting "not saved" mark.
    no_session_reason_changed = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._home: Path | None = None
        self._wanted: tuple[Path, str] | None = None

    def home(self) -> Path | None:
        return self._home

    def _read_index(self) -> session_index.SessionIndex | None:
        """The bound dataset's index, or None (nothing bound, or it cannot be read any more: logged, said once by the caller that acts)."""
        if self._home is None:
            return None
        try:
            return session_index.load_session_index(self._home)
        except (OSError, ValueError) as exc:
            logger.warning("The session index of %s could not be read: %s", self._home, exc)
            return None

    def sessions(self) -> tuple[SessionRecord, ...]:
        index = self._read_index()
        return () if index is None else index.sessions

    def active_session_id(self) -> str | None:
        index = self._read_index()
        return None if index is None else index.active_session_id

    def open_on_next_bind(self, wanted: tuple[Path, str] | None) -> None:
        """``(dataset home, session id)``: when that dataset is bound next, this session is the one that opens (Recent Sessions, Find Sessions: the dataset
        is still loading when the session is picked). ``None`` forgets an earlier wish; whoever starts loading a dataset says one or the other."""
        self._wanted = wanted

    def bind_dataset(self, home: Path) -> None:
        """Point this coordinator at `home` (a dataset's `.home` folder) and
        resolve its active session - creating a first, blank one
        automatically if `home` has never used sessions before. That covers
        both a brand-new dataset and one only ever opened in the stable app
        (whose old `analysis/roi_table.json` etc. sit directly under `home`,
        untouched - see `session_index.py`'s module docstring).

        An index that cannot be read (or a first session that cannot be created) leaves the dataset open with no session: see the class
        docstring. An index whose active session is missing or not in its list opens its newest session instead (S4: before, no session was
        opened and every edit went unsaved without a sign)."""
        home = Path(home)
        self._home = home
        wanted = None
        if self._wanted is not None and folder_key(self._wanted[0]) == folder_key(home):
            wanted, self._wanted = self._wanted, None  # a wish for another dataset stays for that one
        try:
            index = session_index.load_session_index(home)
            if not index.sessions:
                session_index.create_session(home)
                index = session_index.load_session_index(home)
        except (OSError, ValueError, session_index.NewerIndexError) as exc:
            self._fail_bind(home, exc)
            return
        missing = None
        if wanted is not None:
            session_id = wanted[1]
            if index.get(session_id) is None:
                missing = session_id
            elif session_id != index.active_session_id:
                index = self._activate(home, index, session_id)  # before the restore, so the session shown last is not loaded first
        if index.get(index.active_session_id or "") is None:
            newest = max(index.sessions, key=lambda record: record.session_id)  # ids are creation times: the largest is the newest
            logger.warning("The session index of %s names no usable active session (%r): opening the newest, %s", home, index.active_session_id, newest.session_id)
            self.notice.emit(f"This dataset's list of sessions marked no session as open; its newest session ({newest.session_id}) was opened.")
            index = self._activate(home, index, newest.session_id)
        self._emit_current(index)
        if missing is not None:
            self.requested_session_missing.emit(home, missing)

    def _activate(self, home: Path, index: session_index.SessionIndex, session_id: str) -> session_index.SessionIndex:
        """``index`` with ``session_id`` active, saved; when the index cannot be saved (a newer build's, a read-only folder), the session is
        still the one opened, only not remembered (logged)."""
        try:
            session_index.set_active_session(home, session_id)
        except (OSError, ValueError, session_index.NewerIndexError) as exc:
            logger.warning("Could not mark session %s as the active one in %s: %s", session_id, home, exc)
        return session_index.SessionIndex(sessions=index.sessions, active_session_id=session_id)

    def _fail_bind(self, home: Path, exc: BaseException) -> None:
        logger.error("The sessions of %s could not be opened: %s", home, exc)
        self._home = None  # nothing below may act on an index it cannot read
        reason = f"this dataset's list of sessions ({session_index.index_path(home)}) could not be read: {exc}"
        self.sessions_changed.emit((), None)
        self.active_session_changed.emit(None)  # blank modules, autosave off: the previous dataset's session is never left attached
        self.no_session_reason_changed.emit(f"No session is open: {reason}")
        self.failed.emit(
            f"The dataset was opened, but none of its sessions: {reason}.\n\nNothing you do with this dataset now is saved. The file was not "
            f"changed; repair or restore it, then open the dataset again."
        )

    def unbind(self) -> None:
        """Call when the dataset is cleared - no session is active until
        another dataset loads."""
        self._home = None
        self.sessions_changed.emit((), None)
        self.active_session_changed.emit(None)
        self.no_session_reason_changed.emit("")

    def switch_to(self, session_id: str) -> bool:
        """Open session ``session_id``. False (said through `failed`) when the index cannot be changed or holds no such session."""
        if self._home is None:
            raise RuntimeError("No dataset is loaded - there is no session to switch to.")
        try:
            session_index.set_active_session(self._home, session_id)
            index = session_index.load_session_index(self._home)
        except (OSError, ValueError, session_index.NewerIndexError) as exc:
            self.failed.emit(f"Session {session_id} could not be opened: {exc}")
            return False
        self._emit_current(index)
        return True

    def create_new(self, label: str | None = None) -> SessionRecord | None:
        """Create a new, blank session and switch to it immediately. None (said through `failed`) when the index cannot be changed."""
        if self._home is None:
            raise RuntimeError("No dataset is loaded - there is nowhere to create a session.")
        try:
            record = session_index.create_session(self._home, label=label)
            index = session_index.load_session_index(self._home)
        except (OSError, ValueError, session_index.NewerIndexError) as exc:
            self.failed.emit(f"A new session could not be created: {exc}")
            return None
        self._emit_current(index)
        return record

    def _emit_current(self, index: session_index.SessionIndex) -> None:
        self.sessions_changed.emit(index.sessions, index.active_session_id)
        root = None
        if self._home is not None and index.active_session_id is not None:
            root = session_index.session_dir_for(self._home, index.active_session_id)
        self.no_session_reason_changed.emit("")
        self.active_session_changed.emit(root)
