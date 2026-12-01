"""The result window of a Chromatic Run with "Check stability across dataset" ticked in the gear popover (2026-12-01).

Screen purpose: say, in one sentence and one small table, whether the one chromatic correction the app applies fits every cube of the run -
and if not, which cube is worst and by how many pixels.
Main user actions: read it; close it. (Display only: the numbers are `chromatic/stability.StabilityResult`; nothing is computed here, and
nothing in the app changes when this window opens or closes.)
Layout:
- Top: the verdict sentence (green "Stable." / red "Not stable.") with the worst cube, its px shift and the size of the correction itself.
- Centre: one row per cube measured (the reference cube first marked "reference"): cube, place in the run, landmarks kept, the worst-point
  and rms difference from the reference cube's correction (px), the wavelength where it is worst, and the cube's own fit error.
  The worst row is bold; rows above the limit are red; a cube that could not be measured shows why in place of the numbers.
- Bottom: how to read the numbers (units, what the noise floor is), and Close.
Important states: stable / not stable / some cube could not be measured / only the reference cube exists (nothing to compare).
Validation: none. Error messages: a failed cube's own message, in its row.

Non-modal, deleted when closed (`WA_DeleteOnClose`); a new check opens a new window.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lspr_ui import get_active_theme

from ...image_tools.chromatic.stability import STABLE_MAX_PX, CubeStability, StabilityResult

COLUMNS = ("Cube", "In the run", "Landmarks", "Worst point (px)", "RMS (px)", "Worst at", "Own fit error (px)")

HOW_TO_READ = (
    "How to read this: each cube was measured on its own reference-wavelength picture, so a shift of the whole sample between cubes does not "
    "count. The numbers are distances in pixels of the processed image (after rotate / flip / crop), taken over the whole image and every "
    "wavelength: \"worst point\" is the largest, \"RMS\" the typical one. Two measurements of the same cube already differ by about 0.07 px "
    f"RMS (0.24 px at the worst point), so up to {STABLE_MAX_PX:g} px is measurement noise, not drift. Nothing was changed: the correction "
    "in use is the same as before."
)


def headline_text(result: StabilityResult) -> str:
    """The verdict as one or two sentences (pure, so it can be tested without a window)."""
    extent = f"The correction itself moves points by up to {result.correction_px:.1f} px."
    worst = result.worst
    parts: list[str] = []
    if worst is None and not result.failed:
        return f"Only cube {result.baseline_cube} exists to measure, so there is nothing to compare. {extent}"
    if result.stable:
        parts.append(
            f"Stable. The correction found on {len(result.compared)} other cube{'s' if len(result.compared) != 1 else ''} differs from "
            f"cube {result.baseline_cube}'s by at most {worst.max_px:.2f} px (worst point of the whole image, any wavelength)."
        )
    else:
        if worst is not None and worst.max_px > result.stable_max_px:
            parts.append(
                f"Not stable. Cube {worst.cube_index} ({worst.run_fraction:.0%} through the run) differs from cube {result.baseline_cube}'s "
                f"correction by {worst.max_px:.2f} px at the worst point ({worst.worst_wavelength_nm:g} nm), {worst.rms_px:.2f} px RMS."
            )
        elif worst is not None:
            parts.append(
                f"The cubes that could be measured agree (worst difference {worst.max_px:.2f} px), but not every cube could be measured."
            )
        if result.failed:
            names = ", ".join(str(row.cube_index) for row in result.failed)
            parts.append(f"Could not be measured: cube {names} (reason in the table).")
    parts.append(extent)
    return " ".join(parts)


def _row_cells(row: CubeStability) -> list[str]:
    place = f"{row.run_fraction:.0%}"
    if row.error:
        return [str(row.cube_index), place, "-", row.error, "", "", ""]
    if row.is_reference:
        return [f"{row.cube_index} (reference)", place, str(row.kept_count), "-", "-", "-", f"{row.fit_error_px:.2f}"]
    return [
        str(row.cube_index), place, str(row.kept_count), f"{row.max_px:.2f}", f"{row.rms_px:.2f}",
        f"{row.worst_wavelength_nm:g} nm", f"{row.fit_error_px:.2f}",
    ]


class ChromaticStabilityDialog(QDialog):
    def __init__(self, result: StabilityResult, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Chromatic correction: stability across the run")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setModal(False)
        self.resize(760, 420)
        theme = get_active_theme()

        layout = QVBoxLayout(self)
        self._headline = QLabel(headline_text(result), self)
        self._headline.setWordWrap(True)
        if result.worst is None and not result.failed:
            colour = theme.text_muted  # nothing to compare: neither good nor bad news
        else:
            colour = theme.accent_green if result.stable else theme.accent_red
        self._headline.setStyleSheet(f"font-size: 13px; font-weight: 600; color: {colour};")
        layout.addWidget(self._headline)

        self._table = QTableWidget(len(result.rows), len(COLUMNS), self)
        self._table.setHorizontalHeaderLabels(list(COLUMNS))
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setStretchLastSection(True)
        worst = result.worst
        for r, row in enumerate(result.rows):
            for c, text in enumerate(_row_cells(row)):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | (Qt.AlignmentFlag.AlignLeft if c in (0, 5) else Qt.AlignmentFlag.AlignRight))
                if row.error and c == 3:
                    item.setForeground(QColor(theme.accent_red))
                elif not row.is_reference and not row.error and row.max_px > result.stable_max_px and c in (3, 4):
                    item.setForeground(QColor(theme.accent_red))
                if worst is not None and row is worst:
                    font = QFont(item.font())
                    font.setBold(True)
                    item.setFont(font)
                self._table.setItem(r, c, item)
            if row.error:
                self._table.setSpan(r, 3, 1, len(COLUMNS) - 3)  # the reason has the room of the number columns
        layout.addWidget(self._table, 1)

        note = QLabel(HOW_TO_READ, self)
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme.text_dim}; font-size: 11px;")
        layout.addWidget(note)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close = QPushButton("Close", self)
        close.clicked.connect(self.close)
        buttons.addWidget(close)
        layout.addLayout(buttons)

    def headline(self) -> str:
        return self._headline.text()

    def table(self) -> QTableWidget:
        return self._table
