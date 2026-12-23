"""The Stripes pop-out's content: the stripe array's settings, what was found, and Apply / Cancel.

Screen purpose: make a 2D array of sample and reference rectangles on a striped sample (film stripes with bare gaps between them), found from the image,
while the canvas shows what would be made.

Layout (a panel inside the app window; `stripe_find.py` owns it, the search, the preview and Apply):

    info line (orientation used, region)                                                         (preview opacity wedge)
    Orientation [Auto v]          Samples [Dark v]
    Column width [20 px]          Gap [0 px]
    Height [Measured band v]      Edge margin [4 px]
    Sample height [18 px]         Reference height [18 px]          (used with Fixed height)
    Reference ROIs [Both neighbours v]
    Radius [50 px]                Max [No limit]                    (used with Within radius)
    [x] Skip edge stripes     [ ] Use bands cut by the edge
    [ ] Align columns
    Numbering (reading path over nine dots)
    Advanced v       Height ± / Level ± (when a band counts as odd), Cut band ≥ (smallest visible part of a band the edge cuts)
    Stripes / Period / Columns / ROIs (what was found)
    message (what to be careful about; what is wrong)
    count                                                                                     (cross = cancel) (tick = apply)

Colours on the image: blue = a sample ROI Apply makes, the reference ROI colour = a reference ROI Apply makes, grey = a band that is not used (odd, cut
by the region, or a skipped edge stripe).

Display only: this widget holds settings and reports them (`settings()` -> `roi.stripe_finder.StripeSettings`, `numbering_spec()` -> `ArraySpec`); it knows
nothing of ROIs or images.
"""

from __future__ import annotations

import math

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QSpinBox, QToolButton, QVBoxLayout, QWidget

from lspr_ui import CompactWedgeSlider, get_active_theme, load_tabler_icon

from ...roi.array_layout import ArraySpec
from ...roi.stripe_finder import CUT, EDGE, ODD, StripeResult, StripeSettings
from .array_pictograms import FlatIconButton, pictogram_icon
from .array_picker import NumberingPicker
from .general_group import ICON_SIZE

OPACITY_DEFAULT = 0.5
NUMBER_WIDTH = 84
PANEL_WIDTH = 400
MARGIN = 10
OPACITY_WIDTH = 36
MAX_LENGTH_PX = 100_000

ORIENTATION_ITEMS = (("auto", "Auto"), ("horizontal", "Horizontal"), ("vertical", "Vertical"))
SAMPLE_ITEMS = ((True, "Dark"), (False, "Bright"))
HEIGHT_ITEMS = (("measured", "Measured band"), ("fixed", "Fixed"))
REFERENCE_ITEMS = (("both", "Both neighbours"), ("before", "Above / left only"), ("after", "Below / right only"), ("radius", "Within radius"), ("none", "None"))
MAX_LINKS = 1000

_TIPS = {
    "orientation": "Which way the stripes run. Auto: the direction across which the image changes most. Choose by hand if Auto picks wrong.",
    "samples": "Which bands are the samples (the film): the darker ones (default) or the brighter ones. The other kind are the gaps (the reference ROIs).",
    "width": "Column width: how long each ROI is along its stripe (px). Along the stripes the film may change, so a narrower column mixes less of it.",
    "gap": "Gap between neighbouring columns (px). The columns are centred in the region.",
    "height": "Measured band: each ROI covers its band's rows, minus the edge margin on both sides (each column finds its band's edges). Fixed: every ROI has the "
    "height below, centred on its band.",
    "margin": "Edge margin (Measured band): how far inside a band's edges its ROI starts, on each side. The edges are blurred, so keep it to a few pixels.",
    "sample_height": "Fixed height: rows of every sample ROI.",
    "reference_height": "Fixed height: rows of every reference ROI.",
    "references": "Which gaps each sample is measured against. Both neighbours: the gap before and after it in the same column; one gap between two stripes is one "
    "reference ROI that both share (scanned once). Within radius: every gap ROI whose centre is within the radius of the sample's centre, in any column "
    "(Max keeps only the nearest). Several reference ROIs of one sample are pooled by pixel. A gap that is not usable (the ruler, a cut band) is left out.",
    "radius": "Within radius: a sample is linked to every gap ROI whose centre is at most this far from its own centre (centre to centre, px). A gap that no "
    "sample reaches is not made.",
    "max": "Within radius: link at most this many reference ROIs to each sample, the nearest first (equal distances: the upper / left gap, then the left / "
    "upper column). No limit: every gap ROI within the radius.",
    "align": "Align columns: every ROI of one stripe (and of one gap) gets the same rows in every column, so the ROIs of a stripe line up. They cover only the "
    "rows that lie inside the band in every column, so on a tilted sample they get lower (the message says by how much). Off: each column follows its "
    "own band edges.",
    "skip_edge": "Skip edge stripes: leave out the first and the last usable stripe (next to the seal or the edge of the chip).",
    "use_cut": "Use bands cut by the edge: a stripe that touches the edge of the searched region (the image border, or the area selection) is normally left out, "
    "because its real height is not known. On: its visible part is used when it is a fair share of a typical stripe (Cut band ≥) and not longer than the others. "
    "The side the region cuts needs no edge margin. Skip edge stripes still applies to the outermost stripe, cut or not.",
    "cut_share": "Cut band ≥: the smallest visible part of a band the region's edge cuts, as a share of a typical band's height. Smaller parts stay left out.",
    "height_tol": "Height ±: a band whose height differs from its kind's typical height by more than this share is odd and not used.",
    "level_tol": "Level ±: a band whose brightness is farther than this share of the stripe / gap contrast from its kind's typical level is odd and not used "
    "(the ruler in a gap, the seal).",
}

_STAT_ROWS = (
    ("stripes", "Stripes", "Sample stripes used, and the bands left out: edge (a skipped edge stripe), odd (unlike the others: the ruler, the seal), cut (by the region's "
     "edge). The left-out bands are the grey outlines on the image."),
    ("period", "Period", "Centre-to-centre distance of neighbouring stripes."),
    ("columns", "Columns", "How many columns, and their width and gap."),
    ("rois", "ROIs", "The sample and reference ROIs Apply makes."),
)


class StripePanel(QWidget):
    settings_changed = pyqtSignal()
    advanced_toggled = pyqtSignal(bool)
    opacity_changed = pyqtSignal(float)
    content_resized = pyqtSignal()  # a text line grew or shrank: the owner re-fits the pop-out
    apply_requested = pyqtSignal()
    cancel_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("StripePanel")
        self._ready = False
        self.setFixedWidth(PANEL_WIDTH)
        defaults = StripeSettings()

        top = self._build_top_row()

        self._build_fields(defaults)

        grid = self._build_grid()

        numbering_row = self._build_numbering_row()

        self._build_advanced(defaults)

        bottom = self._build_stats_and_buttons()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(MARGIN, 8, MARGIN, 8)
        layout.setSpacing(6)
        layout.addLayout(top)
        layout.addLayout(grid)
        layout.addLayout(numbering_row)
        layout.addWidget(self._advanced_toggle)
        layout.addWidget(self._advanced)
        layout.addWidget(self._stats)
        layout.addWidget(self._message)
        layout.addLayout(bottom)
        self.set_result(None)
        self._refresh_enabled()
        self._ready = True
        self.refresh_theme()

    def _build_top_row(self) -> QHBoxLayout:
        """The info line and the preview-opacity wedge."""
        self.info = QLabel("", self)
        self.opacity_slider = CompactWedgeSlider(parent=self)
        self.opacity_slider.setFixedWidth(OPACITY_WIDTH)
        self.opacity_slider.setRange(0, 100)
        self.opacity_slider.setValue(round(OPACITY_DEFAULT * 100))
        self.opacity_slider.setToolTip("Preview opacity: starts in the middle. Lower: the preview fades, so you see the image under it. Higher: it gets more solid.")
        self.opacity_slider.valueChanged.connect(lambda value: self.opacity_changed.emit(float(value) / 100.0))
        top = QHBoxLayout()
        top.addWidget(self.info, 1)
        top.addWidget(self.opacity_slider)
        return top

    def _build_fields(self, defaults: StripeSettings) -> None:
        """The input fields, at the settings' defaults; every edit goes to `_on_edited`."""
        self.orientation = self._combo(ORIENTATION_ITEMS, "orientation")
        self.samples = self._combo(SAMPLE_ITEMS, "samples")
        self.column_width = self._integer("width", 1, defaults.column_width_px)
        self.column_gap = self._integer("gap", 0, defaults.column_gap_px)
        self.height_mode = self._combo(HEIGHT_ITEMS, "height")
        self.edge_margin = QDoubleSpinBox(self)
        self.edge_margin.setRange(0.0, 1000.0)
        self.edge_margin.setSingleStep(0.5)
        self.edge_margin.setDecimals(1)
        self.edge_margin.setValue(defaults.edge_margin_px)
        self.edge_margin.setSuffix(" px")
        self.edge_margin.setFixedWidth(NUMBER_WIDTH)
        self.edge_margin.setToolTip(_TIPS["margin"])
        self.edge_margin.valueChanged.connect(self._on_edited)
        self.sample_height = self._integer("sample_height", 1, defaults.sample_height_px)
        self.reference_height = self._integer("reference_height", 1, defaults.reference_height_px)
        self.references = self._combo(REFERENCE_ITEMS, "references")
        self.link_radius = QDoubleSpinBox(self)
        self.link_radius.setRange(0.5, float(MAX_LENGTH_PX))
        self.link_radius.setSingleStep(5.0)
        self.link_radius.setDecimals(1)
        self.link_radius.setValue(defaults.link_radius_px)
        self.link_radius.setSuffix(" px")
        self.link_radius.setFixedWidth(NUMBER_WIDTH)
        self.link_radius.setToolTip(_TIPS["radius"])
        self.link_radius.valueChanged.connect(self._on_edited)
        self.link_max = QSpinBox(self)
        self.link_max.setRange(0, MAX_LINKS)
        self.link_max.setSpecialValueText("No limit")  # shown for 0
        self.link_max.setValue(int(defaults.link_max))
        self.link_max.setFixedWidth(NUMBER_WIDTH)
        self.link_max.setToolTip(_TIPS["max"])
        self.link_max.valueChanged.connect(self._on_edited)
        self.align = QCheckBox("Align columns", self)
        self.align.setChecked(defaults.align_columns)
        self.align.setToolTip(_TIPS["align"])
        self.align.toggled.connect(self._on_edited)
        self.skip_edge = QCheckBox("Skip edge stripes", self)
        self.skip_edge.setChecked(defaults.skip_edge_stripes)
        self.skip_edge.setToolTip(_TIPS["skip_edge"])
        self.skip_edge.toggled.connect(self._on_edited)
        self.use_cut = QCheckBox("Use bands cut by the edge", self)
        self.use_cut.setChecked(defaults.use_cut_bands)
        self.use_cut.setToolTip(_TIPS["use_cut"])
        self.use_cut.toggled.connect(self._on_edited)

    def _build_grid(self) -> QGridLayout:
        """The fields in their grid, with their captions."""
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        self._row(grid, 0, 0, "Orientation", "orientation", self.orientation)
        self._row(grid, 0, 2, "Samples", "samples", self.samples)
        self._row(grid, 1, 0, "Column width", "width", self.column_width)
        self._row(grid, 1, 2, "Gap", "gap", self.column_gap)
        self._row(grid, 2, 0, "Height", "height", self.height_mode)
        self._row(grid, 2, 2, "Edge margin", "margin", self.edge_margin)
        self._row(grid, 3, 0, "Sample height", "sample_height", self.sample_height)
        self._row(grid, 3, 2, "Ref. height", "reference_height", self.reference_height)
        self._row(grid, 4, 0, "Reference ROIs", "references", self.references, span=3)
        self._row(grid, 5, 0, "Radius", "radius", self.link_radius)
        self._row(grid, 5, 2, "Max", "max", self.link_max)
        grid.addWidget(self.skip_edge, 6, 0, 1, 2)
        grid.addWidget(self.use_cut, 6, 2, 1, 3)
        grid.addWidget(self.align, 7, 0, 1, 2)
        grid.setColumnStretch(4, 1)
        return grid

    def _build_numbering_row(self) -> QHBoxLayout:
        """The Numbering picker with its caption."""
        self.numbering = NumberingPicker(self)
        self.numbering.changed.connect(self._on_edited)
        numbering_caption = QLabel("Numbering", self)
        numbering_caption.setToolTip(self.numbering.toolTip() + " The samples are numbered first, then the reference ROIs in the same order.")
        numbering_row = QHBoxLayout()
        numbering_row.setSpacing(10)
        numbering_row.addWidget(numbering_caption)
        numbering_row.addWidget(self.numbering)
        numbering_row.addStretch(1)
        return numbering_row

    def _build_advanced(self, defaults: StripeSettings) -> None:
        """The Advanced toggle and the tolerances it shows (hidden until toggled)."""
        # -- advanced ------------------------------------------------------------------------------------------------
        self._advanced_toggle = QToolButton(self)
        self._advanced_toggle.setText("Advanced")
        self._advanced_toggle.setCheckable(True)
        self._advanced_toggle.setAutoRaise(True)
        self._advanced_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._advanced_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._advanced_toggle.setToolTip("Show or hide when a band counts as odd (and is not used), and how much of a band the edge cuts is enough.")
        self._advanced = QFrame(self)
        self._advanced.setStyleSheet("QFrame { background: transparent; border: none; }")
        advanced = QGridLayout(self._advanced)
        advanced.setContentsMargins(0, 0, 0, 0)
        advanced.setHorizontalSpacing(8)
        self.height_tolerance = self._percent("height_tol", defaults.height_tolerance)
        self.level_tolerance = self._percent("level_tol", defaults.level_tolerance)
        self._row(advanced, 0, 0, "Height ±", "height_tol", self.height_tolerance)
        self._row(advanced, 0, 2, "Level ±", "level_tol", self.level_tolerance)
        self.cut_share = self._percent("cut_share", defaults.cut_min_share)
        self._row(advanced, 1, 0, "Cut band ≥", "cut_share", self.cut_share)
        advanced.setColumnStretch(4, 1)
        self._advanced.setVisible(False)
        self._advanced_toggle.toggled.connect(self._on_advanced_toggled)

    def _build_stats_and_buttons(self) -> QHBoxLayout:
        """What the last search found, the message line, the ROI count and Cancel / Apply."""
        # -- what was found, status and buttons ----------------------------------------------------------------------
        self._result: StripeResult | None = None
        self._stats = QFrame(self)
        self._stats.setStyleSheet("QFrame { background: transparent; border: none; }")
        stats = QGridLayout(self._stats)
        stats.setContentsMargins(0, 0, 0, 0)
        stats.setHorizontalSpacing(12)
        stats.setVerticalSpacing(2)
        self._stat_captions: dict[str, QLabel] = {}
        self._stat_values: dict[str, QLabel] = {}
        for row, (key, text, tip) in enumerate(_STAT_ROWS):
            self._stat_captions[key], self._stat_values[key] = QLabel(text, self._stats), QLabel("", self._stats)
            for label in (self._stat_captions[key], self._stat_values[key]):
                label.setToolTip(tip)
            stats.addWidget(self._stat_captions[key], row, 0)
            stats.addWidget(self._stat_values[key], row, 1)
        stats.setColumnStretch(1, 1)
        self._message = QLabel("", self)
        self._message.setWordWrap(True)
        self._count = QLabel("", self)
        self.cancel_button = FlatIconButton("Cancel: close without making anything.", self)
        self.apply_button = FlatIconButton("Apply: make the sample and reference ROIs (one undo step; Ctrl+Z takes them back).", self)
        self.cancel_button.clicked.connect(lambda _checked=False: self.cancel_requested.emit())
        self.apply_button.clicked.connect(lambda _checked=False: self.apply_requested.emit())
        bottom = QHBoxLayout()
        bottom.addWidget(self._count, 1)
        bottom.addWidget(self.cancel_button)
        bottom.addWidget(self.apply_button)
        return bottom

    # -- construction helpers -------------------------------------------------------------------------------------

    def _combo(self, items: tuple, tip: str) -> QComboBox:
        box = QComboBox(self)
        for value, text in items:
            box.addItem(text, value)
        box.setToolTip(_TIPS[tip])
        box.currentIndexChanged.connect(self._on_edited)
        return box

    def _integer(self, tip: str, low: int, value: int) -> QSpinBox:
        box = QSpinBox(self)
        box.setRange(low, MAX_LENGTH_PX)
        box.setValue(int(value))
        box.setSuffix(" px")
        box.setFixedWidth(NUMBER_WIDTH)
        box.setToolTip(_TIPS[tip])
        box.valueChanged.connect(self._on_edited)
        return box

    def _percent(self, tip: str, fraction: float) -> QDoubleSpinBox:
        box = QDoubleSpinBox(self)
        box.setRange(1.0, 200.0)
        box.setSingleStep(5.0)
        box.setDecimals(0)
        box.setValue(fraction * 100.0)
        box.setSuffix(" %")
        box.setFixedWidth(NUMBER_WIDTH)
        box.setToolTip(_TIPS[tip])
        box.valueChanged.connect(self._on_edited)
        return box

    def _row(self, grid: QGridLayout, row: int, column: int, text: str, tip: str, field: QWidget, span: int = 1) -> None:
        label = QLabel(text, self)
        label.setToolTip(_TIPS[tip])
        grid.addWidget(label, row, column)
        grid.addWidget(field, row, column + 1, 1, span)

    # -- state ------------------------------------------------------------------------------------------------------

    def settings(self) -> StripeSettings:
        return StripeSettings(
            orientation=str(self.orientation.currentData()), sample_dark=bool(self.samples.currentData()), column_width_px=self.column_width.value(),
            column_gap_px=self.column_gap.value(), edge_margin_px=self.edge_margin.value(), height_mode=str(self.height_mode.currentData()),
            sample_height_px=self.sample_height.value(), reference_height_px=self.reference_height.value(), skip_edge_stripes=self.skip_edge.isChecked(),
            align_columns=self.align.isChecked(), references=str(self.references.currentData()), link_radius_px=self.link_radius.value(),
            link_max=self.link_max.value(), height_tolerance=self.height_tolerance.value() / 100.0, level_tolerance=self.level_tolerance.value() / 100.0,
            use_cut_bands=self.use_cut.isChecked(), cut_min_share=self.cut_share.value() / 100.0,
        )

    def set_settings(self, settings: StripeSettings) -> None:
        """Show ``settings`` without reporting each change (the owner asks for the settings once afterwards)."""
        widgets = (self.orientation, self.samples, self.column_width, self.column_gap, self.edge_margin, self.height_mode, self.sample_height,
                   self.reference_height, self.skip_edge, self.align, self.references, self.link_radius, self.link_max, self.height_tolerance, self.level_tolerance,
                   self.use_cut, self.cut_share)
        blocked = [w.blockSignals(True) for w in widgets]
        try:
            for box, value in ((self.orientation, settings.orientation), (self.samples, bool(settings.sample_dark)), (self.height_mode, settings.height_mode),
                               (self.references, settings.references)):
                index = box.findData(value)
                if index >= 0:
                    box.setCurrentIndex(index)
            self.column_width.setValue(int(settings.column_width_px))
            self.column_gap.setValue(int(settings.column_gap_px))
            self.edge_margin.setValue(float(settings.edge_margin_px))
            self.sample_height.setValue(int(settings.sample_height_px))
            self.reference_height.setValue(int(settings.reference_height_px))
            self.skip_edge.setChecked(bool(settings.skip_edge_stripes))
            self.align.setChecked(bool(settings.align_columns))
            self.link_radius.setValue(float(settings.link_radius_px))
            self.link_max.setValue(int(settings.link_max))
            self.height_tolerance.setValue(float(settings.height_tolerance) * 100.0)
            self.level_tolerance.setValue(float(settings.level_tolerance) * 100.0)
            self.use_cut.setChecked(bool(settings.use_cut_bands))
            self.cut_share.setValue(float(settings.cut_min_share) * 100.0)
        finally:
            for widget, was in zip(widgets, blocked, strict=True):
                widget.blockSignals(was)
        self._refresh_enabled()

    def numbering_spec(self) -> ArraySpec:
        """Only the ``number_*`` fields mean anything (`roi.stripe_plan` reads nothing else)."""
        start = self.numbering.start()
        return ArraySpec(number_by=self.numbering.by(), number_start_x=start[0], number_start_y=start[1])

    def _fit_label(self, label: QLabel, text: str, width: int) -> None:
        """Show ``text`` on a word-wrapped label with the height it needs at ``width`` (the pop-out is sized from size hints)."""
        label.setText(text)
        label.setFixedWidth(width)
        label.setMinimumHeight(label.heightForWidth(width) if text else 0)
        self.content_resized.emit()

    def set_info(self, text: str, tip: str = "") -> None:
        self.info.setText(text)
        self.info.setToolTip(tip)

    def set_result(self, result: StripeResult | None) -> None:
        """Show the numbers of ``result`` (``None``: nothing found, the rows are hidden)."""
        self._result = result
        self._stats.setVisible(result is not None)
        if result is None:
            self.content_resized.emit()
            return
        counts = result.counts()
        left_out = [f"{counts[s]} {name}" for s, name in ((EDGE, "edge"), (ODD, "odd"), (CUT, "cut")) if counts.get(s)]
        values = {
            "stripes": f"{result.stripe_count} used" + (f" ({result.cut_stripe_count} cut by the edge)" if result.cut_stripe_count else "") + (f"  ·  left out: {', '.join(left_out)}" if left_out else "") + f"  ({result.orientation})",
            "period": f"{result.period_px:.2f} px" if math.isfinite(result.period_px) else "one stripe",
            "columns": f"{result.column_count} × {self.column_width.value()} px, gap {self.column_gap.value()} px",
            "rois": f"{result.sample_count} sample, {result.reference_count} reference",
        }
        for key, text in values.items():
            self._stat_values[key].setText(text)
        self.content_resized.emit()

    def set_message(self, text: str, *, problem: bool = False) -> None:
        self._fit_label(self._message, text, PANEL_WIDTH - 2 * MARGIN)
        self._message.setStyleSheet(f"color: {'#f59e0b' if problem else get_active_theme().text_muted};")

    def message(self) -> str:
        return self._message.text()

    def set_count(self, text: str) -> None:
        self._count.setText(text)

    def set_apply_enabled(self, enabled: bool) -> None:
        self.apply_button.setEnabled(bool(enabled))

    def is_advanced_open(self) -> bool:
        return self._advanced_toggle.isChecked()

    def set_advanced_open(self, opened: bool) -> None:
        self._advanced_toggle.setChecked(bool(opened))

    def set_opacity(self, opacity: float) -> None:
        blocked = self.opacity_slider.blockSignals(True)
        self.opacity_slider.setValue(round(max(min(float(opacity), 1.0), 0.0) * 100))
        self.opacity_slider.blockSignals(blocked)

    def opacity(self) -> float:
        return self.opacity_slider.value() / 100.0

    # -- reactions --------------------------------------------------------------------------------------------------

    def _refresh_enabled(self) -> None:
        fixed = self.height_mode.currentData() == "fixed"
        self.edge_margin.setEnabled(not fixed)
        self.sample_height.setEnabled(fixed)
        self.reference_height.setEnabled(fixed)
        radius = self.references.currentData() == "radius"
        self.link_radius.setEnabled(radius)
        self.link_max.setEnabled(radius)

    def _on_edited(self, *_args: object) -> None:
        self._refresh_enabled()
        if self._ready:
            self.settings_changed.emit()

    def _on_advanced_toggled(self, opened: bool) -> None:
        self._advanced.setVisible(bool(opened))
        self._refresh_advanced_icon()
        self.advanced_toggled.emit(bool(opened))

    # -- look -----------------------------------------------------------------------------------------------------------

    def _refresh_advanced_icon(self) -> None:
        theme = get_active_theme()
        name = "chevron-down" if self._advanced_toggle.isChecked() else "chevron-right"
        self._advanced_toggle.setIcon(load_tabler_icon(name, color=theme.text_secondary, size=ICON_SIZE * 2, stroke_width=2.1))
        self._advanced_toggle.setStyleSheet(
            "QToolButton, QToolButton:checked, QToolButton:pressed { border: none; background: transparent; padding: 2px 0px; "
            f"color: {theme.text_secondary}; font-weight: 600; text-align: left; }} QToolButton:hover {{ color: {theme.text_primary}; background: transparent; }}"
        )

    def refresh_theme(self) -> None:
        theme = get_active_theme()
        self.setStyleSheet("QLabel { background: transparent; } QCheckBox { background: transparent; }")
        self.info.setStyleSheet(f"color: {theme.text_secondary}; background: transparent;")
        for label in self._stat_captions.values():
            label.setStyleSheet(f"color: {theme.text_muted}; background: transparent;")
        self.update()
        self._refresh_advanced_icon()
        self.cancel_button.setIcon(pictogram_icon("cancel", accent=theme.text_secondary))
        self.apply_button.setIcon(pictogram_icon("apply", accent=theme.accent_green))
        self.numbering.refresh_theme()
