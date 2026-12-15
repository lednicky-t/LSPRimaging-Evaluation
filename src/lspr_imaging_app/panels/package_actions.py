"""File -> Export -> Session Package... / Dataset with Sessions..., File -> Import -> Session Package... (2026-12-15).
Design: `docs/packages_2026-12-15.md`.

Display and dialogs only: what is packed and how is in `storage/session_package.py` and `dataset/packages.py`; the copying runs on
`dataset/package_task.py`'s thread and shows on the status bar's task indicator (progress, Cancel).

**Before a package is written** the session's pending edits are saved (`flush`, it returns once they are on disk) and nothing else
may be running (`busy`, the task indicator: a scan writing `scan.h5` while it is copied would give a damaged copy). While the
package job runs, the autosave holds off by itself (it waits for running tasks).

**An import** reads the package's `package.json`, compares the dataset it was made from with the open one and asks: the same
dataset -> a plain confirmation; another dataset -> a warning listing what differs, with the choice to leave the results out (they
were calculated from other images). The imported session becomes the active one when it is completely written.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path

from PyQt6.QtCore import QObject, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFileDialog, QMainWindow, QMenu, QMessageBox

from ..dataset import DatasetModule
from ..dataset.model import ImageDataset
from ..dataset.package_task import PackageTask
from ..dataset.packages import (
    DatasetPackageResult,
    build_dataset_package,
    compare_identities,
    dataset_identity,
    metadata_source_files,
)
from ..storage.package_files import PackageError, utc_stamp
from ..storage.session_coordinator import SessionCoordinator
from ..storage.session_index import session_dir_for
from ..storage.session_package import build_session_package, install_session_package, read_session_package
from ..storage.workspace import build_acquisition_metadata_payload
from .menu_icons import give_persistent_icon

logger = logging.getLogger(__name__)


class PackageActions(QObject):
    status_message = pyqtSignal(str)

    def __init__(
        self,
        export_menu: QMenu,
        import_menu: QMenu,
        window: QMainWindow,
        dataset: DatasetModule,
        sessions: SessionCoordinator,
        *,
        flush: Callable[[], None],
        ask: Callable[..., object] | None = None,
    ) -> None:
        """`flush` writes the session's pending edits and returns when they are on disk (`SessionAutosave.flush`). `ask` replaces
        the dialogs in tests: ``ask(kind, **details)`` returns the answer a dialog would."""
        super().__init__(window)
        self._window = window
        self._dataset = dataset
        self._sessions = sessions
        self._flush = flush
        self._ask = ask
        self._busy: Callable[[], bool] = lambda: False
        self._loaded: ImageDataset | None = None
        self.task = PackageTask(self)

        self.export_session_action = give_persistent_icon(export_menu.addAction("Session Package..."), "export")
        self.export_session_action.setToolTip(
            "Copy the active session (ROIs, masks, settings, scan results, ...) with the dataset's metadata into a new folder, to keep "
            "or to open on another computer that has the same dataset. The images are not included."
        )
        self.export_session_action.triggered.connect(self.export_session)
        self.export_dataset_action = give_persistent_icon(export_menu.addAction("Dataset with Sessions..."), "export")
        self.export_dataset_action.setToolTip(
            "Copy the whole dataset byte for byte (images, metadata files, RIs.txt) with all its sessions into a new folder. Nothing "
            "is converted, so every result stays valid. Needs as much free space as the dataset."
        )
        self.export_dataset_action.triggered.connect(self.export_dataset)
        self.import_session_action = give_persistent_icon(import_menu.addAction("Session Package..."), "import")
        self.import_session_action.setToolTip(
            "Add a session from a session package to the open dataset, as a new session (no session is replaced)."
        )
        self.import_session_action.triggered.connect(self.import_session)

        dataset.dataset_loaded.connect(self._on_loaded)
        dataset.dataset_cleared.connect(self._on_cleared)
        self.task.running_changed.connect(lambda _running: self._sync_enabled())
        self.task.failed.connect(self._on_failed)
        self._sync_enabled()

    # -- wiring -----------------------------------------------------------------------------------------------------------

    def set_busy_check(self, busy: Callable[[], bool]) -> None:
        """`busy()` is True while any task runs (`TaskIndicator.has_running`)."""
        self._busy = busy

    def _on_loaded(self, dataset: ImageDataset) -> None:
        self._loaded = dataset
        self._sync_enabled()

    def _on_cleared(self) -> None:
        self._loaded = None
        self._sync_enabled()

    def _sync_enabled(self) -> None:
        ready = self._loaded is not None and not self.task.is_running()
        for action in (self.export_session_action, self.export_dataset_action, self.import_session_action):
            action.setEnabled(ready)

    def _on_failed(self, message: str) -> None:
        self._show("warning", "Package", message)

    # -- dialogs (replaceable in tests) ----------------------------------------------------------------------------------

    def _show(self, level: str, title: str, text: str) -> None:
        if self._ask is not None:
            self._ask("message", level=level, title=title, text=text)
            return
        (QMessageBox.warning if level == "warning" else QMessageBox.information)(self._window, title, text)

    def _pick_folder(self, title: str) -> Path | None:
        start = self._loaded.home.parent if self._loaded is not None else Path.home()
        if self._ask is not None:
            answer = self._ask("folder", title=title, start=start)
            return Path(answer) if answer else None
        chosen = QFileDialog.getExistingDirectory(self._window, title, str(start))
        return Path(chosen) if chosen else None

    def _ready(self) -> tuple[ImageDataset, Path, str] | None:
        """The dataset, its home and the active session id, after saving pending edits; None (with the reason shown) if not ready."""
        dataset, home, session_id = self._loaded, self._sessions.home(), self._sessions.active_session_id()
        if dataset is None or home is None or session_id is None:
            self._show("warning", "Package", "Open a dataset first.")
            return None
        if self.task.is_running() or self._busy():
            self._show("warning", "Package", "Another task is running (see the status bar). Wait for it to finish, or cancel it, and try again.")
            return None
        self._flush()
        return dataset, home, session_id

    # -- export: session package -----------------------------------------------------------------------------------------

    def export_session(self) -> None:
        ready = self._ready()
        if ready is None:
            return
        dataset, home, session_id = ready
        destination = self._pick_folder("Folder to put the session package in")
        if destination is None:
            return
        record = next((r for r in self._sessions.sessions() if r.session_id == session_id), None)
        session = {"session_id": session_id, "label": record.label if record else None, "created_at_utc": record.created_at_utc if record else ""}
        metadata = self._dataset.rehydrated_acquisition_metadata()
        identity = dataset_identity(dataset, self._dataset.raw_plane_shape(), metadata)
        payload = build_acquisition_metadata_payload(metadata) if metadata is not None else None
        session_dir = session_dir_for(home, session_id)
        name = f"{home.name}_session_{session_id}_{utc_stamp()}"

        def job(progress, cancelled) -> Path:
            progress(0.0, "Looking for the metadata files...")
            return build_session_package(
                session_dir, destination, package_name=name, session=session, dataset=identity, metadata_payload=payload,
                metadata_files=metadata_source_files(dataset), progress=progress, cancelled=cancelled,
            )

        def done(folder: object) -> str:
            message = f"Session package written to {folder}."
            self.status_message.emit(message)
            logger.info("package.session_written folder=%s session=%s", folder, session_id)
            self._offer_open(Path(str(folder)), "Session package written", message)
            return message

        self.task.run("Session package", job, done)

    # -- export: dataset with sessions -----------------------------------------------------------------------------------

    def export_dataset(self) -> None:
        ready = self._ready()
        if ready is None:
            return
        dataset, _home, _session_id = ready
        destination = self._pick_folder("Folder to put the dataset copy in (it needs as much free space as the dataset)")
        if destination is None:
            return
        metadata = self._dataset.rehydrated_acquisition_metadata()
        identity = dataset_identity(dataset, self._dataset.raw_plane_shape(), metadata)
        sessions = [{"session_id": r.session_id, "label": r.label, "created_at_utc": r.created_at_utc} for r in self._sessions.sessions()]

        def job(progress, cancelled) -> DatasetPackageResult:
            return build_dataset_package(dataset, destination, identity=identity, sessions=sessions, progress=progress, cancelled=cancelled)

        def done(result: object) -> str:
            assert isinstance(result, DatasetPackageResult)
            message = (
                f"Dataset copied to {result.folder} ({result.file_count} files, {result.size_bytes / 1e9:.2f} GB). "
                f"To open the copy, open {result.open_folder}."
            )
            self.status_message.emit(message)
            logger.info("package.dataset_written folder=%s files=%d bytes=%d", result.folder, result.file_count, result.size_bytes)
            self._offer_open(result.folder, "Dataset copied", message)
            return message

        self.task.run("Dataset package", job, done)

    def _offer_open(self, folder: Path, title: str, message: str) -> None:
        if self._ask is not None:
            self._ask("message", level="info", title=title, text=message)
            return
        box = QMessageBox(QMessageBox.Icon.Information, title, message, QMessageBox.StandardButton.Ok, self._window)
        show = box.addButton("Show Folder", QMessageBox.ButtonRole.ActionRole)
        box.exec()
        if box.clickedButton() is show:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.fspath(folder)))

    # -- import ----------------------------------------------------------------------------------------------------------

    def import_session(self) -> None:
        dataset, home = self._loaded, self._sessions.home()
        if dataset is None or home is None:
            self._show("warning", "Import session package", "Open the dataset the session belongs to first.")
            return
        if self.task.is_running() or self._busy():
            self._show("warning", "Import session package", "Another task is running (see the status bar). Wait for it to finish, or cancel it, and try again.")
            return
        folder = self._pick_folder("Session package folder")
        if folder is None:
            return
        try:
            package = read_session_package(folder)
        except PackageError as exc:
            self._show("warning", "Import session package", str(exc))
            return
        current = dataset_identity(dataset, self._dataset.raw_plane_shape(), self._dataset.rehydrated_acquisition_metadata())
        differences = compare_identities(package.dataset, current)
        include_results = self._confirm_import(package.describe(), differences, package.has_results())
        if include_results is None:
            return
        original = package.session.get("label") or package.session.get("session_id") or "?"
        label = f"Imported: {original}"

        def job(progress, cancelled) -> str:
            return install_session_package(
                package, home, label=label, include_results=include_results, identity_differences=differences,
                progress=progress, cancelled=cancelled,
            )

        def done(session_id: object) -> str:
            if self._sessions.home() != home:  # the dataset changed meanwhile: the session is there, but not opened
                message = f"The session was imported into {home} as {label}; open that dataset to use it."
            else:
                self._sessions.switch_to(str(session_id))
                message = f"Session imported as {label} and opened" + ("" if include_results or not package.has_results() else " (without its results)") + "."
            self.status_message.emit(message)
            logger.info("package.session_imported home=%s session=%s same_dataset=%s results=%s", home, session_id, not differences, include_results)
            return message

        self.task.run("Session import", job, done)

    def _confirm_import(self, what: str, differences: list[str], has_results: bool) -> bool | None:
        """True: import with results, False: without, None: cancelled."""
        if self._ask is not None:
            answer = self._ask("import", what=what, differences=differences, has_results=has_results)
            return None if answer is None else bool(answer)
        if not differences:
            answer = QMessageBox.question(
                self._window, "Import session package",
                f"Add {what} to this dataset as a new session and open it?\n\nThe package was made from this dataset.",
            )
            return True if answer == QMessageBox.StandardButton.Yes else None
        box = QMessageBox(self._window)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Import session package: another dataset")
        box.setText(
            f"{what} was made from a different dataset:\n\n- " + "\n- ".join(differences)
            + "\n\nROIs and masks may not sit on the same features here."
            + ("\nIts results (scan, position check, plot exports) were calculated from the other images." if has_results else "")
        )
        without = box.addButton("Import Without Results" if has_results else "Import Anyway", QMessageBox.ButtonRole.AcceptRole)
        with_results = box.addButton("Import With Results", QMessageBox.ButtonRole.DestructiveRole) if has_results else None
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(without)
        box.exec()
        clicked = box.clickedButton()
        if clicked is cancel or clicked is None:
            return None
        return clicked is with_results
