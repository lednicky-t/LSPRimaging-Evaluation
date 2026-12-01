"""**Not attached to the app (hidden for the first stable release, 2026-12-01).** The "Position tuning" section of the ROIs tab: an empty home for the next methods that place a ROI better.

To bring it back when a method exists: build ``TuningTab(panel)`` in ``ribbon_build.build_chromatic_and_background_tabs``, attach it with ``RoiTab.add_tuning`` in ``ImagePanel._build_toolbar_and_layout`` (after ``build_roi_tab``), and call its ``refresh_theme`` from the panel's theme refresh.

What was here until 2026-11-30 (a lattice and a compass search over the baseline and signal steps, ranked by S/N, with crosses, Best and Accept) was removed: on the
real LbL session the S/N picks were not reproducible (held-out change about 0 %, worst -17 %), the placed ROIs were already within about 0.2 px of their blobs, and the
amplitude of the spectrum, which does follow the overlap, is given by the image without any scan. Record: ``docs/roi_tuning_objective_vs_blob_2026-11-30.md``;
the code is in the git tag ``roi-tuning-final`` of this repository.

Screen purpose: a captioned group in the ribbon where a method will go that centres a ROI on its blob from the image (planned: an edge-based centre). It has no control yet, so
nothing here can be pressed and nothing is remembered; the group says so in its own words. Layout: one captioned group, one muted line.
"""

from __future__ import annotations

from PyQt6.QtWidgets import QHBoxLayout, QLabel, QWidget

from lspr_ui import get_active_theme

from ..ribbon_group import labeled_icon_group

CAPTION = "Position tuning"
_EMPTY_TEXT = "No method yet"


class TuningTab(QWidget):
    """One captioned group with a muted line in it; the row of the future methods' buttons will replace the line."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        content = QWidget(self)
        content_layout = QHBoxLayout(content)
        content_layout.setContentsMargins(6, 0, 6, 0)
        content_layout.setSpacing(2)
        self._empty = QLabel(_EMPTY_TEXT, content)
        self._empty.setToolTip("Position tuning was retired on 2026-11-30 (its S/N ranking was not reproducible). A method that centres a ROI on its blob from the image is planned here.")
        content_layout.addWidget(self._empty)
        group, self._caption = labeled_icon_group(self, content, CAPTION)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(group)
        layout.addStretch(1)
        self.refresh_theme()

    def refresh_theme(self) -> None:
        self._empty.setStyleSheet(f"color: {get_active_theme().text_dim};")
