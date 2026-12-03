"""File -> Session -> Find Sessions (2026-12-03): look through a folder and all its subfolders for saved sessions and pick one to open.

Screen purpose: find a session without remembering where its dataset is, and tell sessions apart before opening one.

Main user actions: choose a folder, Search (Stop); type in the filter box (folder, session, dataset type, group names and step notes are searched); sort by a column; select
a row to read its summary; Open (or double-click); Show Folder.

Layout::

    Folder [ .................................................. ] [Browse...] [Search] [Stop]
    Filter [ .................................................. ]
    | Folder | Session | Last saved | Dataset | Cubes x wl | Data size | Session size | ROIs | Groups | Plan |
    summary of the selected session
    status: progress, counts, what could not be read                        [Show Folder] [Open] [Close]

Important states: nothing searched yet; searching (rows appear as each dataset is read); nothing found; a dataset or session that cannot be read keeps its row and says why.

Display only: the search is `dataset/session_search.py` (reads, writes nothing), run by `SessionSearchTask`; opening is the owner's (`open_requested`, the File menu).
The folder, the window's size and the table's columns and order are remembered.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QByteArray, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..dataset.session_search import FoundSession, SearchReport
from ..dataset.session_search_task import SessionSearchTask
from ..storage.ui_state_keys import SESSION_SEARCH_FOLDER, SESSION_SEARCH_GEOMETRY, SESSION_SEARCH_HEADER, read
from .dataset_manager.sessions import session_label
from .dataset_manager.summary import format_bytes
from .ui_state import UiStateStore

logger = logging.getLogger(__name__)

COLUMNS = ("Folder", "Session", "Last saved", "Dataset", "Cubes × λ", "Data size", "Session size", "ROIs", "Groups", "Plan")
COL_FOLDER, COL_SESSION, COL_SAVED, COL_TYPE, COL_SHAPE, COL_DATA, COL_SIZE, COL_ROIS, COL_GROUPS, COL_PLAN = range(len(COLUMNS))
_NUMERIC = (COL_SHAPE, COL_DATA, COL_SIZE, COL_ROIS, COL_GROUPS)
_SORT_ROLE = Qt.ItemDataRole.UserRole + 1
_ROW_ROLE = Qt.ItemDataRole.UserRole + 2
_LISTED_NOTES = 12
_LISTED_PROBLEMS = 20
HINT_START = "Pick a folder and press Search. The folder and all its subfolders are looked through; nothing is changed."


def duration_text(seconds: float) -> str:
    """``5025.0`` -> ``"1 h 23 min"``; under an hour minutes and seconds, under a minute seconds."""
    whole = int(round(max(seconds, 0.0)))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes:02d} min"
    return f"{minutes} min {secs:02d} s" if minutes else f"{secs} s"


def _count(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def plan_text(found: FoundSession) -> str:
    plan = found.plan
    if not plan.known:
        return "unknown"
    if not plan.steps:
        return "no steps"
    length = duration_text(plan.seconds) if plan.seconds is not None else _count(plan.cubes or 0, "cube")
    return f"{_count(plan.steps, 'step')} · {length}"


def saved_text(found: FoundSession) -> str:
    return "never" if found.saved_unix_s is None else datetime.fromtimestamp(found.saved_unix_s).strftime("%Y-%m-%d %H:%M")


def rois_text(found: FoundSession) -> str:
    if found.rois is None:
        return "?"
    return f"{found.rois} + {found.reference_rois} ref" if found.reference_rois else str(found.rois)


def relative_folder(home: Path, root: Path) -> str:
    try:
        relative = home.relative_to(root)
    except ValueError:
        return str(home)
    return home.name if str(relative) == "." else str(relative)


def summary_text(found: FoundSession) -> str:
    """Everything known about one session, for the box under the table."""
    data = found.dataset
    lines = [f"{session_label(found.record)}{'   (opens with the dataset)' if found.active else ''}", f"Folder: {found.home}"]
    if found.problem:
        lines.append(f"Note: {found.problem}")
    lines.append(f"Last saved: {saved_text(found)} · session {found.record.session_id} · {format_bytes(found.session_bytes)}")
    if data.type_label:
        span = "" if data.wavelength_span_nm is None else f" ({data.wavelength_span_nm[0]:g} to {data.wavelength_span_nm[1]:g} nm)"
        lines.append(
            f"Dataset: {data.type_label} · {_count(data.images, 'image')}: {_count(data.cubes, 'cube')} × {_count(data.wavelengths, 'wavelength')}{span}"
            + ("" if data.data_bytes is None else f" · {format_bytes(data.data_bytes)}")
        )
        recorded = "no image timestamps" if data.recorded_s is None else duration_text(data.recorded_s)
        lines.append(f"Recording time (first to last image): {recorded}")
    else:
        lines.append(f"Dataset: not found. {data.problem}".rstrip())
    if found.rois is not None:
        groups = found.group_names or ()
        listed = f": {', '.join(groups)}" if groups else ""
        lines.append(f"ROIs: {found.rois} sample, {found.reference_rois} reference · {_count(len(groups), 'group')}{listed}")
        lines.append(f"Mask changes: {found.masks} · analysis scan: {'yes' if found.has_scan else 'no'}")
    lines.append(f"Experiment plan: {plan_text(found)}")
    if found.plan.notes:
        shown = [f"  {number}. {note or '(no note)'}" for number, note in enumerate(found.plan.notes[:_LISTED_NOTES], start=1)]
        if len(found.plan.notes) > _LISTED_NOTES:
            shown.append(f"  ... {len(found.plan.notes) - _LISTED_NOTES} more steps")
        lines.extend(shown)
    return "\n".join(lines)


class _Item(QTableWidgetItem):
    """A cell that sorts by its number (or text key), not by what is printed."""

    def __init__(self, text: str, key: object) -> None:
        super().__init__(text)
        self.setData(_SORT_ROLE, key)
        self.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        return self.data(_SORT_ROLE) < other.data(_SORT_ROLE)


def _cells(found: FoundSession, root: Path) -> list[tuple[str, object]]:
    """(text, sort key) per column; a missing number sorts below every real one."""
    data, plan = found.dataset, found.plan
    folder = relative_folder(found.home, root)
    name = session_label(found.record) + (" (active)" if found.active else "")
    groups = None if found.group_names is None else len(found.group_names)
    return [
        (folder, folder.lower()),
        (name, found.record.created_at_utc),
        (saved_text(found), -1.0 if found.saved_unix_s is None else float(found.saved_unix_s)),
        (data.type_label or "not found", data.type_label.lower()),
        (f"{data.cubes:,} × {data.wavelengths}" if data.type_label else "", float(data.cubes * data.wavelengths) if data.type_label else -1.0),
        ("" if data.data_bytes is None else format_bytes(data.data_bytes), -1.0 if data.data_bytes is None else float(data.data_bytes)),
        (format_bytes(found.session_bytes), float(found.session_bytes)),
        (rois_text(found), -1.0 if found.rois is None else float(found.rois)),
        ("?" if groups is None else str(groups), -1.0 if groups is None else float(groups)),
        (plan_text(found), f"{plan.seconds if plan.seconds is not None else (plan.cubes or 0):020.3f}" if plan.steps else ""),
    ]


class SessionFinderDialog(QDialog):
    """The Find Sessions window; see the module docstring."""

    open_requested = pyqtSignal(object, str)  # (dataset home, session id)

    def __init__(self, task: SessionSearchTask, ui_state: UiStateStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._task = task
        self._ui_state = ui_state
        self._root = Path()
        self._rows: list[FoundSession] = []
        self._search_text: list[str] = []  # per row of `_rows`: what the filter looks in
        self.setWindowTitle("Find Sessions")
        self.resize(1060, 600)

        self.folder_edit = QLineEdit(self)
        self.folder_edit.setPlaceholderText("Folder to look through (with all its subfolders)")
        self.browse_button = QPushButton("Browse...", self)
        self.search_button = QPushButton("Search", self)
        self.stop_button = QPushButton("Stop", self)
        self.stop_button.setToolTip("Stop searching; what was found stays in the list.")
        self.filter_edit = QLineEdit(self)
        self.filter_edit.setPlaceholderText("Filter: folder, session, dataset type, group name or step note")
        self.filter_edit.setClearButtonEnabled(True)
        self.table = QTableWidget(0, len(COLUMNS), self)
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        header.setSectionsMovable(True)
        for column, width in ((COL_FOLDER, 220), (COL_SESSION, 170), (COL_SAVED, 115), (COL_TYPE, 100), (COL_SHAPE, 85), (COL_DATA, 80), (COL_SIZE, 90), (COL_ROIS, 80), (COL_GROUPS, 55)):
            self.table.setColumnWidth(column, width)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(COL_SAVED, Qt.SortOrder.DescendingOrder)  # the newest first
        self.summary = QPlainTextEdit(self)
        self.summary.setReadOnly(True)
        self.status = QLabel(HINT_START, self)
        self.status.setWordWrap(True)
        self.folder_button = QPushButton("Show Folder", self)
        self.folder_button.setToolTip("Open the dataset folder of the selected session in File Explorer.")
        self.open_button = QPushButton("Open", self)
        self.open_button.setToolTip("Open the dataset of the selected session, with that session.")
        self.close_button = QPushButton("Close", self)
        for button in (self.browse_button, self.search_button, self.stop_button, self.folder_button, self.open_button, self.close_button):
            button.setAutoDefault(False)  # Enter in a field must not press whichever button Qt picks

        top = QHBoxLayout()
        top.addWidget(QLabel("Folder", self))
        top.addWidget(self.folder_edit, 1)
        for button in (self.browse_button, self.search_button, self.stop_button):
            top.addWidget(button)
        splitter = QSplitter(Qt.Orientation.Vertical, self)
        splitter.addWidget(self.table)
        splitter.addWidget(self.summary)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setChildrenCollapsible(False)
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        for button in (self.folder_button, self.open_button, self.close_button):
            bottom.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.filter_edit)
        layout.addWidget(splitter, 1)
        layout.addLayout(bottom)

        self.browse_button.clicked.connect(lambda _checked=False: self._browse())
        self.search_button.clicked.connect(lambda _checked=False: self.search())
        self.folder_edit.returnPressed.connect(self.search)
        self.stop_button.clicked.connect(lambda _checked=False: task.cancel())
        self.filter_edit.textChanged.connect(lambda _text: self._apply_filter())
        self.table.itemSelectionChanged.connect(self._show_selected)
        self.table.itemDoubleClicked.connect(lambda _item: self._open_selected())
        self.open_button.clicked.connect(lambda _checked=False: self._open_selected())
        self.folder_button.clicked.connect(lambda _checked=False: self._show_folder())
        self.close_button.clicked.connect(lambda _checked=False: self.close())
        task.found.connect(self._add_rows)
        task.task_progress.connect(self._on_progress)
        task.completed.connect(self._on_completed)
        task.failed.connect(lambda message: self.status.setText(f"The search failed: {message}"))
        task.cancelled.connect(lambda: self.status.setText(f"Stopped. {self._found_text()}"))
        task.running_changed.connect(lambda _running: self._sync_buttons())
        self._restore()
        self._sync_buttons()

    # -- public -----------------------------------------------------------------------------------------------------------------

    def present(self, suggested: Path | None = None) -> None:
        """Show the window. `suggested`: the folder offered when none was searched before."""
        if not self.folder_edit.text() and suggested is not None:
            self.folder_edit.setText(str(suggested))
        self.show()
        self.raise_()
        self.activateWindow()

    def search(self) -> None:
        text = self.folder_edit.text().strip().strip('"')
        if not text or not Path(text).is_dir():
            self.status.setText("Pick a folder first." if not text else f"Folder not found: {text}")
            return
        if self._task.is_running():
            self.status.setText("A search is already running.")
            return
        self._ui_state.set(SESSION_SEARCH_FOLDER.key, text)
        self._root = Path(text)
        self._rows, self._search_text = [], []
        self.table.setRowCount(0)
        self.summary.clear()
        self.status.setToolTip("")
        self.status.setText("Searching...")
        self._task.start(self._root)

    def rows(self) -> list[FoundSession]:
        """The sessions found, in the order they arrived."""
        return list(self._rows)

    def selected(self) -> FoundSession | None:
        items = self.table.selectedItems()
        if not items or self.table.isRowHidden(items[0].row()):
            return None
        return self._rows[self.table.item(items[0].row(), 0).data(_ROW_ROLE)]

    # -- search results ---------------------------------------------------------------------------------------------------------

    def _add_rows(self, found: list[FoundSession]) -> None:
        self.table.setSortingEnabled(False)  # a sorting table would move a row while its cells are still being put in
        for session in found:
            index = len(self._rows)
            self._rows.append(session)
            cells = _cells(session, self._root)
            row = self.table.rowCount()
            self.table.insertRow(row)
            for column, (text, key) in enumerate(cells):
                item = _Item(text, key)
                item.setData(_ROW_ROLE, index)
                item.setToolTip(str(session.home) if column == COL_FOLDER else session.problem or session.dataset.problem)
                if column in _NUMERIC:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row, column, item)
            words = [text for text, _key in cells] + list(session.group_names or ()) + list(session.plan.notes) + [str(session.home)]
            self._search_text.append("\n".join(words).lower())
        self.table.setSortingEnabled(True)
        self._apply_filter()

    def _apply_filter(self) -> None:
        wanted = self.filter_edit.text().strip().lower()
        for row in range(self.table.rowCount()):
            index = self.table.item(row, 0).data(_ROW_ROLE)
            self.table.setRowHidden(row, bool(wanted) and wanted not in self._search_text[index])
        self._show_selected()

    def _found_text(self) -> str:
        homes = len({session.home for session in self._rows})
        return f"{_count(len(self._rows), 'session')} in {_count(homes, 'dataset')}."

    def _on_progress(self, _task_id: str, _label: str, _fraction: float, message: str) -> None:
        if self._task.is_running():
            self.status.setText(message)

    def _on_completed(self, report: SearchReport) -> None:
        text = f"{self._found_text()} {_count(report.folders, 'folder')} searched."
        if not report.sessions:
            text = f"No sessions found. {_count(report.folders, 'folder')} searched."
        listed = ""
        if report.problems:
            lines = list(report.problems[:_LISTED_PROBLEMS])
            if len(report.problems) > _LISTED_PROBLEMS:
                lines.append(f"... {len(report.problems) - _LISTED_PROBLEMS} more")
            listed = "Could not be read:\n" + "\n".join(lines)
            text += f" {len(report.problems)} could not be read"
            if self.selected() is None:
                self.summary.setPlainText(listed)
                text += " (listed below)."
            else:  # the box shows the selected session
                text += " (point at this line for the list)."
        self.status.setText(text)
        self.status.setToolTip(listed)

    # -- the selected row -------------------------------------------------------------------------------------------------------

    def _show_selected(self) -> None:
        session = self.selected()
        if session is not None:
            self.summary.setPlainText(summary_text(session))
        elif self.table.rowCount():
            self.summary.clear()
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        running = self._task.is_running()
        self.search_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        chosen = self.selected() is not None
        self.open_button.setEnabled(chosen)
        self.folder_button.setEnabled(chosen)

    def _open_selected(self) -> None:
        session = self.selected()
        if session is None:
            return
        self.hide()
        self.open_requested.emit(session.home, session.record.session_id)

    def _show_folder(self) -> None:
        session = self.selected()
        if session is None:
            return
        try:
            os.startfile(str(session.home))  # Windows: opens File Explorer
        except OSError as exc:
            self.status.setText(f"Could not open the folder: {exc}")

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Folder to look through", self.folder_edit.text())
        if folder:
            self.folder_edit.setText(str(Path(folder)))

    # -- remembered state -------------------------------------------------------------------------------------------------------

    def _restore(self) -> None:
        folder = read(self._ui_state, SESSION_SEARCH_FOLDER)
        if isinstance(folder, str):
            self.folder_edit.setText(folder)
        for key, apply in ((SESSION_SEARCH_GEOMETRY, self.restoreGeometry), (SESSION_SEARCH_HEADER, self.table.horizontalHeader().restoreState)):
            saved = read(self._ui_state, key)
            if isinstance(saved, str) and saved:
                try:
                    apply(QByteArray.fromBase64(saved.encode("ascii")))
                except (ValueError, UnicodeError):  # a damaged value: the default
                    logger.warning("Ignoring a damaged saved value of %s", key.key)

    def _remember_layout(self) -> None:
        for key, value in ((SESSION_SEARCH_GEOMETRY, self.saveGeometry()), (SESSION_SEARCH_HEADER, self.table.horizontalHeader().saveState())):
            self._ui_state.set(key.key, bytes(value.toBase64()).decode("ascii"))

    def hideEvent(self, event) -> None:  # type: ignore[override]  # closing, Escape and opening a session all end here
        self._remember_layout()
        super().hideEvent(event)
