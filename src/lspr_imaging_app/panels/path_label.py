"""A path shown on one line: shortened in the middle to the width it is given, the full path as its tooltip, and a right-click menu with
**Open folder** and **Copy path**. Used by the dataset info row (menu bar) and the Sensorgram's scan-file header.

- The path may be a folder (the dataset) or a file (``scan.h5``): Open folder opens the folder itself, or the folder that holds the file.
- The menu offers only what can be done now: no path, no menu; a folder that does not exist (any more), no Open folder.
- An action that fails says why next to the pointer (a tooltip), never silently.
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QPoint, QSize, Qt, QUrl
from PyQt6.QtGui import QContextMenuEvent, QCursor, QDesktopServices, QGuiApplication, QResizeEvent
from PyQt6.QtWidgets import QLabel, QMenu, QSizePolicy, QToolTip, QWidget

from .menu_icons import give_icon

OPEN_FOLDER_TEXT = "Open folder"
COPY_PATH_TEXT = "Copy path"


class PathLabel(QLabel):
    """A label that shortens its text to the width it is given (and may shrink to nothing), with the path's right-click menu.

    ``elide``: where the text is cut, in the middle (default) or at the left (keeps the end of a long path: the session and file name).
    ``fill``: take all the room given (default); False = no wider than the whole text, so what follows sits right after it."""

    def __init__(self, parent: QWidget | None = None, *, elide: Qt.TextElideMode = Qt.TextElideMode.ElideMiddle, fill: bool = True) -> None:
        super().__init__(parent)
        self._full_text = ""
        self._path: Path | None = None
        self._elide_mode = elide
        horizontal = QSizePolicy.Policy.Ignored if fill else QSizePolicy.Policy.Maximum
        self.setSizePolicy(horizontal, QSizePolicy.Policy.Preferred)

    def sizeHint(self) -> QSize:  # Qt override: the whole text
        return QSize(self.fontMetrics().horizontalAdvance(self._full_text) + 4, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:  # Qt override: may shrink to nothing
        return QSize(0, super().minimumSizeHint().height())

    # -- what is shown ---------------------------------------------------------------------------------------------------

    def set_full_text(self, text: str) -> None:
        """Text without a path behind it (e.g. "No dataset loaded"): no menu."""
        self.set_path(None, text)

    def set_path(self, path: Path | None, text: str | None = None, tooltip: str | None = None) -> None:
        """Show ``text`` (default: the path) for ``path``; ``tooltip`` defaults to the full path. ``path`` None: plain text, no menu."""
        self._path = None if path is None else Path(path)
        self._full_text = text if text is not None else ("" if path is None else str(path))
        self.setToolTip(tooltip if tooltip is not None else ("" if path is None else str(path)))
        self.updateGeometry()
        self._elide()

    def path(self) -> Path | None:
        return self._path

    def full_text(self) -> str:
        return self._full_text

    def resizeEvent(self, event: QResizeEvent | None) -> None:  # Qt override
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        shown = self.fontMetrics().elidedText(self._full_text, self._elide_mode, max(self.width(), 0))
        if shown != self.text():
            self.setText(shown)

    # -- the menu --------------------------------------------------------------------------------------------------------

    def folder(self) -> Path | None:
        """The folder Open folder opens: the path itself when it is a folder, else the folder that holds it; None when there is none on disk."""
        if self._path is None:
            return None
        folder = self._path if self._path.is_dir() else self._path.parent
        return folder if folder.is_dir() else None

    def build_menu(self) -> QMenu | None:
        """The right-click menu as it is now (None: nothing can be done, no menu opens)."""
        if self._path is None:
            return None
        menu = QMenu(self)
        if self.folder() is not None:
            give_icon(menu.addAction(OPEN_FOLDER_TEXT, self.open_folder), "folder")
        give_icon(menu.addAction(COPY_PATH_TEXT, self.copy_path), "copy")
        return menu

    def contextMenuEvent(self, event: QContextMenuEvent | None) -> None:  # Qt override
        menu = self.build_menu()
        if menu is None or event is None:
            return
        menu.exec(event.globalPos())
        menu.deleteLater()

    def open_folder(self) -> bool:
        """Open the folder in the system's file browser; False (and says why) when it cannot."""
        folder = self.folder()
        if folder is None:
            self._say("The folder is not there (any more).")
            return False
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            self._say(f"Could not open the folder {folder}.")
            return False
        return True

    def copy_path(self) -> bool:
        """Put the full path on the clipboard."""
        clipboard = QGuiApplication.clipboard()
        if self._path is None or clipboard is None:
            return False
        clipboard.setText(str(self._path))
        self._say("Path copied.")
        return True

    def _say(self, message: str) -> None:
        QToolTip.showText(QCursor.pos() + QPoint(12, 12), message, self)
