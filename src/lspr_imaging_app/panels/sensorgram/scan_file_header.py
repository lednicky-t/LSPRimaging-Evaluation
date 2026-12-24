"""The scan file in the Sensorgram's title row, between the title and the help / undock / close buttons:

    Sensorgram   …\\sessions\\2026-11-20_174644\\analysis\\scan.h5 · 201 MB          (i) [] x

- **Path**: cut at the left to the room there is (the session and the file name stay), the full path as its tooltip, right-click
  Open folder / Copy path (`PathLabel`).
- **Size** on disk; its tooltip has the rest of what was read (cubes saved, ROIs, wavelengths, file format, and that the next Update makes an
  older-format file smaller).

Display only: the facts are read off the GUI thread by `analysis/scan_file_line.ScanFileLine` (the same read as the Analysis tab's line);
`app_wiring/analysis_scan.py` connects it, `app_wiring/dock_layout.py` puts this widget in the dock's title row.
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QWidget

from lspr_ui import get_active_theme

from ...analysis.scan_store import ScanFileFacts
from ..dataset_manager.summary import format_bytes
from ..path_label import PathLabel

NOT_MADE_TEXT = "not made yet"
UNREADABLE_TEXT = "cannot be read"
SEPARATOR = " \u00b7 "
PATH_TIP = "The scan file the Sensorgram and Spectra are drawn from.\nRight-click: open the folder or copy the path."


def size_text(facts: ScanFileFacts | None) -> str:
    """What follows the path (pure: tested without a window)."""
    if facts is None:
        return NOT_MADE_TEXT
    if facts.error:
        return f"{format_bytes(facts.size_bytes)}, {UNREADABLE_TEXT}"
    return format_bytes(facts.size_bytes)


def size_tooltip(facts: ScanFileFacts | None) -> str:
    """The rest of what was read from the file (pure)."""
    if facts is None:
        return "No scan file yet: Update makes it."
    if facts.error:
        return f"The scan file cannot be read: {facts.error}"
    tip = (
        f"Size on disk: {format_bytes(facts.size_bytes)}\n{facts.cubes_saved:,} of {facts.cubes:,} cubes saved, {facts.rois:,} ROIs, "
        f"{facts.wavelengths} wavelengths, file format {facts.schema_version}."
    )
    if facts.needs_conversion():
        tip += "\n\nAn older format: the next Update converts it once to the smaller format (about 3x smaller; its results are kept)."
    return tip


class ScanFileHeader(QWidget):
    """Path and size of the open session's scan file; empty without a session. Shrinks to nothing, so it never sets the panel's width."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._path_label = PathLabel(self, elide=Qt.TextElideMode.ElideLeft, fill=False)
        self._size_label = QLabel(self)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 4, 0)
        layout.setSpacing(0)
        layout.addWidget(self._path_label)
        layout.addWidget(self._size_label)
        layout.addStretch(1)
        self.show_facts(None, None)

    def minimumSizeHint(self):  # Qt override: the title row may be narrow; the path gives way first, then the size
        hint = super().minimumSizeHint()
        hint.setWidth(0)
        return hint

    def show_facts(self, path: Path | None, facts: ScanFileFacts | None) -> None:
        """The scan file of the open session (None: no session, nothing shown) and what was read from it (None: no file yet)."""
        theme = get_active_theme()  # set on every update, so a theme change is followed
        for label in (self._path_label, self._size_label):
            label.setStyleSheet(f"color: {theme.text_muted}; font-weight: 400; background: transparent;")
        self._path_label.set_path(path, tooltip=None if path is None else f"{path}\n\n{PATH_TIP}")
        self._size_label.setText("" if path is None else f"{SEPARATOR}{size_text(facts)}")
        self._size_label.setToolTip("" if path is None else size_tooltip(facts))

    def path_label(self) -> PathLabel:
        return self._path_label

    def size_label_text(self) -> str:
        return self._size_label.text()
