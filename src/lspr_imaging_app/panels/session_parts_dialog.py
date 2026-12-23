"""File -> Import -> Session Parts...: the dialog. Design: `docs/session_parts_import_design_2026-12-22.md` section 2.

Display only. It shows the sources it is given, says which one the user picked (`source_picked`), shows what the wiring read from it
(`show_source`), and turns the ticks into an `ImportChoices` (`choices()`). Reading the source, the placement questions, the merge and
the preview are in `app_wiring/session_parts_menu.py` and `app_wiring/session_parts_import.py`.

Layout (top to bottom): Source (list + Browse, a line on how its dataset compares); Into (the open session / a new session with a
name); the parts, grouped as ROIs / Image tools / Mask / Other, each with its options; a line saying what will be replaced; Preview,
Import, Cancel. A part the source cannot give is greyed, its tooltip says why.
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from ..dataset.session_parts_source import SourceRead
from ..storage.session_parts import (
    ADD,
    MASK_AT_WAVELENGTHS,
    MASK_ONE,
    PLACE_ON_PIXELS,
    REPLACE,
    ImportChoices,
    Part,
    mask_source_cube,
    one_mask_candidates,
)
from .ui_state import UiStateStore

# What each box says, in the order the dialog shows them, by group.
PART_LABELS: dict[Part, str] = {
    Part.ROIS: "ROIs (shapes, positions, groups, arrays)",
    Part.ROI_NUDGES: "per-wavelength nudges",
    Part.ROI_TIMELINE: "per-cube moves",
    Part.DETECTION: "detection settings",
    Part.GEOMETRY: "Rotation, flip, crop, calibration",
    Part.CHROMATIC: "Chromatic correction",
    Part.BACKGROUND: "Background removal settings",
    Part.POSITION_CORRECTION: "Position correction",
    Part.MASK: "Mask (the first masked cube)",
    Part.MASK_SETTINGS: "mask settings",
    Part.ANALYSIS_SETTINGS: "Analysis settings",
    Part.FRAME_ROLES: "Frame roles",
    Part.PLAN: "Plan edits",
    Part.RI_TABLE: "RI table",
    Part.PLOT_LOOKS: "Plot looks",
}
_ROI_OPTIONS = (Part.ROI_NUDGES, Part.ROI_TIMELINE)  # only with ROIs ticked
_UI_KEY = "session_parts_import"


class SessionPartsDialog(QDialog):
    source_picked = pyqtSignal(object)  # Path: a session folder or a session package folder
    preview_requested = pyqtSignal()
    import_requested = pyqtSignal()

    def __init__(
        self,
        sources: list[tuple[str, Path]],
        open_session_label: str,
        why_not_into_open: str,
        parent: QWidget | None = None,
        *,
        ui_state: UiStateStore | None = None,
    ) -> None:
        """``sources``: ``(label, session folder)`` for the list, the open dataset's other sessions first. ``why_not_into_open``: "" when
        the import may go into the open session, else why not (that choice is then greyed and "a new session" picked)."""
        super().__init__(parent)
        self.setWindowTitle("Import Session Parts")
        self._source: SourceRead | None = None
        self._availability: dict[Part, str] = {}
        layout = QVBoxLayout(self)

        self._build_source_row(sources, layout)

        self._build_into_row(open_session_label, layout, why_not_into_open)

        self._build_part_groups(layout)

        self._build_buttons(layout)

        self.rois_replace.setChecked(True)
        self.mask_replace.setChecked(True)
        self.mask_at_wavelengths.setChecked(True)
        if ui_state is not None:
            self._remember(ui_state)
        for button in (*self.part_boxes.values(), self.into_open, self.into_new, self.rois_replace, self.rois_add, self.mask_replace,
                       self.mask_add, self.mask_at_wavelengths, self.mask_one, self.individual_masks):
            button.toggled.connect(self._sync)
        self.new_name.textChanged.connect(self._sync)
        self._sync()

    def _build_source_row(self, sources: list[tuple[str, Path]], layout: QVBoxLayout) -> None:
        """Source: the open dataset's other sessions, Browse..., and the note on what was read."""
        # -- source ------------------------------------------------------------------------------------------------------
        source_row = QHBoxLayout()
        source_row.addWidget(QLabel("Source", self))
        self.source_combo = QComboBox(self)
        self.source_combo.addItem("Pick a session...", None)
        for label, folder in sources:
            self.source_combo.addItem(label, Path(folder))
        self.source_combo.currentIndexChanged.connect(self._on_combo)
        source_row.addWidget(self.source_combo, 1)
        self.browse_button = QPushButton("Browse...", self)
        self.browse_button.setToolTip("A session folder (sessions/<id>) or a session package folder.")
        self.browse_button.clicked.connect(self._browse)
        source_row.addWidget(self.browse_button)
        layout.addLayout(source_row)
        self.source_note = QLabel("", self)
        self.source_note.setWordWrap(True)
        layout.addWidget(self.source_note)

    def _build_into_row(self, open_session_label: str, layout: QVBoxLayout, why_not_into_open: str) -> None:
        """Into: the open session or a new one (with its name)."""
        # -- into --------------------------------------------------------------------------------------------------------
        into_row = QHBoxLayout()
        into_row.addWidget(QLabel("Into", self))
        self.into_open = QRadioButton(f"the open session \"{open_session_label}\"", self)
        self.into_new = QRadioButton("a new session", self)
        self._into_group = QButtonGroup(self)
        for button in (self.into_open, self.into_new):
            self._into_group.addButton(button)
            into_row.addWidget(button)
        self.new_name = QLineEdit(self)
        self.new_name.setPlaceholderText("name of the new session")
        into_row.addWidget(self.new_name, 1)
        layout.addLayout(into_row)
        self.into_open.setChecked(True)
        if why_not_into_open:
            self.into_open.setEnabled(False)
            self.into_open.setToolTip(why_not_into_open)
            self.into_new.setChecked(True)

    def _build_part_groups(self, layout: QVBoxLayout) -> None:
        """The parts to import, grouped: ROIs, Image tools, Mask, Other."""
        # -- parts -------------------------------------------------------------------------------------------------------
        self.part_boxes: dict[Part, QCheckBox] = {}
        rois = QGroupBox("ROIs", self)
        rois_grid = QGridLayout(rois)
        rois_grid.addWidget(self._box(Part.ROIS), 0, 0, 1, 2)
        self.rois_replace = QRadioButton("Replace this session's ROIs", rois)
        self.rois_add = QRadioButton("Add to them", rois)
        self._rois_group = self._pair(self.rois_replace, self.rois_add)
        rois_grid.addWidget(self.rois_replace, 0, 2)
        rois_grid.addWidget(self.rois_add, 0, 3)
        for column, part in enumerate((*_ROI_OPTIONS, Part.DETECTION)):
            rois_grid.addWidget(self._box(part), 1, column + 1)
        layout.addWidget(rois)

        tools = QGroupBox("Image tools", self)
        tools_layout = QVBoxLayout(tools)
        for part in (Part.GEOMETRY, Part.CHROMATIC, Part.BACKGROUND, Part.POSITION_CORRECTION):
            tools_layout.addWidget(self._box(part))
        layout.addWidget(tools)

        mask = QGroupBox("Mask", self)
        mask_grid = QGridLayout(mask)
        mask_grid.addWidget(self._box(Part.MASK), 0, 0)
        self.mask_replace = QRadioButton("Replace", mask)
        self.mask_add = QRadioButton("Add (union)", mask)
        self.mask_add.setToolTip("Adds one mask to every mask of this session from its first cube on. Only with \"one mask\".")
        self._mask_group = self._pair(self.mask_replace, self.mask_add)
        mask_grid.addWidget(self.mask_replace, 0, 1)
        mask_grid.addWidget(self.mask_add, 0, 2)
        self.mask_at_wavelengths = QRadioButton("the first cube's persistent masks, at their wavelengths", mask)
        self.mask_one = QRadioButton("one mask from the start:", mask)
        self._mask_source_group = self._pair(self.mask_at_wavelengths, self.mask_one)
        mask_grid.addWidget(self.mask_at_wavelengths, 1, 0, 1, 3)
        mask_grid.addWidget(self.mask_one, 2, 0)
        self.one_mask_combo = QComboBox(mask)
        mask_grid.addWidget(self.one_mask_combo, 2, 1, 1, 2)
        self.individual_masks = QCheckBox("also the first cube's one-frame masks", mask)
        mask_grid.addWidget(self.individual_masks, 3, 0, 1, 2)
        mask_grid.addWidget(self._box(Part.MASK_SETTINGS), 3, 2)
        layout.addWidget(mask)

        other = QGroupBox("Other", self)
        other_layout = QHBoxLayout(other)
        for part in (Part.ANALYSIS_SETTINGS, Part.FRAME_ROLES, Part.PLAN, Part.RI_TABLE, Part.PLOT_LOOKS):
            other_layout.addWidget(self._box(part))
        layout.addWidget(other)

    def _build_buttons(self, layout: QVBoxLayout) -> None:
        """The summary line and Preview / Import / Cancel."""
        self.summary = QLabel("", self)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.preview_button = QPushButton("Preview", self)
        self.preview_button.setToolTip("Apply the import and look at it in the whole app, then Keep or Revert it (status bar). Nothing is saved before Keep.")
        self.import_button = QPushButton("Import", self)
        self.cancel_button = QPushButton("Cancel", self)
        self.preview_button.clicked.connect(self.preview_requested)
        self.import_button.clicked.connect(self.import_requested)
        self.cancel_button.clicked.connect(self.reject)
        for button in (self.preview_button, self.import_button, self.cancel_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)

    # -- building ----------------------------------------------------------------------------------------------------------

    def _box(self, part: Part) -> QCheckBox:
        box = QCheckBox(PART_LABELS[part], self)
        self.part_boxes[part] = box
        return box

    def _pair(self, first: QRadioButton, second: QRadioButton) -> QButtonGroup:
        group = QButtonGroup(self)
        group.addButton(first)
        group.addButton(second)
        return group

    def _remember(self, ui_state: UiStateStore) -> None:
        """The ticks and modes are remembered between imports (not the source or the name: those differ each time)."""
        for part, box in self.part_boxes.items():
            ui_state.bind(f"{_UI_KEY}/part_{part.value}", box)
        for name, button in (("rois_add", self.rois_add), ("mask_add", self.mask_add), ("mask_one", self.mask_one),
                             ("individual_masks", self.individual_masks)):
            ui_state.bind(f"{_UI_KEY}/{name}", button)
        # A remembered "Add" / "one mask" unticks its partner here (a radio pair saves only the ticked one).
        self.rois_replace.setChecked(not self.rois_add.isChecked())
        self.mask_replace.setChecked(not self.mask_add.isChecked())
        self.mask_at_wavelengths.setChecked(not self.mask_one.isChecked())

    # -- the source --------------------------------------------------------------------------------------------------------

    def _on_combo(self, _index: int) -> None:
        folder = self.source_combo.currentData()
        if folder is not None:
            self.source_picked.emit(Path(folder))

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Session folder or session package folder")
        if folder:
            self.pick_folder(Path(folder))

    def pick_folder(self, folder: Path) -> None:
        """Browse's result (tests call it directly): added to the list and picked."""
        self.source_combo.addItem(str(folder), Path(folder))
        self.source_combo.setCurrentIndex(self.source_combo.count() - 1)

    def show_reading(self) -> None:
        self._source = None
        self.source_note.setText("Reading the session...")
        self._sync()

    def show_source_error(self, message: str) -> None:
        self._source = None
        self.source_note.setText(message)
        self._sync()

    def show_source(self, source: SourceRead, availability: dict[Part, str]) -> None:
        """What was read: the dataset line, which parts can be ticked (a greyed one says why), the one-mask list."""
        self._source = source
        self._availability = dict(availability)
        if source.same_dataset:
            note = "Same dataset."
        elif source.differences:
            note = "Other dataset: " + "; ".join(source.differences)
        else:
            note = "Other dataset."
        if source.dataset_note:
            note += f" {source.dataset_note}"
        self.source_note.setText(f"{source.label}: {len(source.state.rois)} ROIs. {note}")
        if not self.new_name.text():
            self.new_name.setText(f"Imported from {source.label}")
        for part, box in self.part_boxes.items():
            why = availability.get(part, "")
            box.setEnabled(not why)
            box.setToolTip(why)
        self.one_mask_combo.clear()
        for key, label in one_mask_candidates(source.state):
            self.one_mask_combo.addItem(label, key)
        cube = mask_source_cube(source.state)
        self.part_boxes[Part.MASK].setText(PART_LABELS[Part.MASK] if cube is None else f"Mask (cube {cube}, the first masked cube)")
        self._sync()

    # -- what was chosen ---------------------------------------------------------------------------------------------------

    def source(self) -> SourceRead | None:
        return self._source

    def new_session_label(self) -> str | None:
        """None: into the open session."""
        return self.new_name.text().strip() if self.into_new.isChecked() else None

    def choices(self) -> ImportChoices:
        parts = frozenset(part for part, box in self.part_boxes.items() if box.isChecked() and box.isEnabled())
        if Part.ROIS not in parts:
            parts -= set(_ROI_OPTIONS)
        into_new = self.into_new.isChecked()
        one = self.mask_one.isChecked() and self.one_mask_combo.count() > 0
        return ImportChoices(
            parts=parts,
            rois_mode=ADD if (self.rois_add.isChecked() and not into_new) else REPLACE,
            mask_mode=ADD if (self.mask_add.isChecked() and one and not into_new) else REPLACE,
            mask_source=MASK_ONE if one else MASK_AT_WAVELENGTHS,
            one_mask_key=self.one_mask_combo.currentData() if one else None,
            include_individual_masks=self.individual_masks.isChecked() and not one,
            placement=PLACE_ON_PIXELS,  # asked when it matters (the wiring's placement questions)
        )

    def _sync(self, *_args: object) -> None:
        """Greys what does not apply now and says what will be replaced."""
        into_new = self.into_new.isChecked()
        self.new_name.setEnabled(into_new)
        rois_on = self.part_boxes[Part.ROIS].isChecked() and self.part_boxes[Part.ROIS].isEnabled()
        for part in _ROI_OPTIONS:
            self.part_boxes[part].setEnabled(rois_on and not self._availability.get(part, ""))
        for button in (self.rois_replace, self.rois_add):
            button.setEnabled(rois_on and not into_new)  # a new session has nothing to add to
        mask_on = self.part_boxes[Part.MASK].isChecked() and self.part_boxes[Part.MASK].isEnabled()
        has_one = self.one_mask_combo.count() > 0
        self.mask_at_wavelengths.setEnabled(mask_on)
        self.mask_one.setEnabled(mask_on and has_one)
        self.one_mask_combo.setEnabled(mask_on and has_one and self.mask_one.isChecked())
        self.individual_masks.setEnabled(mask_on and not self.mask_one.isChecked())
        self.mask_replace.setEnabled(mask_on and not into_new)
        self.mask_add.setEnabled(mask_on and not into_new and self.mask_one.isChecked() and has_one)
        ready = self._source is not None and bool(self.choices().parts) and (not into_new or bool(self.new_name.text().strip()))
        self.preview_button.setEnabled(ready)
        self.import_button.setEnabled(ready)
        self.summary.setText(self._summary_text() if self._source is not None else "")

    def _summary_text(self) -> str:
        choices = self.choices()
        if not choices.parts:
            return "Tick what to import."
        if self.into_new.isChecked():
            return "A new session is made with only the ticked parts, and opened. The open session stays as it is."
        replaced = []
        if Part.ROIS in choices.parts:
            replaced.append("ROIs" if choices.rois_mode == REPLACE else "ROIs (added)")
        if Part.MASK in choices.parts:
            replaced.append("the first cube's masks" if choices.mask_mode == REPLACE else "masks (one added to them)")
        replaced += [PART_LABELS[p].lower() for p in (Part.GEOMETRY, Part.CHROMATIC, Part.BACKGROUND, Part.POSITION_CORRECTION)
                     if p in choices.parts]
        text = "Will change: " + ", ".join(replaced) + "." if replaced else "Will change the ticked settings."
        if Part.ROIS in choices.parts or Part.GEOMETRY in choices.parts or Part.MASK in choices.parts:
            text += " Scan results of the changed ROIs become out of date (Scan again)."
        return text + " Undo (Ctrl+Z) takes it back."
