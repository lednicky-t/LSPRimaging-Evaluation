"""What the user sees of the session's own state: the questions and messages of opening and saving a session (
`docs/session_save_load_audit_2026-12-17.md`).

- **A session another copy of the app holds** (S2, maintainer D3): asks - a new session (recommended), the session read-only, or (only
  for a holder on another computer, which cannot be checked from here) take it over. `ask_when_locked`.
- **While a session loads, editing is paused** (B4, maintainer D2): the modules are blank until the read lands and the load then replaces
  whatever was done to them, so the panels and the menus that change a session (Edit, File > Import, File > Export) are disabled, and the
  status bar says why. The Log panel stays usable. `set_loading`. A session-parts import shown as a preview pauses editing the same way
  until Keep or Revert (`set_previewing`).
- **Parts of a session that could not be read** (B3, maintainer D1): a message lists them and names the copy of the file as read.
  `show_load_notes`.
- **A dataset whose sessions could not be opened** (B1): a message. `show_failure`.
- **A lasting mark while nothing is saved** (S8): a red label on the status bar for as long as the session is not saved (read-only,
  failed read, newer build's file, no session), not a message that is gone after 30 s.
- **Before the window closes** (S7): the session is saved first; when that fails, or the session was edited but is not saved, the user is
  asked (Retry / Close without saving / Cancel) instead of the failure landing on the status bar of a closing window.

Created with the modules (`app_rewrite._build_modules`, where the session wiring needs the callbacks) and attached to the window once it
exists (`attach`); until then every question takes its default and nothing is shown.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path

from lspr_ui import get_active_theme
from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import QDockWidget, QLabel, QMainWindow, QMenu, QMessageBox, QStatusBar, QWidget

from ..storage.session_autosave import SessionAutosave
from ..storage.session_grid import GridMove
from ..storage.session_lock import LOCKED_NEW, LOCKED_READ_ONLY, LOCKED_TAKE_OVER, LockHolder

logger = logging.getLogger(__name__)

NOT_GATED_DOCKS = frozenset({"LogConsolePanel"})
"""Docks that stay usable while a session loads (they change nothing of a session)."""
LOADING_MESSAGE = "Loading the session... editing is paused until it is read."
_MAX_NOTES_SHOWN = 12


class SessionPrompts(QObject):
    def __init__(self, autosave: SessionAutosave, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._autosave = autosave
        self._window: QMainWindow | None = None
        self._status: QStatusBar | None = None
        self._gated_menus: tuple[QMenu, ...] = ()
        self._disabled: list[QWidget | QMenu] = []
        self._loading = False
        self._preview_message = ""  # `set_previewing`
        self._gated = False  # the docks and menus are disabled now
        self._shown_pause = ""  # the pause message last put on the status bar
        self._mark: QLabel | None = None
        self._no_session_reason = ""
        autosave.not_saving_changed.connect(lambda _reason: self._refresh_mark())

    # -- the window ---------------------------------------------------------------------------------------------------------------

    def attach(self, window: QMainWindow, status_bar: QStatusBar, gated_menus: Iterable[QMenu]) -> None:
        self._window = window
        self._status = status_bar
        self._gated_menus = tuple(gated_menus)
        self._mark = QLabel(status_bar)  # parented at once: a parentless label flashes as a window of its own
        self._mark.setObjectName("sessionNotSavedMark")
        self._mark.setStyleSheet(f"QLabel {{ color: {get_active_theme().accent_red}; font-weight: bold; padding: 0 6px; }}")  # the app's one "failed" red
        self._mark.setVisible(False)
        status_bar.addPermanentWidget(self._mark)
        window.installEventFilter(self)
        self._refresh_mark()
        if self._pause_message():
            self._gate(True)

    # -- a session another copy of the app holds ------------------------------------------------------------------------------------

    def ask_when_locked(self, holder: LockHolder) -> str:
        if self._window is None:
            return LOCKED_READ_ONLY
        box = QMessageBox(self._window)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Session already open")
        text = f"This session is open in {holder.describe()}.\n\nOnly one copy of the app can save a session: two would overwrite each other's work."
        if holder.other_computer:
            text += (
                "\n\nThe other computer cannot be checked from here. If the app there is closed (or the computer stopped without closing "
                "it), you can take the session over."
            )
        box.setText(text)
        new = box.addButton("Open a new session", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Open read-only", QMessageBox.ButtonRole.RejectRole)
        take_over = box.addButton("Take it over", QMessageBox.ButtonRole.DestructiveRole) if holder.other_computer else None
        box.setDefaultButton(new)
        box.exec()
        clicked = box.clickedButton()
        box.deleteLater()
        if clicked is new:
            return LOCKED_NEW
        if take_over is not None and clicked is take_over:
            return LOCKED_TAKE_OVER
        return LOCKED_READ_ONLY  # "Open read-only", or the box closed

    # -- while a session loads ------------------------------------------------------------------------------------------------------

    def set_loading(self, loading: bool) -> None:
        if loading == self._loading:
            return
        self._loading = loading
        self._regate()

    def is_loading(self) -> bool:
        return self._loading

    def set_previewing(self, message: str) -> None:
        """Pause editing while a session-parts import is shown as a preview (``message``: what the status bar says), or resume it
        (``""``). Same gate as a load: the preview's Keep / Revert sit on the status bar, which stays usable."""
        if message == self._preview_message:
            return
        self._preview_message = message
        self._regate()

    def _pause_message(self) -> str:
        return LOADING_MESSAGE if self._loading else self._preview_message

    def _regate(self) -> None:
        paused = bool(self._pause_message())
        if self._window is not None and paused != self._gated:
            self._gate(paused)
        elif self._window is not None and paused and self._status is not None:
            self._status.showMessage(self._pause_message())

    def _gate(self, loading: bool) -> None:
        assert self._window is not None
        self._gated = loading
        if loading:
            for dock in self._window.findChildren(QDockWidget):
                content = dock.widget()
                if dock.objectName() not in NOT_GATED_DOCKS and content is not None and content.isEnabled():
                    content.setEnabled(False)
                    self._disabled.append(content)
            for menu in self._gated_menus:
                if menu.isEnabled():
                    menu.setEnabled(False)
                    self._disabled.append(menu)
            if self._status is not None:
                self._status.showMessage(self._pause_message())
        else:
            for item in self._disabled:
                item.setEnabled(True)
            self._disabled.clear()
            if self._status is not None and self._status.currentMessage() in (LOADING_MESSAGE, self._shown_pause):
                self._status.clearMessage()
        self._shown_pause = self._pause_message()

    # -- messages -----------------------------------------------------------------------------------------------------------------

    def show_load_notes(self, root: Path, notes: tuple[str, ...], copy_as_read: Path | None) -> None:
        shown = "\n".join(f"- {note}" for note in notes[:_MAX_NOTES_SHOWN])
        more = "" if len(notes) <= _MAX_NOTES_SHOWN else f"\n... and {len(notes) - _MAX_NOTES_SHOWN} more (see the log, Help > Log Console)."
        if copy_as_read is not None:
            kept = f"The file as it was read is kept as\n{copy_as_read}\nso these parts can be recovered: the next save writes the session without them."
        else:
            kept = "A copy of the file could not be made (see the log). The next save writes the session without these parts."
        message = f"{len(notes)} part(s) of the session could not be read and were left out:\n\n{shown}{more}\n\n{kept}"
        logger.warning("Session %s opened with %d part(s) left out; copy as read: %s", root, len(notes), copy_as_read)
        if self._status is not None:
            self._status.showMessage(f"{len(notes)} part(s) of the session could not be read and were left out.", 30000)
        if self._window is not None:
            QMessageBox.warning(self._window, "Session opened with parts left out", message)

    def show_grid_moved(self, root: Path, move: GridMove, copy_before_move: Path | None) -> None:
        dx, dy = move.shift
        notes = "".join(f"\n- {note}" for note in move.notes)
        kept = (f"The file as it was before is kept as\n{copy_before_move}" if copy_before_move is not None
                else "There was no saved file to keep a copy of.")
        message = (
            f"This session was made when the image still showed the export's padding. The image now shows only the measured area, "
            f"so the session's ROIs, masks and corrections were moved by {dx}, {dy} px to stay on the same sample pixels.{notes}\n\n"
            f"The analysis results are marked out of date: press Update in the Sensorgram once.\n\n{kept}"
        )
        if self._status is not None:
            self._status.showMessage(f"Session moved by {dx}, {dy} px onto the measured area; the analysis needs one Update.", 30000)
        if self._window is not None:
            QMessageBox.information(self._window, "Session moved onto the measured area", message)

    def show_failure(self, message: str) -> None:
        if self._status is not None:
            self._status.showMessage(message.split("\n")[0], 30000)
        if self._window is not None:
            QMessageBox.warning(self._window, "Session", message)

    def show_notice(self, message: str) -> None:
        if self._status is not None:
            self._status.showMessage(message, 15000)

    def set_no_session_reason(self, reason: str) -> None:
        self._no_session_reason = reason
        self._refresh_mark()

    def _refresh_mark(self) -> None:
        if self._mark is None:
            return
        reason = self._no_session_reason or self._autosave.not_saving_reason()
        self._mark.setVisible(bool(reason))
        self._mark.setText("Session not saved" if reason else "")
        self._mark.setToolTip(reason)

    # -- before the window closes ---------------------------------------------------------------------------------------------------

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        if watched is self._window and event.type() == QEvent.Type.Close and not self.may_close():
            event.ignore()
            return True
        return False

    def may_close(self) -> bool:
        """Save now; True when the window may close (everything saved, or the user chose to close anyway)."""
        while not self._autosave.flush():
            if self._window is None:
                return True
            box = QMessageBox(self._window)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("Session not saved")
            box.setText(f"Changes to this session are not saved.\n\n{self._autosave.last_problem()}")
            retry = box.addButton("Retry", QMessageBox.ButtonRole.AcceptRole) if not self._autosave.not_saving_reason() else None
            close = box.addButton("Close without saving", QMessageBox.ButtonRole.DestructiveRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(retry if retry is not None else close)
            box.exec()
            clicked = box.clickedButton()
            box.deleteLater()
            if clicked is close:
                logger.warning("The window was closed with unsaved session changes: %s", self._autosave.last_problem())
                return True
            if retry is None or clicked is not retry:
                return False
            # Retry: the edit is still pending after a failed write, so the next `flush()` writes it again.
        return True
