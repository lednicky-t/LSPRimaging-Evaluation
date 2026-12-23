"""File -> Import -> Session Parts...: the menu entry, the dialog, the placement questions and the preview strip, around the import itself
(`app_wiring/session_parts_import.py` `SessionPartsImport`). Design: `docs/session_parts_import_design_2026-12-22.md`.

Flow: the entry opens `panels/session_parts_dialog.SessionPartsDialog` with the open dataset's other sessions and the recent sessions of
other datasets. Picking one reads it on the import's task thread; what was read fills the dialog. Preview / Import first asks the
placement questions (section 3) when they matter, then starts the import; Preview leaves the result on screen with the status-bar strip
(`panels/session_parts_preview_bar.py`: Keep / Revert), Import keeps it as soon as it is in place.

``ask`` replaces the message boxes in tests: ``ask(kind, **details)`` returns what the box would (kinds: "message", "imported_rois",
"existing_rois"; the two questions return a `PLACE_*` / bool answer, or None for Cancel).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QMainWindow, QMenu, QMessageBox, QStatusBar

from ..panels.dataset_manager.sessions import session_label
from ..panels.menu_icons import give_persistent_icon
from ..panels.session_menu_extras import short_folder
from ..panels.session_parts_dialog import SessionPartsDialog
from ..panels.session_parts_preview_bar import SessionPartsPreviewBar
from ..panels.ui_state import UiStateStore
from ..storage.recent_sessions import RecentSession, folder_key
from ..storage.session_coordinator import SessionCoordinator
from ..storage.session_index import session_dir_for
from ..storage.session_parts import PLACE_BY_NUMBERS, PLACE_ON_PIXELS, part_availability
from .session_parts_import import SessionPartsImport

logger = logging.getLogger(__name__)

TITLE = "Import session parts"


class SessionPartsMenu(QObject):
    status_message = pyqtSignal(str)

    def __init__(
        self,
        import_menu: QMenu,
        window: QMainWindow,
        importer: SessionPartsImport,
        coordinator: SessionCoordinator,
        recent: Callable[[], tuple[RecentSession, ...]],
        *,
        ui_state: UiStateStore | None = None,
        ask: Callable[..., object] | None = None,
    ) -> None:
        """``recent``: the Recent Sessions list (`SessionMenuExtras.entries`)."""
        super().__init__(window)
        self._window = window
        self.importer = importer
        self._coordinator = coordinator
        self._recent = recent
        self._ui_state = ui_state
        self._ask = ask
        self.dialog: SessionPartsDialog | None = None
        self.preview_bar: SessionPartsPreviewBar | None = None
        self._reading = False  # the dialog's source is being read (a failure goes to the dialog, not a message box)

        self.action = give_persistent_icon(import_menu.addAction("Session Parts..."), "import")
        self.action.setToolTip(
            "Bring chosen parts of another session (ROIs, rotation / crop, mask, chromatic correction, settings, ...) into this session or "
            "into a new one. Preview shows the result before anything is saved."
        )
        self.action.triggered.connect(self.open_dialog)
        importer.source_read.connect(self._on_source_read)
        importer.preview_changed.connect(self._on_preview_changed)
        importer.finished.connect(self.status_message)
        importer.task.failed.connect(self._on_failed)

    def attach(self, status_bar: QStatusBar) -> None:
        """The Keep / Revert strip, on the status bar (hidden until a preview)."""
        bar = self.preview_bar = SessionPartsPreviewBar(status_bar)
        bar.keep_button.clicked.connect(self.importer.keep)
        bar.revert_button.clicked.connect(self.importer.revert)
        status_bar.addPermanentWidget(bar)

    # -- the dialog --------------------------------------------------------------------------------------------------------

    def sources(self) -> list[tuple[str, Path]]:
        """The open dataset's other sessions, then the recent sessions of other datasets."""
        home, active = self._coordinator.home(), self._coordinator.active_session_id()
        found: list[tuple[str, Path]] = []
        if home is not None:
            found += [(f"this dataset / {session_label(record)}", session_dir_for(home, record.session_id))
                      for record in self._coordinator.sessions() if record.session_id != active]
        here = None if home is None else folder_key(home)
        for entry in self._recent():
            if folder_key(entry.home) != here:
                found.append((f"{short_folder(entry.home)} / {entry.label or entry.session_id}", session_dir_for(Path(entry.home), entry.session_id)))
        return found

    def open_dialog(self) -> None:
        why = self.importer.why_not_now()
        if why:
            self._show(why)
            return
        record = next((r for r in self._coordinator.sessions() if r.session_id == self._coordinator.active_session_id()), None)
        dialog = SessionPartsDialog(
            self.sources(), session_label(record) if record else "?", self.importer.why_not_into_open_session(), self._window, ui_state=self._ui_state
        )
        dialog.source_picked.connect(self._read)
        dialog.preview_requested.connect(lambda: self._start(keep=False))
        dialog.import_requested.connect(lambda: self._start(keep=True))
        dialog.finished.connect(self._on_dialog_closed)
        self.dialog = dialog
        if self._ask is None:
            dialog.open()

    def _on_dialog_closed(self, _result: int) -> None:
        if self.dialog is not None:
            self.dialog.deleteLater()
        self.dialog = None
        if self._reading:
            self.importer.task.cancel()

    def _read(self, folder: Path) -> None:
        dialog = self.dialog
        if dialog is None:
            return
        dialog.show_reading()
        self._reading = True
        self.importer.read_source(Path(folder))

    def _on_source_read(self, source: object) -> None:
        self._reading = False
        dialog = self.dialog
        if dialog is None:
            return
        availability = part_availability(source.state, source.same_dataset, source.facts, self.importer.target_facts())  # type: ignore[attr-defined]
        dialog.show_source(source, availability)  # type: ignore[arg-type]

    def _on_failed(self, message: str) -> None:
        if self._reading and self.dialog is not None:
            self._reading = False
            self.dialog.show_source_error(message)
            return
        self._reading = False
        self._show(message)

    # -- Preview / Import --------------------------------------------------------------------------------------------------

    def _start(self, *, keep: bool) -> None:
        dialog = self.dialog
        if dialog is None or dialog.source() is None:
            return
        source, choices, label = dialog.source(), dialog.choices(), dialog.new_session_label()
        assert source is not None
        imported, existing = self.importer.placement_questions(source, choices, into_new=label is not None)
        if imported:
            placement = self._question("imported_rois")
            if placement is None:
                return
            choices = replace(choices, placement=placement)
        if existing:
            follow = self._question("existing_rois")
            if follow is None:
                return
            choices = replace(choices, existing_rois_follow=bool(follow))
        try:
            self.importer.start(source, choices, new_session_label=label, keep_when_ready=keep)
        except RuntimeError as exc:
            self._show(str(exc))
            return
        logger.info("session_parts.started source=%s keep=%s into=%s", source.label, keep, "new" if label else "open")
        dialog.accept()

    def _question(self, kind: str) -> object:
        """The placement questions (D3). "imported_rois" -> PLACE_ON_PIXELS / PLACE_BY_NUMBERS; "existing_rois" -> True (they move with
        the new rotation / crop) / False (they keep their numbers); None = Cancel."""
        if self._ask is not None:
            return self._ask(kind)
        box = QMessageBox(self._window)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(TITLE)
        if kind == "imported_rois":
            box.setText("Rotation, flip or crop differ between the two sessions. How should the imported ROIs be placed?")
            box.setInformativeText(
                "Same camera pixels: they cover the same particles as in the source (recommended).\n"
                "As numbers: the same place in the displayed image; on other particles if the image is turned or cropped differently."
            )
            first = box.addButton("Same Camera Pixels", QMessageBox.ButtonRole.AcceptRole)
            second = box.addButton("Copy as Numbers", QMessageBox.ButtonRole.ActionRole)
            answers = {first: PLACE_ON_PIXELS, second: PLACE_BY_NUMBERS}
        else:
            box.setText("The import changes the rotation, flip or crop. What should this session's own ROIs do?")
            box.setInformativeText(
                "Move with it: they stay on the same particles (as when you rotate in the Image tools tab; recommended).\n"
                "Keep their numbers: they stay at the same place in the displayed image."
            )
            first = box.addButton("Move with It", QMessageBox.ButtonRole.AcceptRole)
            second = box.addButton("Keep Their Numbers", QMessageBox.ButtonRole.ActionRole)
            answers = {first: True, second: False}
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(first)
        box.exec()
        return answers.get(box.clickedButton())

    # -- the preview strip and messages ------------------------------------------------------------------------------------

    def _on_preview_changed(self, summary: str) -> None:
        if self.preview_bar is not None:
            self.preview_bar.show_preview(summary, self.importer.notes())

    def _show(self, text: str) -> None:
        self.status_message.emit(text)
        if self._ask is not None:
            self._ask("message", text=text)
            return
        QMessageBox.warning(self._window, TITLE, text)
