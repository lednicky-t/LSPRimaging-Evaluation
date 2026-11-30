"""Help -> Getting started: the path from opening a dataset to a result, one short page per step (2026-11-30).

Screen purpose: tell a new user what to do next and where to find it. It explains; it changes nothing in the app.

Main user actions: pick a step in the list (or Previous / Next), read it, keep working: the window is non-modal, so the user can follow a
step in the app while it stays open.

Layout:
- Left: the list of steps (``help_content.GETTING_STARTED``), the open one highlighted.
- Right: the page of that step: title, a "Where:" line (menu or panel, with the real keys), then the text.
- Bottom: Previous, Next, Close.

States: opens at the step last viewed (the first one the first time); Previous is off on the first step, Next on the last.
Validation / errors: none (read only). Unknown shortcut ids in the text stay visible as ``[[id]]`` and are logged (``help_content``).

The words live in ``help_content.py``; this file only shows them.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QListWidget, QPushButton, QTextBrowser, QVBoxLayout, QWidget

from .help_content import GETTING_STARTED, step_html

DEFAULT_SIZE = (820, 520)
_LIST_WIDTH = 230


class GettingStartedDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Getting started")
        self.setModal(False)

        self.steps = QListWidget(self)
        self.steps.setFixedWidth(_LIST_WIDTH)
        self.steps.setAccessibleName("Steps")
        for step in GETTING_STARTED:
            self.steps.addItem(step.title)

        self.page = QTextBrowser(self)
        self.page.setOpenLinks(False)
        self.page.setAccessibleName("Step text")

        self.previous_button = QPushButton("Previous", self)
        self.next_button = QPushButton("Next", self)
        self.close_button = QPushButton("Close", self)
        buttons = QHBoxLayout()
        buttons.addWidget(self.previous_button)
        buttons.addWidget(self.next_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)

        body = QHBoxLayout()
        body.addWidget(self.steps)
        body.addWidget(self.page, 1)
        layout = QVBoxLayout(self)
        layout.addLayout(body, 1)
        layout.addLayout(buttons)

        self.steps.currentRowChanged.connect(self._show_row)
        self.previous_button.clicked.connect(lambda: self.show_step(self.current_step() - 1))
        self.next_button.clicked.connect(lambda: self.show_step(self.current_step() + 1))
        self.close_button.clicked.connect(self.close)
        self.resize(*DEFAULT_SIZE)
        self.show_step(0)

    def current_step(self) -> int:
        return self.steps.currentRow()

    def show_step(self, index: int) -> None:
        """Open step ``index`` (clamped to the first and last)."""
        self.steps.setCurrentRow(max(0, min(index, len(GETTING_STARTED) - 1)))

    def _show_row(self, row: int) -> None:
        if row < 0:
            return
        self.page.setHtml(step_html(GETTING_STARTED[row]))
        self.page.verticalScrollBar().setValue(0)
        self.previous_button.setEnabled(row > 0)
        self.next_button.setEnabled(row < len(GETTING_STARTED) - 1)

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)
