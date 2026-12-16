"""The Image panel's "Corrections" ribbon tab (tooltip "Image corrections"; 2026-10-04 as "Chromatic", renamed 2026-12-06 when the position
check joined it). Two corrections of the image share it: the **chromatic** one (by wavelength: this file's groups) and the **position** one (by time,
cube: `position_group.py`, added at the end of the row by `add_group`; measure only, nothing is corrected yet).

Screen purpose: find the chromatic-aberration correction automatically, see
whether it worked, and switch it on or off.

Layout (one ribbon row; one captioned icon group since 2026-12-15):

    [flag-point] [stack] [play] [trash] [wand]
                  Chromatic

- **Run** (play) finds landmarks on the reference frame and follows them through
  the reference cube's wavelengths (`ChromaticAutoDetect`, off the GUI
  thread). While running it turns into **Cancel**.
- **Right-click on Run** opens the settings popover (a gear button until 2026-12-15;
  now as the Position group's right-click menu): a Default / Detailed switch on top
  (Default = 15 landmarks, every 3rd wavelength; Detailed = 32 landmarks,
  every wavelength), then the landmark count, the wavelength spread, the
  **Check stability across dataset** tick (2026-12-01: Run then also repeats the
  landmark search on cubes at 0 / 25 / 50 / 75 / 100 % of the run, compares each
  one's correction with the reference cube's and opens a window with the
  difference in pixels, `chromatic_stability_dialog.py`; it changes nothing),
  the advanced values (feature size, step limit, border) and a short note on why
  one static correction is used. Editing a value by hand deselects both
  presets. The values are saved (app settings) when a run succeeds, i.e.
  when they were actually applied.
- **View toggles (first two icons):** show/hide the landmark overlay (point with a gold flag), and choose whether
  it shows the current wavelength only or every wavelength at once (stack).
  Each wavelength has its own colour (`wavelength_color.py`). With the
  correction switched on the landmarks are shown corrected, so each one's
  wavelengths converge to a single point (the check that the correction
  works); switched off they show the raw chromatic shift.
- **Clear and wand (always visible, not in the popover):** clear landmarks and
  correction (trash), switch the correction on/off (wand). While the
  correction is on, the panel turns this ribbon tab green
  (`ImageToolRibbon.set_tab_applied`).
- **Messages:** a run's progress and result are in the status bar's task
  indicator. A refusal before a run starts (no reference frame, ...) goes
  to the status bar as a message (`status_message`; until 2026-12-16 it went
  to a hidden label and was never seen, `docs/corrections_tab_audit_2026-12-16.md`
  B1). `status_text()` keeps the tab's last state in words, for tests.
- **The run stops itself** (`ChromaticAutoDetect.abandon`) when another
  dataset or session is opened or the image is rotated, flipped or cropped
  while it runs: its result would be wrong for the images now (B4, B5).

Display only (CLAUDE.md "panels/"): the numbers come from
`ChromaticAutoDetect`, the model state from `ChromaticModule`; nothing is
computed here. There is no search rectangle - landmarks are searched inside
the image minus a border (5 % by default, set in the popover).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PyQt6.QtCore import QPointF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from lspr_ui import GuiTheme, get_active_theme, load_tabler_icon

from ...dataset import DatasetModule
from ...dataset.model import is_dark_frame_wavelength
from ...image_tools import ChromaticModule
from ...image_tools.chromatic.auto_landmarks import grid_for_count, sample_count_for_stride, snap_landmark_count
from ...image_tools.chromatic.stability import probe_cubes
from ...image_tools.chromatic_auto_task import TASK_ID, AutoDetectSummary, ChromaticAutoDetect
from ...image_tools.geometry import GeometryModule
from ..ribbon_group import group_label_style, labeled_icon_group, ribbon_separator
from .chromatic_stability_dialog import ChromaticStabilityDialog
from .general_group import ICON_SIZE, style_general_icon_button

DEFAULT_PRESET = (15, 3)  # (landmark count, track every Nth wavelength)
DETAILED_PRESET = (32, 1)
_HINT_FONT_PX = 10
_RENDER_SIZE = ICON_SIZE * 2
_STROKE_WIDTH = 2.1

WHY_STATIC_TEXT = (
    "Why one correction for the whole run? Chromatic aberration comes from the "
    "optics, not the sample, so it should not change during a measurement. "
    "On a 314-cube bulk-sensitivity test, 4 of 5 evenly spaced cubes agreed "
    "with the first to about 0.04-0.05 px rms (tracking noise alone is about "
    "0.07 px). During one liquid exchange the correction differed by up to "
    "0.7 px at the worst point (0.2 px rms), about 3 % of the correction. "
    "If the optics or focus change, run again on a cube after the change. "
    "Tick \"Check stability across dataset\" below to measure this on your own dataset."
)


@dataclass(frozen=True)
class ChromaticUiValues:
    """The popover's values; saved to the app settings when a run succeeds."""

    landmark_count: int = DEFAULT_PRESET[0]
    stride: int = DEFAULT_PRESET[1]
    border_percent: float = 5.0
    max_step_px: float = 5.0
    feature_diameter_px: float | None = None  # None = measure from the image
    check_stability: bool = False  # Run also compares cubes spread over the run (`chromatic/stability.py`)


def _landmarks_icon(shown: bool, on_color: str, flag_color: str, off_color: str) -> QIcon:
    """Landmark visibility icon: a golf-style flag on a pole standing in a flat ellipse (the green). Shown: blue
    green and pole, gold flag. Hidden: all muted, crossed out (slash from top
    right to bottom left, as the other off-state icons)."""
    size = _RENDER_SIZE
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    body = QColor(on_color if shown else off_color)
    flag = QColor(flag_color if shown else off_color)
    x = size * 0.42
    pen = QPen(body, _STROKE_WIDTH * 1.2)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawLine(QPointF(x, size * 0.78), QPointF(x, size * 0.12))  # pole
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(flag)
    painter.drawPolygon(QPolygonF([QPointF(x, size * 0.12), QPointF(size * 0.88, size * 0.28), QPointF(x, size * 0.46)]))
    painter.setBrush(body)
    painter.drawEllipse(QPointF(x, size * 0.78), size * 0.34, size * 0.11)  # the green
    if not shown:
        pen = QPen(body, _STROKE_WIDTH * 1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        edge = size * 0.1
        painter.drawLine(QPointF(size - edge, edge), QPointF(edge, size - edge))
    painter.end()
    return QIcon(pixmap)


class _SegmentedSwitch(QWidget):
    """Horizontal two-way switch (not a drop-down). `chosen(label)` fires on
    a user pick; `set_choice(None)` shows neither as selected."""

    chosen = pyqtSignal(str)

    def __init__(self, labels: tuple[str, str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for index, label in enumerate(labels):
            button = QPushButton(label, self)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setProperty("segment", "left" if index == 0 else "right")
            button.clicked.connect(lambda _checked=False, text=label: self.chosen.emit(text))
            self._group.addButton(button)
            layout.addWidget(button)
            self._buttons[label] = button
        self.refresh_theme(get_active_theme())

    def set_choice(self, label: str | None) -> None:
        # An exclusive group cannot be left with nothing checked while it has
        # an active button, so lift exclusivity for the "neither" state.
        self._group.setExclusive(False)
        for text, button in self._buttons.items():
            button.setChecked(text == label)
        self._group.setExclusive(True)

    def choice(self) -> str | None:
        return next((text for text, button in self._buttons.items() if button.isChecked()), None)

    def button(self, label: str) -> QPushButton:
        return self._buttons[label]

    def refresh_theme(self, theme: GuiTheme) -> None:
        self.setStyleSheet(
            f"""
            QPushButton {{
                background: {theme.control_bg}; color: {theme.text_muted};
                border: 1px solid {theme.control_border}; padding: 3px 14px;
            }}
            QPushButton[segment="left"] {{ border-top-left-radius: 4px; border-bottom-left-radius: 4px; }}
            QPushButton[segment="right"] {{ border-top-right-radius: 4px; border-bottom-right-radius: 4px; border-left: none; }}
            QPushButton:hover {{ background: {theme.control_bg_hover}; }}
            QPushButton:checked {{ background: {theme.primary_action_bg}; color: {theme.text_primary}; border-color: {theme.accent_blue}; }}
            """
        )


class _SettingsPopover(QWidget):
    """Contents of the Run button's right-click menu. Holds widget state only; `ChromaticCorrectionTab`
    reads it through the accessors and owns every action."""

    changed = pyqtSignal()

    def __init__(self, aspect_provider: Callable[[], float], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._aspect_provider = aspect_provider
        self.setMinimumWidth(320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        self._switch = _SegmentedSwitch(("Default", "Detailed"), self)
        self._switch.chosen.connect(self._on_preset_chosen)
        layout.addWidget(self._switch, 0, Qt.AlignmentFlag.AlignLeft)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(4)
        self._count = QSpinBox(self)
        self._count.setRange(6, 200)
        self._count.setToolTip("How many landmarks to track. Snaps to a count that forms an even grid (15 = 5 x 3, 32 = 8 x 4).")
        self._count.editingFinished.connect(self._snap_count)
        self._count.valueChanged.connect(self._on_manual_edit)
        self._grid_hint = QLabel(self)
        count_row = QHBoxLayout()
        count_row.addWidget(self._count)
        count_row.addWidget(self._grid_hint, 1)
        form.addRow("Landmarks", count_row)

        self._stride = QSpinBox(self)
        self._stride.setRange(1, 10)
        self._stride.setPrefix("every ")
        self._stride.setToolTip("1 = follow the landmarks on every wavelength; N = every Nth, the rest are interpolated.")
        self._stride.valueChanged.connect(self._on_manual_edit)
        self._spread_hint = QLabel(self)
        stride_row = QHBoxLayout()
        stride_row.addWidget(self._stride)
        stride_row.addWidget(self._spread_hint, 1)
        form.addRow("Wavelengths", stride_row)
        layout.addLayout(form)

        self._check = QCheckBox("Check stability across dataset", self)
        self._check.setToolTip(
            "Run also repeats the landmark search on cubes at 0, 25, 50, 75 and 100 % of the run and compares each one's correction "
            "with the reference cube's, in pixels. Takes about five times as long. Changes nothing: the correction installed is the "
            "reference cube's, as without the check."
        )
        self._check.toggled.connect(lambda _v: self.changed.emit())
        layout.addWidget(self._check)

        rule = QFrame(self)
        rule.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(rule)
        advanced = QLabel("Advanced", self)
        advanced.setStyleSheet("font-weight: 600;")
        layout.addWidget(advanced)
        advanced_form = QFormLayout()
        advanced_form.setContentsMargins(0, 0, 0, 0)
        advanced_form.setHorizontalSpacing(10)
        advanced_form.setVerticalSpacing(4)
        self._auto_size = QCheckBox("measure from the image", self)
        self._auto_size.setChecked(True)
        self._diameter = QDoubleSpinBox(self)
        self._diameter.setRange(3.0, 400.0)
        self._diameter.setDecimals(0)
        self._diameter.setSuffix(" px")
        self._diameter.setValue(40.0)
        self._diameter.setEnabled(False)
        self._auto_size.toggled.connect(lambda auto: self._diameter.setEnabled(not auto))
        size_row = QHBoxLayout()
        size_row.addWidget(self._auto_size)
        size_row.addWidget(self._diameter)
        advanced_form.addRow("Feature size", size_row)
        self._max_step = QDoubleSpinBox(self)
        self._max_step.setRange(1.0, 30.0)
        self._max_step.setDecimals(1)
        self._max_step.setSuffix(" px")
        self._max_step.setValue(5.0)
        self._max_step.setToolTip("Largest shift expected between neighbouring wavelengths. A smaller value searches less and is safer.")
        advanced_form.addRow("Max step", self._max_step)
        self._border = QDoubleSpinBox(self)
        self._border.setRange(0.0, 20.0)
        self._border.setDecimals(0)
        self._border.setSuffix(" %")
        self._border.setValue(5.0)
        self._border.setToolTip("Landmarks are searched inside the image minus this border on every side.")
        advanced_form.addRow("Border", self._border)
        layout.addLayout(advanced_form)

        self._why = QLabel(WHY_STATIC_TEXT, self)
        self._why.setWordWrap(True)
        self._why.setMaximumWidth(340)
        layout.addWidget(self._why)

        for spin in (self._diameter, self._max_step, self._border):
            spin.valueChanged.connect(lambda _v: self.changed.emit())
        self._auto_size.toggled.connect(lambda _v: self.changed.emit())

        self.apply_preset(*DEFAULT_PRESET)
        self.refresh_theme(get_active_theme())

    # -- presets and snapping ----------------------------------------------

    def apply_preset(self, count: int, stride: int) -> None:
        for spin, value in ((self._count, count), (self._stride, stride)):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)
        self._switch.set_choice("Default" if (count, stride) == DEFAULT_PRESET else "Detailed" if (count, stride) == DETAILED_PRESET else None)
        self._update_hints()
        self.changed.emit()

    def _on_preset_chosen(self, label: str) -> None:
        self.apply_preset(*(DEFAULT_PRESET if label == "Default" else DETAILED_PRESET))

    def _on_manual_edit(self, _value: int) -> None:
        pair = (self._count.value(), self._stride.value())
        self._switch.set_choice("Default" if pair == DEFAULT_PRESET else "Detailed" if pair == DETAILED_PRESET else None)
        self._update_hints()
        self.changed.emit()

    def _snap_count(self) -> None:
        snapped = snap_landmark_count(self._count.value(), self._aspect_provider())
        if snapped != self._count.value():
            self._count.setValue(snapped)  # triggers _on_manual_edit

    def _update_hints(self) -> None:
        try:
            nx, ny = grid_for_count(self._count.value(), self._aspect_provider())
            self._grid_hint.setText(f"{nx} x {ny} grid")
        except ValueError:
            self._grid_hint.setText("no even grid")

    def set_spread_hint(self, text: str) -> None:
        self._spread_hint.setText(text)

    # -- accessors -------------------------------------------------------

    def landmark_count(self) -> int:
        return int(self._count.value())

    def stride(self) -> int:
        return int(self._stride.value())

    def border_fraction(self) -> float:
        return float(self._border.value()) / 100.0

    def max_step_px(self) -> float:
        return float(self._max_step.value())

    def feature_diameter_px(self) -> float | None:
        return None if self._auto_size.isChecked() else float(self._diameter.value())

    def check_stability(self) -> bool:
        return self._check.isChecked()

    def values(self) -> ChromaticUiValues:
        return ChromaticUiValues(
            check_stability=self.check_stability(),
            landmark_count=self.landmark_count(),
            stride=self.stride(),
            border_percent=float(self._border.value()),
            max_step_px=self.max_step_px(),
            feature_diameter_px=self.feature_diameter_px(),
        )

    def set_values(self, values: ChromaticUiValues) -> None:
        """Programmatic restore (no `changed` storm): sets every field, then
        refreshes the preset switch and hints once."""
        for spin, value in (
            (self._count, values.landmark_count),
            (self._stride, values.stride),
            (self._border, values.border_percent),
            (self._max_step, values.max_step_px),
        ):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)
        self._check.setChecked(bool(values.check_stability))
        self._auto_size.setChecked(values.feature_diameter_px is None)
        if values.feature_diameter_px is not None:
            self._diameter.setValue(values.feature_diameter_px)
        pair = (self._count.value(), self._stride.value())
        self._switch.set_choice("Default" if pair == DEFAULT_PRESET else "Detailed" if pair == DETAILED_PRESET else None)
        self._update_hints()

    def switch(self) -> _SegmentedSwitch:
        return self._switch

    def refresh_theme(self, theme: GuiTheme) -> None:
        self._switch.refresh_theme(theme)
        muted = f"color: {theme.text_dim}; font-size: {_HINT_FONT_PX}px;"
        self._grid_hint.setStyleSheet(muted)
        self._spread_hint.setStyleSheet(muted)
        self._why.setStyleSheet(muted)


class ChromaticCorrectionTab(QWidget):
    """Content of the "Corrections" ribbon tab: the chromatic groups built here, other groups added with `add_group`."""

    show_landmarks_changed = pyqtSignal(bool)
    landmark_scope_changed = pyqtSignal(bool)  # True = all wavelengths, False = current wavelength only
    settings_applied = pyqtSignal(object)  # ChromaticUiValues, after a successful run
    view_buttons_refreshed = pyqtSignal()  # the View-group buttons changed icon/tooltip/enabled (mirrored on the View tab)
    status_message = pyqtSignal(str)  # a refusal to start a run, for the status bar

    def __init__(
        self,
        chromatic: ChromaticModule,
        auto: ChromaticAutoDetect,
        dataset: DatasetModule,
        geometry: GeometryModule,
        resolve_reference: Callable[[], tuple[int, float] | None],
        aspect_provider: Callable[[], float],
        parent: QWidget | None = None,
        initial_values: ChromaticUiValues | None = None,
        initial_show_landmarks: bool = True,
        initial_all_wavelengths: bool = False,
        is_spectral: Callable[[int, float], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        # Which frames may be registered: not the dark, not ignored (frame roles).
        self._is_spectral = is_spectral or (lambda _cube, wavelength: not is_dark_frame_wavelength(wavelength))
        self._chromatic = chromatic
        self._auto = auto
        self._stability_dialog: ChromaticStabilityDialog | None = None  # the open result window of the latest check
        self._run_note = ""  # shown after the run's summary (e.g. why the stability check did not happen)
        self._dataset = dataset
        self._geometry = geometry
        self._resolve_reference = resolve_reference
        self._last_summary: AutoDetectSummary | None = None
        self._error_text: str | None = None
        self._busy_text: str | None = None
        self._status_text = ""
        self._values_in_flight: ChromaticUiValues | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(4)
        self._row_layout = layout  # `add_group` puts a group before its closing stretch

        # One "Chromatic" group (2026-12-15; three groups Detect / View / Correction until then):
        # the landmark view toggles, then Run, Clear and the correction's wand. The settings that were behind
        # a gear button open on a right-click of Run, as the Position group's menu does.
        self._show_button = QToolButton(self)
        style_general_icon_button(self._show_button)
        self._show_button.setCheckable(True)
        self._show_button.setChecked(bool(initial_show_landmarks))
        self._show_button.toggled.connect(self._on_show_toggled)
        self._scope_button = QToolButton(self)
        style_general_icon_button(self._scope_button)
        self._scope_button.setCheckable(True)  # checked = every wavelength, unchecked = the current one
        self._scope_button.setChecked(bool(initial_all_wavelengths))
        self._scope_button.toggled.connect(self._on_scope_toggled)

        self._run_button = QToolButton(self)
        style_general_icon_button(self._run_button)
        self._run_button.clicked.connect(self._on_run_clicked)
        self._run_button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._run_button.customContextMenuRequested.connect(self._show_settings_menu)
        self._popover = _SettingsPopover(aspect_provider, self)
        if initial_values is not None:
            self._popover.set_values(initial_values)
        # Kept for the tab's lifetime (not made new per right-click): the popover in it holds the values.
        # Parent = the tab, not Run: Run is disabled until a dataset is loaded, and a disabled parent would disable the settings too.
        self._settings_menu = QMenu(self)
        action = QWidgetAction(self._settings_menu)
        action.setDefaultWidget(self._popover)
        self._settings_menu.addAction(action)

        self._clear_button = QToolButton(self)
        style_general_icon_button(self._clear_button)
        self._clear_button.clicked.connect(self._on_clear)
        self._apply_button = QToolButton(self)
        style_general_icon_button(self._apply_button)
        self._apply_button.setCheckable(True)
        self._apply_button.toggled.connect(self._on_apply_toggled)

        chromatic_row = QWidget(self)
        chromatic_layout = QHBoxLayout(chromatic_row)
        chromatic_layout.setContentsMargins(0, 0, 0, 0)
        chromatic_layout.setSpacing(2)
        for button in (self._show_button, self._scope_button, self._run_button, self._clear_button, self._apply_button):
            chromatic_layout.addWidget(button)
        chromatic_group, self._caption = labeled_icon_group(self, chromatic_row, "Chromatic")
        # AlignTop (2026-10-18): the groups start at the row's top like those of every other tab, which is also
        # where the dividers' lines are drawn (they span the icon row, not the caption).
        layout.addWidget(chromatic_group, 0, Qt.AlignmentFlag.AlignTop)
        self._group_separators: list[QFrame] = []  # `add_group` adds one before each added group

        layout.addStretch(1)

        self._popover.changed.connect(self._refresh_spread_hint)

        auto.task_progress.connect(self._on_progress)
        auto.running_changed.connect(self._on_running_changed)
        auto.completed.connect(self._on_completed)
        auto.failed.connect(self._on_failed)
        auto.cancelled.connect(self._on_cancelled)
        chromatic.chromatic_model_changed.connect(self._on_model_changed)
        dataset.dataset_loaded.connect(self._on_dataset_loaded)
        dataset.dataset_cleared.connect(self._on_dataset_cleared)
        geometry.geometry_changed.connect(self._on_geometry_changed)

        self.refresh_theme(get_active_theme())
        self._refresh()

    # -- accessors for tests / the panel -------------------------------------

    def popover(self) -> _SettingsPopover:
        return self._popover

    def settings_menu(self) -> QMenu:
        """The right-click menu of Run (holds the settings popover)."""
        return self._settings_menu

    def run_button(self) -> QToolButton:
        return self._run_button

    def stability_dialog(self) -> ChromaticStabilityDialog | None:
        """The result window of the latest check while it is open (for tests)."""
        return self._stability_dialog

    def status_text(self) -> str:
        """The tab's last state in words (not shown: the status bar shows runs and refusals)."""
        return self._status_text

    def show_landmarks(self) -> bool:
        return self._show_button.isChecked()

    def show_button(self) -> QToolButton:
        return self._show_button

    def scope_button(self) -> QToolButton:
        return self._scope_button

    def all_wavelengths(self) -> bool:
        return self._scope_button.isChecked()

    def apply_button(self) -> QToolButton:
        return self._apply_button

    def clear_button(self) -> QToolButton:
        return self._clear_button

    def values(self) -> ChromaticUiValues:
        return self._popover.values()

    # -- actions --------------------------------------------------------

    def _on_run_clicked(self) -> None:
        if self._auto.is_running():
            self._auto.cancel()
            self._busy_text = "Cancelling..."
            self._refresh()
            return
        reference = self._resolve_reference()
        if reference is None:
            self._refuse("Choose a reference frame first (the Set reference or Find reference button beside the Cube and Wavelength sliders).")
            return
        cube, wavelength = int(reference[0]), float(reference[1])
        if not self._is_spectral(cube, wavelength):
            self._refuse("The reference frame is the dark background or an ignored frame. Choose a normal wavelength as reference.")
            return
        # Every non-dark frame gets a model, ignored ones too (audit 2026-12-16 B6: a frame ignored at Run time had no correction when
        # un-ignored later); only the landmarks are followed on the reference cube's spectral frames alone.
        model_keys = [
            (int(c), float(w))
            for c in self._dataset.spectral_cubes()
            for w in self._dataset.wavelengths_for_cube(c)
            if not is_dark_frame_wavelength(w)
        ]
        image_keys = [key for key in model_keys if self._is_spectral(*key)]
        in_cube = sum(1 for c, _w in image_keys if c == cube)
        if in_cube < 2:
            self._refuse("The reference cube has fewer than two spectral wavelengths.")
            return
        self._error_text = None
        self._last_summary = None
        self._run_note = ""
        self._values_in_flight = self._popover.values()
        # The stability check (ticked in the popover): the cubes spread over the run, other than the reference cube. Probed only among
        # the cubes that have every wavelength the reference cube has, so the last probe is the last complete cube (a stopped acquisition
        # leaves the last one short; audit 2026-12-16 B2).
        spectral = [int(c) for c in self._dataset.spectral_cubes() if self._is_spectral(int(c), wavelength)]
        needed = {w for c, w in image_keys if c == cube}
        complete = [c for c in spectral if needed <= set(self._dataset.wavelengths_for_cube(c))] if self._popover.check_stability() else []
        check_cubes = tuple(c for c in probe_cubes(complete) if c != cube) if self._popover.check_stability() else ()
        if self._popover.check_stability() and not check_cubes:
            self._run_note = "Stability not checked: the dataset has only one cube."
        self._auto.start(
            cube_index=cube,
            reference_wavelength_nm=wavelength,
            image_keys=image_keys,
            landmark_count=self._popover.landmark_count(),
            sample_image_count=sample_count_for_stride(in_cube, self._popover.stride()),
            border_fraction=self._popover.border_fraction(),
            max_step_px=self._popover.max_step_px(),
            feature_diameter_px=self._popover.feature_diameter_px(),
            geometry=self._geometry.settings(),
            load_plane=self._dataset.load_plane,
            check_cubes=check_cubes,
            spectral_cubes=spectral,
            model_keys=model_keys,
        )

    def _show_settings_menu(self, pos) -> None:
        self._refresh_spread_hint()
        self._settings_menu.exec(self._run_button.mapToGlobal(pos))

    def _on_show_toggled(self, visible: bool) -> None:
        self._refresh_correction_buttons()
        self.show_landmarks_changed.emit(visible)

    def _on_scope_toggled(self, all_wavelengths: bool) -> None:
        self._refresh_correction_buttons()
        self.landmark_scope_changed.emit(all_wavelengths)

    def _on_apply_toggled(self, checked: bool) -> None:
        self._chromatic.set_correction_enabled(checked)

    def _refresh_correction_buttons(self) -> None:
        theme = get_active_theme()
        has_model = self._chromatic.has_fitted_models
        enabled = self._chromatic.settings().chromatic_correction_enabled
        self._apply_button.blockSignals(True)
        self._apply_button.setChecked(enabled)
        self._apply_button.blockSignals(False)
        self._apply_button.setEnabled(has_model)
        self._clear_button.setEnabled(has_model or bool(self._chromatic.landmarks()))
        show = self._show_button.isChecked()
        self._show_button.setIcon(_landmarks_icon(show, theme.accent_blue, theme.accent_gold, theme.text_muted))
        self._show_button.setToolTip(
            "Landmarks shown on the image (click to hide). With the correction on they are shown corrected: "
            "each landmark's wavelengths should fall on one point"
            if show
            else "Landmarks hidden (click to show)"
        )
        every = self._scope_button.isChecked()
        self._scope_button.setEnabled(show)
        self._scope_button.setIcon(
            load_tabler_icon(
                "stack-3" if every else "stack-middle",
                color=theme.accent_blue if every and show else theme.text_muted,
                size=_RENDER_SIZE,
                stroke_width=_STROKE_WIDTH,
            )
        )
        self._scope_button.setToolTip(
            "Showing the landmarks of every wavelength at once, each in its own colour (click for the current wavelength only)"
            if every
            else "Showing the landmarks of the current wavelength only, in that wavelength's colour (click to show every wavelength)"
        )
        self._apply_button.setIcon(
            load_tabler_icon(
                "wand" if enabled else "wand-off",
                color=theme.accent_green if enabled else theme.text_muted,
                size=_RENDER_SIZE,
                stroke_width=_STROKE_WIDTH,
            )
        )
        self._apply_button.setToolTip(
            "Chromatic correction is ON (click to switch off)"
            if enabled
            else "Chromatic correction is OFF (click to switch on)"
            if has_model
            else "No correction yet - press play to compute one"
        )
        self._clear_button.setIcon(
            load_tabler_icon("trash", color=theme.text_muted, size=_RENDER_SIZE, stroke_width=_STROKE_WIDTH)
        )
        self._clear_button.setToolTip("Clear the landmarks and the correction")
        self.view_buttons_refreshed.emit()

    def _on_clear(self) -> None:
        self._chromatic.clear_correction()  # landmarks, models and the switch, one undo step (audit 2026-12-16 B7)
        self._last_summary = None
        self._error_text = None
        self._refresh()

    # -- auto-detect signals ---------------------------------------------

    def _on_progress(self, task_id: str, _label: str, fraction: float, message: str) -> None:
        if task_id != TASK_ID:
            return
        self._busy_text = message
        self._set_status(message)

    def _on_running_changed(self, running: bool) -> None:
        if not running:
            self._busy_text = None
        self._refresh()

    def _on_completed(self, summary: object) -> None:
        self._last_summary = summary  # type: ignore[assignment]
        self._error_text = None
        if self._values_in_flight is not None:
            self.settings_applied.emit(self._values_in_flight)  # applied: remember these values
        stability = summary.stability  # type: ignore[attr-defined]
        if stability is not None:
            dialog = ChromaticStabilityDialog(stability, self)
            dialog.destroyed.connect(lambda *_: setattr(self, "_stability_dialog", None))
            self._stability_dialog = dialog
            dialog.show()
        self._refresh()

    def _on_failed(self, message: str) -> None:
        self._fail(message)

    def _on_cancelled(self) -> None:
        self._error_text = None
        self._last_summary = None
        self._set_status("Cancelled.")

    def _fail(self, message: str) -> None:
        self._error_text = message
        self._refresh()

    def _refuse(self, message: str) -> None:
        """A run cannot start: say why on the status bar (the run's own failures go to the task indicator)."""
        self._fail(message)
        self.status_message.emit(f"Chromatic correction: {message}")

    # -- the images change under a run: its result would be wrong (audit 2026-12-16 B4, B5) ---------

    def _on_dataset_loaded(self, *_args: object) -> None:
        self._auto.abandon("Another dataset was opened during the run. Run again.")
        self._refresh()

    def _on_dataset_cleared(self, *_args: object) -> None:
        self._auto.abandon("The dataset was closed during the run.")
        self._refresh()

    def _on_geometry_changed(self, change: object) -> None:
        if getattr(change, "reason", "") == "session_restored":
            self._auto.abandon("Another session was opened during the run. Run again.")
        else:
            self._auto.abandon("The image was rotated, flipped or cropped during the run. Run again on the image as it is now.")

    def _on_model_changed(self, change: object) -> None:
        if getattr(change, "reason", "") == "session_restored":
            self._auto.abandon("Another session was opened during the run. Run again.")
        self._refresh()

    # -- state -------------------------------------------------------------

    def _refresh_spread_hint(self) -> None:
        reference = self._resolve_reference()
        if reference is None:
            self._popover.set_spread_hint("")
            return
        cube = int(reference[0])
        wavelengths = [w for w in self._dataset.wavelengths_for_cube(cube) if self._is_spectral(cube, float(w))]  # as Run counts (B9)
        if not wavelengths:
            self._popover.set_spread_hint("")
            return
        used = sample_count_for_stride(len(wavelengths), self._popover.stride())
        self._popover.set_spread_hint(f"{used} of {len(wavelengths)} wavelengths")

    def _refresh(self, *_args: object) -> None:
        running = self._auto.is_running()
        has_dataset = bool(self._dataset.wavelengths())
        has_model = self._chromatic.has_fitted_models
        enabled = self._chromatic.settings().chromatic_correction_enabled
        self._refresh_correction_buttons()
        self._refresh_spread_hint()
        self._run_button.setEnabled(has_dataset)
        name, tip = (
            ("player-stop", "Cancel")
            if running
            else ("player-play", "Find landmarks and fit the chromatic correction. Right-click: settings")
        )
        theme = get_active_theme()
        self._run_button.setIcon(
            load_tabler_icon(name, color=theme.accent_red if running else theme.accent_green, size=_RENDER_SIZE, stroke_width=_STROKE_WIDTH)
        )
        self._run_button.setToolTip(tip)
        if running:
            self._set_status(self._busy_text or "Starting...")
        elif not has_dataset:
            self._set_status("Load a dataset first.")
        elif self._error_text:
            self._set_status(self._error_text)
        elif self._last_summary is not None:
            self._set_status(self._summary_text(self._last_summary) + (f" {self._run_note}" if self._run_note else ""))
        elif has_model:
            landmarks = {mark.landmark_id for mark in self._chromatic.landmarks()}
            state = "on" if enabled else "off"
            self._set_status(f"Correction fitted from {len(landmarks)} landmarks ({state}).")
        else:
            self._set_status("Not computed. Press play to find landmarks and fit the correction.")

    @staticmethod
    def _summary_text(summary: AutoDetectSummary) -> str:
        text = (
            f"{summary.kept_count}/{summary.requested_count} landmarks, fit error {summary.loo_mean_px:.2f} px "
            f"(worst {summary.loo_max_px:.2f}), {summary.tracked_wavelength_count} of {summary.total_wavelength_count} wavelengths, "
            f"spread {summary.spread_fraction[0]:.0%} x {summary.spread_fraction[1]:.0%} of the image"
        )
        if summary.dropped:
            text += f". Dropped: {'; '.join(summary.dropped)}"
        return text

    def _set_status(self, text: str) -> None:
        self._status_text = text

    def add_group(self, group: QWidget) -> None:
        """Put another captioned group (the position check's) at the end of the row, behind a divider of its own. The Chromatic group stays as it was."""
        layout = self._row_layout
        separator = ribbon_separator(self)
        self._group_separators.append(separator)
        stretch_at = layout.count() - 1  # the stretch that closes the row
        layout.insertWidget(stretch_at, separator)
        layout.insertWidget(stretch_at + 1, group, 0, Qt.AlignmentFlag.AlignTop)

    def refresh_theme(self, theme: GuiTheme) -> None:
        for line in self._group_separators:
            line.setStyleSheet(f"color: {theme.control_border};")
        self._caption.setStyleSheet(group_label_style())
        self._popover.refresh_theme(theme)
        self._refresh()
