"""The status-bar strip shown while a session-parts import is previewed: what is previewed (the report's notes in its tooltip), Keep and
Revert. Display only: the wiring (`app_wiring/session_parts_menu.py`) connects the buttons to the import's `keep` / `revert` and calls
`show_preview` with the import's summary ("" hides the strip). Design: `docs/session_parts_import_design_2026-12-22.md` section 6.
"""

from __future__ import annotations

from collections.abc import Sequence

from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget


class SessionPartsPreviewBar(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel("", self)
        self.keep_button = QPushButton("Keep", self)
        self.keep_button.setToolTip("Keep the import: it is saved, the session as it was is kept as a backup file, Undo takes it back.")
        self.revert_button = QPushButton("Revert", self)
        self.revert_button.setToolTip("Put everything back as it was. Nothing was saved.")
        layout.addWidget(self.label)
        layout.addWidget(self.keep_button)
        layout.addWidget(self.revert_button)
        self.setVisible(False)

    def show_preview(self, summary: str, notes: Sequence[str] = ()) -> None:
        self.label.setText(summary)
        tip = "\n".join(f"- {note}" for note in notes)
        self.label.setToolTip(tip or summary)
        self.setVisible(bool(summary))
