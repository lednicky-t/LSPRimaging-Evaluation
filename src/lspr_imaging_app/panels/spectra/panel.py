"""``SpectraPanel`` (sketch §7 "Display panels" > Spectra, §10): the spectra of the selected ROIs on the current cube.

**Screen.** A ribbon of compact controls on top (formula, fit, polynomial order, metric, fit window, View) in the look of the Image
panel's ribbon (captioned groups, `ribbon_row.py`): a double-click on its empty space rolls it up to a "..." handle, and a panel narrower than
the row scrolls it with an arrow at each edge. The plot fills the rest and one status line sits below it. It follows the selection: the ROIs selected in the ROI table or on the image, and the cube on the Image panel's
slider. Nothing here starts an analysis (CLAUDE.md): the numbers come from ``analysis/scan.h5`` through
:class:`~...analysis.scan_results.ScanResultsModule`, which says whether they are current.

**What it shows.** Per selected ROI, the formula of the stored sample and reference values (absorbance by default) at every scanned wavelength,
the fitted curve (``MetricSettings``) and a diamond at the metric (maximum or centroid of the fit). Error bars (off by default) are the pixel
spread inside the aperture divided by the square root of the pixel count (``analysis/spectrum_errors.py``: not the reproducibility between
measurements). A wavelength with no valid pixel is left out and counted in the status line. Results that are out of date (the inputs changed
since the scan: ``ScanResultsModule.stale_rois``, ROI by ROI) are drawn dimmed with a note, never hidden, and never silently recomputed.

**The cursor.** A dashed line at the wavelength shown on the Image panel, with the Wavelength slider's circle on the x axis (``axis_cursor.py``).
It follows ``SelectionModule.wavelength_changed`` without recomputing (the spectra do not depend on the wavelength), and dragging the circle
sets the wavelength to the nearest scanned one, as the slider does. Hidden while nothing is plotted or the Image panel shows the 0 nm dark frame.

**Threads and pacing.** The formula, the fit and the metric (``analysis/scan_view.compute_spectra``) run on a plain worker thread, never on the
GUI thread (CLAUDE.md: no fit on the GUI thread, "live preview" included). A redraw is coalesced for 100 ms, only the newest request is
computed, a result from before a clear is dropped, and nothing is done while the dock is hidden (``HiddenPanelGate``).
Since 2026-11-02 (``docs/spectra_sensorgram_draw_cost_2026-11-02.md``): the fits themselves run in the Sensorgram's helper process when it is
started and idle (``trace_pool.TracePool.run_spectra``; same numbers), spectra already computed for this scan are kept (back to a cube, or one
more ROI selected, computes only what is new), and each ROI's reference spectrum for the template shift is built once, not at every cube.
A colour or group change only redraws.

**Status bar.** A computation that lasts more than a moment (``panel_task.PanelTask``) appears in the app's task indicator ("Spectra: fitting
3 ROIs on cube 5") with a Cancel button; a quick one leaves no trace. Cancel drops the result and clears the plot, so a plot that no longer matches
the controls is never left standing. The worker itself cannot be interrupted and runs to its end unseen.

**State.** Formula, fit method, order, metric and the fit window belong to modules (``AreaRoiDetectionSettings.formula_key``,
``AnalysisSettingsModule``) and are saved with the session; this panel only edits them through those modules. The View choices (below) are
remembered UI choices (``ui_state``: ``spectra/show_points``, ``point_size``, ``show_lines``, ``line_style``, ``thick_broken_lines``, ``error_bars``). The fit window is a pick-up menu in the Fit group: no window, a manual range (picking it sets the middle 80 % of the plotted
wavelengths; dragging the shaded band moves it), each spectrum's maximum +/- a width in nm, or +/- a multiple of its FWHM; the widths are
fields in the menu, "Same number of points" is its footer. Only the manual range is drawn on the plot (``analysis/fit_window.py``). The Metric group has a second menu,
the metric range: which part of the fitted curve the centroid is read from (whole window, the top part above a level, or a manual range; ``analysis/metric_range.py``).

**Polynomial order** (``order_picker.py``; replaced the number field): a pick-up list 1st to 13th (the cap), also stepped by the mouse wheel over the button, each order with a coloured dot: green = good at every cube, yellow = good here but not at some other cube, amber = over-fitted at the present cube, purple = under-fitted at the present cube, grey = not available or not judged. The verdict is leave-one-out cross-validation on the points inside the fit window for the selected ROIs (``analysis/order_quality.py``, measured in ``docs/poly_order_quality_study_2026-10-25.md``). It is computed on its own worker thread when the selection, formula, fit window or scan changes (not for a cube change: that only re-colours the menu from the stored verdicts).

**View** (``view_menu.py``; replaced the "Error bars" check box): one icon button, a pick-up menu in the look of the Image ribbon's "ROI display". Rows: Data points (show / hide the
dots, their size in px), Lines (show / hide the line that joins the points, its style: solid, dashed, dotted, dash-dot) and Error bars (show / hide). Display only: a change draws the stored result
again (``_draw_last``), nothing is computed; the fitted curve and the metric marker are not affected. With points and lines both hidden the legend entry moves to the fitted curve.

**Template shift** (``analysis/template_shift.py``): the fit menu's fourth choice. The curve drawn through the points is the ROI's reference spectrum (the mean of its
reference cubes) moved sideways and scaled to the spectrum, over the whole range; the diamond is the reference's peak plus that shift. The two cube fields in the choice's row set the
reference cubes (first and last, inclusive; default 0 to 9). With this choice the polynomial order, the fit window and the Metric group have no meaning and are disabled. The shift, the
scale and the tilt (baseline change across the range) of each ROI are kept in ``RoiSpectrum`` for a readout; the status line is not shown (maintainer).
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from dataclasses import field as dataclass_field

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QCheckBox, QDoubleSpinBox, QHBoxLayout, QLabel, QSpinBox, QVBoxLayout, QWidget

from lspr_ui import get_active_theme

from ...analysis.live_state import AnalysisLiveModule
from ...analysis.query import FORMULA_KEYS
from ...analysis.scan_results import ScanResultsModule
from ...analysis.display_scan import DisplayScan
from ...analysis.order_quality import MAX_ROIS, OrderQuality, evaluate_order_quality
from ...analysis.scan_trace import trace_input
from ...analysis.scan_view import RoiSpectrum, SpectraRequest, compute_spectra
from ...analysis.settings import FIT_METHODS, METRIC_KEYS, MetricSettings
from ...analysis.settings_module import AnalysisSettingsModule
from ...analysis.trace_pool import TracePool
from ...applog import timed
from ...roi import RoiToolbox
from ...roi.ignoring import effectively_ignored, group_members_without_ignored
from ...selection import SelectionModule
from ...selection.spectral_correction_module import SpectralCorrectionModule
from ...storage.ui_state_keys import SPECTRA_LINE_STYLE, SPECTRA_RIBBON_OPEN, SPECTRA_X_UNIT, read
from ..live_toggle import LiveToggle
from ..ribbon_row import RibbonRow, rolled_ribbon
from ...analysis.export_tables import spectra_table
from ...analysis.voigt_fit import HC_EV_NM
from ..panel_task import PanelTask
from ..plot_export_button import ExportData, PlotExportButton
from ..ui_state import UiStateStore
from ..visibility_gate import HiddenPanelGate
from ..ribbon_fields import style_ribbon_number_field
from .correction_group import CorrectionControls
from .order_picker import OrderPicker
from .pick_menu import PickMenu, equation_picture, fit_picture, metric_picture, range_picture, window_picture
from .plot import LINE_STYLES, SpectraPlot
from .view_icons import error_bars_icon, lines_icon, points_icon
from .view_menu import IconToggle, LineStylePicker, SpectraViewMenu, make_point_size_box, make_thick_broken_box

logger = logging.getLogger(__name__)

_REDRAW_COALESCE_MS = 100  # sketch §8
_JOIN_SECONDS = 5.0
FORMULA_LABELS = {
    "absorbance": "Absorbance",
    "ratio": "Sample / reference",
    "relative_change": "Relative change",
}
# I_s, I_r: the stored sample and reference intensity (matches `analysis/query.py` `apply_formula`; _VALUE_FLOOR aside)
_IS = "<i>I</i><sub>s</sub>"
_IR = "<i>I</i><sub>r</sub>"
FORMULA_EQUATIONS = {
    "absorbance": f"<i>A</i> = log<sub>10</sub>({_IR} / {_IS})",
    "ratio": f"{_IS} / {_IR}",
    "relative_change": f"({_IR} − {_IS}) / {_IR}",
}
FORMULA_TIPS = {
    "absorbance": "Absorbance: log10 of reference over sample.",
    "ratio": "Sample intensity divided by reference intensity.",
    "relative_change": "Reference minus sample, divided by reference.",
}
FIT_LABELS = {"none": "No fit", "polynomial": "Polynomial", "gaussian": "Gaussian", "voigt": "Voigt", "template": "Template shift", "response": "Response shape"}
FIT_TIPS = {
    "none": "Show the measured points only.",
    "polynomial": "Fit a polynomial through the points.",
    "gaussian": "Fit a Gaussian (bell curve) through the points.",
    "voigt": "Fit a Voigt peak (a Gaussian and a Lorentzian combined: size spread and plasmon damping) on a flat background. Fitted in photon energy, "
             "where a plasmon's width is symmetric; drawn and read in nm. Slower than the Gaussian.",
    "template": "Move the ROI's reference spectrum (the mean of its reference cubes) sideways until it agrees best with the spectrum, using every point. "
                "The metric is the reference's peak plus that shift. No fit window, order or maximum / centroid is needed.",
    "response": "Measure how much of the change seen between the baseline cubes and the signal cubes is in each spectrum, weighting each wavelength by how much "
                "it responds and how noisy it is (learned per ROI group). Quieter than a shift, because amplitude and width changes count too. Read in "
                "shift-equivalent nm: a pure 1 nm shift reads 1 nm. Not a peak position; a response shaped unlike the calibration reads less.",
}
METRIC_LABELS = {"maximum": "Maximum", "centroid": "Centroid"}
METRIC_TIPS = {
    "maximum": "The wavelength of the top of the fitted spectrum.",
    "centroid": "The intensity-weighted mean wavelength of the fitted spectrum.",
}
WINDOW_LABELS = {"off": "No window", "manual": "Manual range", "around_max": "Maximum \u00b1 width", "fwhm": "Maximum \u00b1 FWHM"}
WINDOW_TIPS = {
    "off": "Fit all the points of the spectrum.",
    "manual": "One range for every spectrum. Drag the shaded band on the plot to move or resize it.",
    "around_max": "Each spectrum is fitted around its own maximum, this many nm to each side. The window follows a peak that shifts.",
    "fwhm": "Each spectrum is fitted around its own maximum, this many times its FWHM (the peak's width at half height) to each side.",
}
RANGE_LABELS = {"off": "Whole fit window", "top_fraction": "Top part of the peak", "manual": "Manual range"}
RANGE_TIPS = {
    "off": "The centroid of the whole fitted curve, baseline included.",
    "top_fraction": "The centroid of the part of the fitted curve above a level (a percentage of the peak's height above its baseline). The baseline has no weight and "
                    "the result does not depend on where the fit window ends.",
    "manual": "The centroid of the fitted curve between two wavelengths, baseline taken out.",
}
TASK_ID = "spectra.compute"
ERROR_BARS_KEY = "spectra/error_bars"
SHOW_POINTS_KEY = "spectra/show_points"
POINT_SIZE_KEY = "spectra/point_size"
SHOW_LINES_KEY = "spectra/show_lines"
THICK_BROKEN_LINES_KEY = "spectra/thick_broken_lines"  # broken line styles drawn 1.5 px wide (slow with many ROIs) instead of 1 px
_RELEVANT_ROI_CHANGES = {"detection_settings", "session_restored", "added", "deleted", "detected"}  # a drag changes no spectrum
_RECOMPUTE_COSMETIC_CHANGES = {"renumbered", "session_restored", "ignored"}  # other cosmetic changes (colour, groups) only redraw
_FALLBACK_HUES = 9


def _window_is_on(metric: MetricSettings) -> bool:
    """A manual range is on when it has a bound, a per-spectrum window when ``window_on`` is True."""
    if metric.window_mode == "manual":
        return metric.fit_wl_min is not None or metric.fit_wl_max is not None
    return bool(metric.window_on)


def _window_choice(metric: MetricSettings) -> str:
    """The entry of the window menu for these settings: "off", or the mode."""
    return metric.window_mode if _window_is_on(metric) else "off"


def _rois_text(roi_ids: tuple[int, ...]) -> str:
    """"ROI 2", "ROIs 2, 5, 7" or, for a long list, "ROIs 2, 5, 7, 8, 9 and 12 more"."""
    named = ", ".join(str(i) for i in roi_ids[:5]) + (f" and {len(roi_ids) - 5} more" if len(roi_ids) > 5 else "")
    return f"ROI{'s' if len(roi_ids) != 1 else ''} {named}"


def _empty_roi_note(spectra: Sequence[RoiSpectrum]) -> str:
    """The reasons ROIs have no spectrum, one line each ("ROI 1041: ..."), at most three and a count of the rest; "" when every ROI has one. The status row that used to
    say it is hidden, so the plot shows it (a ROI whose number changed after a delete showed nothing and nothing said why)."""
    empty = [s for s in spectra if s.values.size == 0 and s.note]
    if not empty:
        return ""
    lines = [f"ROI {s.roi_id}: {s.note}" for s in empty[:3]]
    if len(empty) > 3:
        lines.append(f"(+{len(empty) - 3} more ROIs without a spectrum)")
    return "\n".join(lines)


def _ignored_note(count: int) -> str:
    return "The selected ROI is ignored (right-click: Stop ignoring)." if count == 1 else f"The {count} selected ROIs are ignored (right-click: Stop ignoring)."


@dataclass(frozen=True)
class _Job:
    generation: int  # a job from before a clear (dataset or scan changed) is dropped
    stored: DisplayScan
    request: SpectraRequest
    known: Mapping[int, RoiSpectrum] = dataclass_field(default_factory=dict)  # ROIs of the request already in the cache: only the others are computed


_CACHE_MAX = 4000  # spectra kept (one ROI on one cube, ~4 KB each: ~16 MB); oldest dropped first


def _cache_key(cube: int, roi_id: int, request: SpectraRequest) -> tuple:
    """Everything a spectrum depends on, for one stored scan (the cache is emptied when the scan changes). The metric settings by value (they
    are not hashable): a field that does not matter for the spectra only costs a recompute."""
    return (int(cube), int(roi_id), request.formula_key, repr(request.metric), request.groups if request.metric.uses_response else ())


class SpectraPanel(QWidget):
    """Plots the spectra of the selected ROIs at the current cube from the stored scan."""

    _spectra_ready = pyqtSignal(object, object)  # (job, list[RoiSpectrum] | exception) - emitted from the worker thread
    _quality_ready = pyqtSignal(object, object)  # (generation, OrderQuality | None | exception) - emitted from the order-check thread

    def __init__(
        self,
        scan_results: ScanResultsModule,
        roi_toolbox: RoiToolbox,
        selection: SelectionModule,
        analysis_settings: AnalysisSettingsModule,
        parent: QWidget | None = None,
        live: AnalysisLiveModule | None = None,
        spectral: SpectralCorrectionModule | None = None,
    ) -> None:
        super().__init__(parent)
        self._live = live if live is not None else AnalysisLiveModule(self)  # without an owner: always live
        self._dirty_while_paused = False
        self._scan = scan_results
        self._roi_toolbox = roi_toolbox
        self._selection = selection
        self._settings = analysis_settings
        self._generation = 0
        self._busy = False
        self._pending = False
        self._thread: threading.Thread | None = None
        self._last: tuple[_Job, list[RoiSpectrum]] | None = None
        # Spectra already computed for this scan: going back to a cube, or adding a ROI to the selection, computes only what is
        # new. Touched on the GUI thread only. `_templates`: the ROIs' reference spectra (template shift), filled by the worker; replaced, not
        # cleared, when the scan changes (a running worker keeps writing into the old one).
        self._cache: OrderedDict[tuple, RoiSpectrum] = OrderedDict()
        self._templates: dict = {}
        self._fit_pool: TracePool | None = None
        self._quality: OrderQuality | None = None  # the verdicts of the polynomial orders (analysis/order_quality.py)
        self._quality_key: tuple | None = None  # what they were computed for (a cube change does not change it)
        self._quality_generation = 0
        self._quality_busy = False
        self._quality_pending: tuple | None = None
        self._quality_thread: threading.Thread | None = None
        self._syncing = False

        self._build_fit_controls()
        self._build_window_and_range_controls()
        self._build_view_and_plot()

        self._build_ribbon_and_layout(spectral)

        self._gate = HiddenPanelGate(on_shown=self._schedule_redraw)
        self._redraw_timer = QTimer(self)
        self._redraw_timer.setSingleShot(True)
        self._redraw_timer.setInterval(_REDRAW_COALESCE_MS)
        self._redraw_timer.timeout.connect(self._redraw)

        self._connect_controls_and_plot()

        self._connect_modules()

        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        self._sync_controls()
        self._schedule_redraw()

    def _build_fit_controls(self) -> None:
        """The Formula, Fit (with the template / response cube fields) and Metric pickers."""
        self._formula = PickMenu(self, name_on_face=False)  # the equation says it all
        for key in FORMULA_KEYS:
            if key not in FORMULA_EQUATIONS:  # modified absorbance is absorbance x 1000, a unit change: calculated, not offered
                continue
            self._formula.add_choice(key, FORMULA_LABELS.get(key, key), FORMULA_TIPS.get(key, ""), equation_picture(FORMULA_EQUATIONS[key]))
        self._formula.finish()
        self._formula.setToolTip("How the stored sample and reference values are combined into one value per wavelength (Is, Ir: sample and reference intensity).")
        self._ref_first = QSpinBox(self)
        self._ref_last = QSpinBox(self)
        for box in (self._ref_first, self._ref_last):
            box.setRange(0, 100000)
            box.setKeyboardTracking(False)  # a value is taken when Enter is pressed or the field is left, not on every digit
            style_ribbon_number_field(box, "100000")  # frameless, as the Image ribbon's fields
        self._ref_first.setToolTip("First cube of the reference (the cube numbers the Image panel shows).")
        self._ref_last.setToolTip("Last cube of the reference (included). The reference of a ROI is the mean of its spectra over these cubes.")
        self._ref_pair = QWidget(self)
        ref_line = QHBoxLayout(self._ref_pair)
        ref_line.setContentsMargins(0, 0, 0, 0)
        ref_line.setSpacing(4)
        ref_line.addWidget(QLabel("cubes", self._ref_pair))
        ref_line.addWidget(self._ref_first)
        ref_line.addWidget(QLabel("to", self._ref_pair))
        ref_line.addWidget(self._ref_last)
        self._resp_fields = [QSpinBox(self) for _ in range(4)]  # baseline first, last; signal first, last (response shape)
        for i, box in enumerate(self._resp_fields):
            box.setRange(-1 if i >= 2 else 0, 100000)
            if i >= 2:
                box.setSpecialValueText("set")  # -1 = the signal range is not set yet
            box.setKeyboardTracking(False)
            style_ribbon_number_field(box, "100000")
            box.setToolTip(("First", "Last", "First", "Last")[i] + (" baseline" if i < 2 else " signal") + " cube of the response-shape calibration "
                           "(the cube numbers the Image panel shows; last included). The shape is the mean change signal minus baseline, learned per ROI group.")
        self._resp_pair = QWidget(self)
        resp_line = QHBoxLayout(self._resp_pair)
        resp_line.setContentsMargins(0, 0, 0, 0)
        resp_line.setSpacing(4)
        for widget in (QLabel("baseline", self._resp_pair), self._resp_fields[0], QLabel("to", self._resp_pair), self._resp_fields[1],
                       QLabel("signal", self._resp_pair), self._resp_fields[2], QLabel("to", self._resp_pair), self._resp_fields[3]):
            resp_line.addWidget(widget)
        self._fit = PickMenu(self, name_on_face=False)
        extras = {"template": self._ref_pair, "response": self._resp_pair}
        for key in FIT_METHODS:
            self._fit.add_choice(key, FIT_LABELS.get(key, key), FIT_TIPS.get(key, ""), fit_picture(key), extras.get(key))
        self._fit.finish()
        self._fit.setToolTip("Curve fitted through the points of each ROI's spectrum (inside the fit window, if one is set), or the shift against the ROI's reference spectrum.")
        self._order = OrderPicker(self)  # 1st to 13th, each marked by how well it suits the spectra (order_picker.py); the mouse wheel steps it
        self._metric = PickMenu(self, name_on_face=False)
        for key in METRIC_KEYS:
            self._metric.add_choice(key, METRIC_LABELS.get(key, key), METRIC_TIPS.get(key, ""), metric_picture(key))
        self._metric.finish()
        self._metric.setToolTip("The number read off each fitted spectrum (marked with a diamond): what the Sensorgram will plot.")

    def _build_window_and_range_controls(self) -> None:
        """The fit window and the metric's range, with the fields each choice shows."""
        self._half_width = QDoubleSpinBox(self)
        self._half_width.setRange(1.0, 500.0)
        self._half_width.setDecimals(1)
        self._half_width.setSingleStep(5.0)
        self._half_width.setPrefix("\u00b1 ")
        self._half_width.setSuffix(" nm")
        self._half_width.setKeyboardTracking(False)  # a value is taken when Enter is pressed or the field is left, not on every digit
        style_ribbon_number_field(self._half_width, "± 500.0 nm")
        self._half_width.setToolTip("Half the width of the window, in nm: the window reaches this far to each side of the maximum.")
        self._fwhm_factor = QDoubleSpinBox(self)
        self._fwhm_factor.setRange(0.1, 5.0)
        self._fwhm_factor.setDecimals(2)
        self._fwhm_factor.setSingleStep(0.05)
        self._fwhm_factor.setPrefix("\u00b1 ")
        self._fwhm_factor.setSuffix(" \u00d7 FWHM")
        self._fwhm_factor.setKeyboardTracking(False)
        style_ribbon_number_field(self._fwhm_factor, "± 5.00 × FWHM")
        self._fwhm_factor.setToolTip("How far the window reaches to each side of the maximum, in widths of the peak at half its height.")
        self._same_points = QCheckBox("Same number of points", self)
        self._same_points.setToolTip(
            "Every window holds the same number of points (the nearest ones to the maximum), so a point never joins or leaves the fit just because "
            "the peak moved a few nm. Near the end of the data the window takes points outside its nominal range."
        )
        self._top_fraction = QDoubleSpinBox(self)
        self._top_fraction.setRange(0.0, 95.0)
        self._top_fraction.setDecimals(0)
        self._top_fraction.setSingleStep(5.0)
        self._top_fraction.setPrefix("above ")
        self._top_fraction.setSuffix(" % of height")
        self._top_fraction.setKeyboardTracking(False)
        style_ribbon_number_field(self._top_fraction, "above 95 % of height")
        self._top_fraction.setToolTip("The level, as a percentage of the peak's height above its baseline: 30 % reads the top 70 % of the peak, 90 % only its tip.")
        self._range_min = QDoubleSpinBox(self)
        self._range_max = QDoubleSpinBox(self)
        for box in (self._range_min, self._range_max):
            box.setRange(0.0, 5000.0)
            box.setDecimals(1)
            box.setSingleStep(5.0)
            box.setSuffix(" nm")
            box.setKeyboardTracking(False)
            style_ribbon_number_field(box, "5000.0 nm")
        self._range_min.setToolTip("Lower end of the range the centroid is read from.")
        self._range_max.setToolTip("Upper end of the range the centroid is read from.")
        self._range_pair = QWidget(self)
        pair = QHBoxLayout(self._range_pair)
        pair.setContentsMargins(0, 0, 0, 0)
        pair.setSpacing(4)
        pair.addWidget(self._range_min)
        pair.addWidget(QLabel("to", self._range_pair))
        pair.addWidget(self._range_max)
        self._metric_range = PickMenu(self, name_on_face=False)
        self._metric_range.add_choice("off", RANGE_LABELS["off"], RANGE_TIPS["off"], range_picture("off"))
        self._metric_range.add_choice("top_fraction", RANGE_LABELS["top_fraction"], RANGE_TIPS["top_fraction"], range_picture("top_fraction"), self._top_fraction)
        self._metric_range.add_choice("manual", RANGE_LABELS["manual"], RANGE_TIPS["manual"], range_picture("manual"), self._range_pair)
        self._metric_range.finish()
        self._metric_range.setToolTip("Which part of the fitted curve the centroid is read from (the maximum has no range; it needs a fit).")
        self._window_mode = PickMenu(self, name_on_face=False)
        self._window_mode.add_choice("off", WINDOW_LABELS["off"], WINDOW_TIPS["off"], window_picture("off"))
        self._window_mode.add_choice("manual", WINDOW_LABELS["manual"], WINDOW_TIPS["manual"], window_picture("manual"))
        self._window_mode.add_choice("around_max", WINDOW_LABELS["around_max"], WINDOW_TIPS["around_max"], window_picture("around_max"), self._half_width)
        self._window_mode.add_choice("fwhm", WINDOW_LABELS["fwhm"], WINDOW_TIPS["fwhm"], window_picture("fwhm"), self._fwhm_factor)
        self._window_mode.add_footer(self._same_points)
        self._window_mode.finish()
        self._window_mode.setToolTip("Which points of each spectrum are fitted (and the metric is read from): all, a fixed range, or a window around each spectrum's own maximum.")

    def _build_view_and_plot(self) -> None:
        """The View menu, the plot and the panel's task."""
        # The View menu: measured points (show, size), the line between them (show, style) and the error bars (show). The error-bar toggle keeps its old name.
        self._show_points = IconToggle(points_icon, "Show or hide the dots that mark the measured points.", self)
        self._show_points.setChecked(True)
        self._point_size = make_point_size_box(self)
        self._show_lines = IconToggle(lines_icon, "Show or hide the line that joins the measured points of each spectrum.", self)
        self._show_lines.setChecked(True)
        self._line_style = LineStylePicker(self)
        self._thick_broken = make_thick_broken_box(self)
        self._error_box = IconToggle(
            error_bars_icon,
            "Show or hide the error bars: the pixel-to-pixel spread inside each aperture divided by the square root of the pixel count (standard error of the mean "
            "value), propagated through the formula. Not the reproducibility between measurements.",
            self,
        )
        self._view_menu = SpectraViewMenu(self._show_points, self._point_size, self._show_lines, self._line_style, self._thick_broken, self._error_box, self)
        self._status = QLabel("", self)
        self._status.setWordWrap(True)
        self._status.setStyleSheet(f"color: {get_active_theme().text_dim};")
        self._plot = SpectraPlot(self)
        self.task = PanelTask(TASK_ID, "Spectra", self)  # connected to the status bar's task indicator by app_rewrite

    def _build_ribbon_and_layout(self, spectral: SpectralCorrectionModule | None) -> None:
        """The ribbon in its drawer, above the plot."""
        self._live_toggle = LiveToggle(self)
        self._live_toggle.bind(self._live)
        self._ribbon = RibbonRow(self)
        self._ribbon.add_group("Live", self._live_toggle)
        # Spectral correction: first after Live, before the Formula: it decides where each point of the spectrum is (correction_group.py)
        self._correction = None if spectral is None else CorrectionControls(spectral, self._scan, self._settings, self)
        if self._correction is not None:
            self._ribbon.add_group("Spectral correction", self._correction.pick)
        self._ribbon.add_group("Formula", self._formula)
        self._ribbon.add_group("Fit", self._fit, self._order, self._window_mode)
        self._ribbon.add_group("Metric", self._metric, self._metric_range)
        self._ribbon.add_group("View", self._view_menu)
        self.export_button = PlotExportButton(
            "spectra", lambda: self._plot.plot_item(), self._export_data, self,
            svg_parts=self._plot.export_parts, svg_scope=self._plot.drawn_per_roi,  # an SVG has one object per ROI, also when the screen merges them
        )
        self._ribbon.add_group("Export", self.export_button)
        self._ribbon.add_stretch()
        self._ribbon_drawer = rolled_ribbon(self._ribbon, "Show the spectra controls.", self)
        controls = QHBoxLayout()
        controls.setContentsMargins(4, 2, 6, 2)
        controls.addWidget(self._ribbon_drawer, 1)  # the drawer takes the room, so the "i" stands free at the right end, as in the Image panel's bar
        if self._correction is not None:  # the "i" icon, like the Image panel's: it rolls up with the ribbon
            controls.addWidget(self._correction.info)
            self._ribbon_drawer.expanded_changed.connect(self._correction.info.setVisible)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addLayout(controls)
        layout.addWidget(self._plot, 1)
        self._status.hide()  # the status row is not shown (maintainer); the label stays so the panel can still keep its message text

    def _connect_controls_and_plot(self) -> None:
        """The panel's own controls and the plot's gestures."""
        self._spectra_ready.connect(self._on_ready)
        self._quality_ready.connect(self._on_quality_ready)
        self._live.live_changed.connect(self._on_live_changed)
        self._formula.currentIndexChanged.connect(self._on_formula_chosen)
        self._fit.currentIndexChanged.connect(self._on_metric_controls_changed)
        self._order.valueChanged.connect(self._on_metric_controls_changed)
        self._ref_first.valueChanged.connect(self._on_reference_cubes_changed)
        self._ref_last.valueChanged.connect(self._on_reference_cubes_changed)
        for box in self._resp_fields:
            box.valueChanged.connect(self._on_response_cubes_changed)
        self._metric.currentIndexChanged.connect(self._on_metric_controls_changed)
        self._metric_range.currentIndexChanged.connect(self._on_metric_range_chosen)
        for field in (self._top_fraction, self._range_min, self._range_max):
            field.valueChanged.connect(self._on_metric_range_params_changed)
        self._window_mode.currentIndexChanged.connect(self._on_window_mode_chosen)
        self._half_width.valueChanged.connect(self._on_window_params_changed)
        self._fwhm_factor.valueChanged.connect(self._on_window_params_changed)
        self._same_points.toggled.connect(self._on_window_params_changed)
        for toggle in (self._show_points, self._show_lines, self._error_box):
            toggle.toggled.connect(lambda _on: self._draw_last())  # a display choice: the stored result is drawn again, nothing is computed
        self._point_size.valueChanged.connect(lambda _size: self._draw_last())
        self._thick_broken.toggled.connect(lambda _on: self._draw_last())
        self._line_style.style_changed.connect(self._on_line_style_chosen)
        self._plot.fit_window_changed.connect(self._on_window_dragged)
        self._plot.wavelength_dragged.connect(self._on_cursor_dragged)
        self._plot.roi_clicked.connect(self._on_marker_clicked)

    def _connect_modules(self) -> None:
        """Selection, settings, ROI and scan changes."""
        self._selection.cube_changed.connect(lambda _cube: self._schedule_redraw(follow=True))
        self._selection.wavelength_changed.connect(lambda _wavelength: self._update_cursor())
        self._followed_range: tuple[float, float] | None = None  # the wavelength Range the plot's view was last opened on
        self._selection.range_changed.connect(self._follow_wavelength_range)  # the view opens on the Image panel's wavelength Range (display only)
        self._selection.roi_selection_changed.connect(lambda _ids: self._schedule_redraw())
        self._settings.settings_changed.connect(lambda _change: self._on_settings_changed())
        self._roi_toolbox.geometry_changed.connect(self._on_roi_changed)
        self._roi_toolbox.cosmetic_changed.connect(self._on_roi_cosmetic)
        self._scan.results_changed.connect(self._on_results_changed)
        self._scan.staleness_changed.connect(self._draw_last)

    # -- wiring with the owner -------------------------------------------------------------------------------------------------

    def restore_ui_state(self, store: UiStateStore) -> None:
        store.bind(ERROR_BARS_KEY, self._error_box)
        store.bind(SHOW_POINTS_KEY, self._show_points)
        store.bind(POINT_SIZE_KEY, self._point_size)
        store.bind(SHOW_LINES_KEY, self._show_lines)
        store.bind(THICK_BROKEN_LINES_KEY, self._thick_broken)
        saved_style = read(store, SPECTRA_LINE_STYLE)
        self._line_style.set_style(saved_style if saved_style in LINE_STYLES else SPECTRA_LINE_STYLE.default)  # not a widget `bind`: a row of buttons
        self._line_style.style_changed.connect(lambda key: store.set(SPECTRA_LINE_STYLE.key, key))
        self._plot.set_x_unit(str(read(store, SPECTRA_X_UNIT)))  # nm or eV: a double-click on the x axis label switches (display only)
        self._plot.x_unit_changed.connect(lambda unit: store.set(SPECTRA_X_UNIT.key, unit))
        self._draw_last()
        self._ribbon_drawer.set_expanded(read(store, SPECTRA_RIBBON_OPEN) is not False, animate=False)
        self._ribbon_drawer.expanded_changed.connect(lambda open_: store.set(SPECTRA_RIBBON_OPEN.key, bool(open_)))

    def set_panel_visible(self, visible: bool) -> None:
        """Connected to the dock's ``visibilityChanged``: a hidden panel does no work and catches up once when shown."""
        self._gate.set_visible(visible)

    def refresh_theme(self) -> None:
        for pick in (self._formula, self._fit, self._order, self._metric, self._window_mode, self._metric_range):
            pick.refresh_theme()
        self._live_toggle.refresh_theme()
        if self._correction is not None:
            self._correction.refresh_theme()
        for toggle in (self._show_points, self._show_lines, self._error_box):
            toggle.refresh_theme()
        self._line_style.refresh_theme()
        self._view_menu.refresh_theme()
        self._ribbon.refresh_theme()
        self._ribbon_drawer.refresh_theme()
        self._plot.refresh_theme()
        self._status.setStyleSheet(f"color: {get_active_theme().text_dim};")

    def shutdown(self) -> None:
        """Application is quitting: let a running computation finish, so it never emits into a widget Qt is tearing down."""
        self._generation += 1
        self._quality_generation += 1
        for thread in (self._thread, self._quality_thread):
            if thread is not None:
                thread.join(timeout=_JOIN_SECONDS)

    # -- controls <-> modules ----------------------------------------------------------------------------------------------------

    def _sync_controls(self) -> None:
        """Put the controls on the modules' current values, without sending anything back."""
        metric = self._settings.metric_settings()
        formula = self._roi_toolbox.detection_settings().formula_key
        self._syncing = True
        try:
            self._formula.setCurrentIndex(max(self._formula.findData(formula), 0))
            self._fit.setCurrentIndex(max(self._fit.findData(metric.fit_method), 0))
            self._order.setValue(int(metric.poly_order))
            self._order.setEnabled(metric.fit_method == "polynomial")
            self._order.setVisible(metric.fit_method == "polynomial")  # an order means something for the polynomial fit only
            first, last = metric.reference_cube_range()
            self._ref_first.setValue(first)
            self._ref_last.setValue(last)
            (b0, b1), signal = metric.response_ranges()
            for box, value in zip(self._resp_fields, (b0, b1, *(signal or (-1, -1))), strict=True):
                box.setValue(int(value))
            self._metric.setCurrentIndex(max(self._metric.findData(metric.metric_key), 0))
            no_curve = ("none", "template", "response")  # no fitted curve with a window: the template and response readouts use every point
            self._metric.setEnabled(not (metric.uses_template or metric.uses_response))  # both have their own metric: a peak plus a shift
            self._window_mode.setEnabled(metric.fit_method not in no_curve)
            self._metric_range.setEnabled(metric.fit_method not in no_curve and metric.metric_key == "centroid")
            self._metric_range.setCurrentIndex(max(self._metric_range.findData(metric.metric_range), 0))
            self._top_fraction.setValue(round(100.0 * float(metric.metric_top_fraction)))
            if metric.metric_range_min is not None:
                self._range_min.setValue(float(metric.metric_range_min))
            if metric.metric_range_max is not None:
                self._range_max.setValue(float(metric.metric_range_max))
            self._window_mode.setCurrentIndex(max(self._window_mode.findData(_window_choice(metric)), 0))
            self._half_width.setValue(float(metric.window_half_width_nm))
            self._fwhm_factor.setValue(float(metric.window_fwhm_factor))
            self._same_points.setChecked(bool(metric.window_same_points))
            self._same_points.setEnabled(_window_choice(metric) in ("around_max", "fwhm"))
        finally:
            self._syncing = False

    def _on_formula_chosen(self, _index: int) -> None:
        if self._syncing:
            return
        key = self._formula.currentData()
        detection = self._roi_toolbox.detection_settings()
        if key and key != detection.formula_key:
            self._roi_toolbox.set_detection_settings(replace(detection, formula_key=key))

    def _on_metric_controls_changed(self, *_args: object) -> None:
        if self._syncing:
            return
        current = self._settings.metric_settings()
        self._settings.set_metric_settings(
            replace(current, fit_method=self._fit.currentData(), poly_order=self._order.value(), metric_key=self._metric.currentData())
        )

    def _on_line_style_chosen(self, _key: str) -> None:
        self._draw_last()

    def _on_reference_cubes_changed(self, *_args: object) -> None:
        """A cube field of the template shift's reference was edited (typed in either order: the range is read as first <= last). Changes nothing unless the range really differs."""
        if self._syncing:
            return
        current = self._settings.metric_settings()
        first, last = sorted((self._ref_first.value(), self._ref_last.value()))
        if (first, last) != current.reference_cube_range():
            self._settings.set_metric_settings(replace(current, template_first_cube=first, template_last_cube=last))

    def _on_response_cubes_changed(self, *_args: object) -> None:
        """A cube field of the response-shape calibration was edited (each range read as first <= last; a signal field on "set" = no signal range)."""
        if self._syncing:
            return
        current = self._settings.metric_settings()
        b0, b1, s0, s1 = (box.value() for box in self._resp_fields)
        b0, b1 = sorted((b0, b1))
        signal = None if min(s0, s1) < 0 else tuple(sorted((s0, s1)))
        if ((b0, b1), signal) != current.response_ranges():
            self._settings.set_metric_settings(replace(
                current, response_base_first=b0, response_base_last=b1,
                response_signal_first=None if signal is None else signal[0], response_signal_last=None if signal is None else signal[1],
            ))

    def _on_window_mode_chosen(self, _index: int) -> None:
        """A choice in the window menu. Picking a mode turns the window on; "No window" turns it off (a manual range is forgotten, as before)."""
        if self._syncing:
            return
        current = self._settings.metric_settings()
        key = self._window_mode.currentData() or "off"
        if key == "off":
            changed = replace(current, window_on=False, fit_wl_min=None, fit_wl_max=None)
        elif key == "manual":
            manual = replace(current, window_mode="manual")
            changed = manual if _window_is_on(manual) else self._with_default_range(manual)
        else:
            changed = replace(current, window_mode=key, window_on=True)
        self._settings.set_metric_settings(changed)

    def _on_window_params_changed(self, *_args: object) -> None:
        """A width or the same-points box was edited in the menu. This never turns the window on or off."""
        if self._syncing:
            return
        current = self._settings.metric_settings()
        self._settings.set_metric_settings(replace(
            current, window_half_width_nm=self._half_width.value(), window_fwhm_factor=self._fwhm_factor.value(),
            window_same_points=self._same_points.isChecked(),
        ))

    def _default_span(self) -> tuple[float, float]:
        """The middle 80 % of the plotted wavelengths: what a newly set manual range starts as."""
        wavelengths = self._plotted_wavelengths()
        low, high = self._plot.x_range() if wavelengths is None else wavelengths
        span = high - low
        return low + 0.1 * span, high - 0.1 * span

    def _with_default_range(self, metric: MetricSettings) -> MetricSettings:
        """``metric`` with a manual fit range set (the middle 80 % of the plotted wavelengths)."""
        low, high = self._default_span()
        return replace(metric, fit_wl_min=low, fit_wl_max=high)

    def _on_metric_range_chosen(self, _index: int) -> None:
        """A choice in the metric range menu (which part of the fitted curve the centroid is read from)."""
        if self._syncing:
            return
        current = self._settings.metric_settings()
        key = self._metric_range.currentData() or "off"
        changed = replace(current, metric_range=key)
        if key == "manual" and current.metric_range_min is None and current.metric_range_max is None:
            low, high = self._default_span()
            changed = replace(changed, metric_range_min=low, metric_range_max=high)
        self._settings.set_metric_settings(changed)

    def _on_metric_range_params_changed(self, *_args: object) -> None:
        """The level or an end of the range was edited in the menu. This never changes which range is chosen."""
        if self._syncing:
            return
        current = self._settings.metric_settings()
        changed = replace(current, metric_top_fraction=self._top_fraction.value() / 100.0)
        if current.metric_range == "manual":
            low, high = self._range_min.value(), self._range_max.value()
            changed = replace(changed, metric_range_min=min(low, high), metric_range_max=max(low, high))
        self._settings.set_metric_settings(changed)

    def _on_window_dragged(self, low: float, high: float) -> None:
        current = self._settings.metric_settings()
        self._settings.set_metric_settings(replace(current, fit_wl_min=min(low, high), fit_wl_max=max(low, high)))

    def _plotted_wavelengths(self) -> tuple[float, float] | None:
        if self._last is None:
            return None
        spectra = [s for s in self._last[1] if s.wavelengths_nm.size]
        if not spectra:
            return None
        return min(float(s.wavelengths_nm.min()) for s in spectra), max(float(s.wavelengths_nm.max()) for s in spectra)

    def _on_settings_changed(self) -> None:
        self._sync_controls()
        self._schedule_redraw()

    def _on_roi_changed(self, change: object) -> None:
        if getattr(change, "reason", "") in _RELEVANT_ROI_CHANGES:
            self._sync_controls()  # the formula lives in the detection settings
            self._schedule_redraw()

    def _on_roi_cosmetic(self, change: object) -> None:
        """A colour or a group changed: the spectra are the same, only drawn again (the colours are read at drawing). New ROI numbers or a
        restored session may change which ROI is which: computed again."""
        regroup_counts = getattr(change, "reason", "") == "regroup" and self._settings.metric_settings().uses_response  # weights learned per group
        if getattr(change, "reason", "") in _RECOMPUTE_COSMETIC_CHANGES or regroup_counts:
            self._schedule_redraw()
        else:
            self._draw_last()

    def set_fit_pool(self, pool: TracePool | None) -> None:
        """The helper process the fits run in (the Sensorgram's; the app hands it over once both panels exist). None: fits in the worker thread."""
        self._fit_pool = pool

    def _on_results_changed(self) -> None:
        self._generation += 1  # what was computed from the old file must not be drawn
        self._cache = OrderedDict()
        self._templates = {}
        self._last = None
        self._quality_key = None  # and the verdicts of the orders belong to the old file too
        self._schedule_redraw()

    # -- the cursor ------------------------------------------------------------------------------------------------------------------

    def _follow_wavelength_range(self) -> None:
        """The wavelength Range changed (the cube Range does not matter here): the plot opens its view on it. View only; the numbers are untouched."""
        bounds = self._selection.wavelength_range()
        if bounds != self._followed_range:
            self._followed_range = bounds
            self._plot.set_view_range_nm(bounds)

    def _update_cursor(self) -> None:
        """The line and the circle follow the wavelength slider; nothing is computed."""
        if self._gate.defer():
            return
        wavelength = float(self._selection.current_wavelength())
        self._plot.set_current_wavelength(wavelength if self._last is not None and wavelength > 0.0 else None)

    def _on_cursor_dragged(self, wavelength_nm: float) -> None:
        """The circle was dragged: the nearest scanned wavelength becomes the current one (the Image panel's slider follows)."""
        stored = self._scan.stored()
        if stored is None or not stored.wavelength_nm:
            return
        self._selection.set_wavelength(min(stored.wavelength_nm, key=lambda wl: abs(wl - wavelength_nm)))

    def _on_marker_clicked(self, roi_id: int, additive: bool) -> None:
        """A click on a ROI's metric marker selects that ROI (the same rule as a click on the image: plain = only it, Ctrl / Shift = add it or
        take it out). A locked ROI selection refuses and says so itself."""
        now = set(self._selection.selected_roi_ids())
        if additive:
            now.symmetric_difference_update({roi_id})
            self._selection.set_roi_selection(now)
        else:
            self._selection.set_roi_selection({roi_id})

    # -- computing off the GUI thread --------------------------------------------------------------------------------------------

    # -- live / paused ---------------------------------------------------------------------------------------------------------

    def _held_by_pause(self) -> bool:
        """Paused: nothing is recomputed. The request is remembered; going live again makes one catch-up redraw."""
        if self._live.is_live():
            return False
        self._dirty_while_paused = True
        return True

    def _on_live_changed(self, live: bool) -> None:
        if live and self._dirty_while_paused:
            self._dirty_while_paused = False
            self._schedule_redraw()

    def _schedule_redraw(self, *, follow: bool = False) -> None:
        """Redraw ~100 ms later. Most triggers restart the timer (a burst of edits, e.g. scrolling a spin box, ends in
        one redraw). A cube step (`follow=True`) never restarts a running timer: Play steps faster than
        100 ms, and a restarted timer never ran out, so the plot stood still until Play stopped. `_redraw` reads the
        newest cube when it fires, and a computation still running takes the newest request when it is back."""
        if self._gate.defer() or self._held_by_pause():
            return
        if follow and self._redraw_timer.isActive():
            return
        self._redraw_timer.start()

    def _redraw(self) -> None:
        if self._held_by_pause():  # paused after the timer was started
            return
        stored = self._scan.stored()
        selected = tuple(sorted(self._selection.selected_roi_ids()))
        roi_ids = self._roi_toolbox.sample_ids(selected)  # a reference ROI is not an analysis unit: only the samples among the selected
        if stored is None:
            self._generation += 1
            self._last = None
            self._plot.clear()
            self._plot.set_fit_window(None)
            self._plot.set_current_wavelength(None)
            self.task.end("cancelled", "nothing to compute")
            if self._scan.message():
                self._status.setText(self._scan.message())
            elif self._scan.is_loading():
                self._status.setText("Reading the scan...")
            else:
                self._status.setText("No scan yet. Run it in the Image panel's Analysis tab.")
            self._clear_quality()
            return
        if not roi_ids:
            self._generation += 1
            self._last = None
            self._plot.clear()
            self._plot.set_fit_window(None)
            self._plot.set_current_wavelength(None)
            self.task.end("cancelled", "nothing to compute")
            ignored = [r.area_roi_id for r in self._roi_toolbox.rois() if effectively_ignored(r) and r.area_roi_id in selected]
            self._status.setText(
                "Select one or more ROIs (ROI table or image) to see their spectra." if not selected
                else "The selected ROIs are ignored. Right-click them and choose Stop ignoring to see their spectra." if ignored
                else "Only reference ROIs are selected. A reference ROI has no spectrum of its own: select a sample ROI."
            )
            if ignored:
                self._plot.set_note(_ignored_note(len(ignored)))  # (the status row is hidden: the plot says why it is empty)
            self._clear_quality()
            return
        request = SpectraRequest(roi_ids, int(self._selection.current_cube()), self._roi_toolbox.detection_settings().formula_key,
                                 self._settings.metric_settings(), group_members_without_ignored(self._roi_toolbox.rois(), self._roi_toolbox.groups()))
        self._refresh_quality(stored, roi_ids, request)  # before the busy check: the order menu does not wait for the spectra
        if self._busy:
            self._pending = True  # newest request wins: computed when the running one is back
            return
        known = {}
        for roi_id in roi_ids:
            key = _cache_key(request.cube, roi_id, request)
            if key in self._cache:
                self._cache.move_to_end(key)
                known[roi_id] = self._cache[key]
        job = _Job(self._generation, stored, request, known)
        if len(known) == len(roi_ids):  # all computed before: drawn at once, no thread
            self._last = (job, [known[r] for r in roi_ids])
            self._draw_last()
            self.task.end("completed")
            return
        self._busy = True
        self.task.begin(self._task_message(request))
        self._thread = threading.Thread(target=self._compute, args=(job,), name="spectra-compute", daemon=True)
        self._thread.start()

    # -- the verdicts of the polynomial orders (analysis/order_quality.py) ---------------------------------------------------------

    def _clear_quality(self) -> None:
        """Nothing to judge (no scan, no ROI selected): the order menu goes grey and a running check is dropped."""
        self._quality_generation += 1
        self._quality, self._quality_key, self._quality_pending = None, None, None
        self._order.apply_quality(None, None)

    def _refresh_quality(self, stored: DisplayScan, roi_ids: tuple[int, ...], request: SpectraRequest) -> None:
        """Keep the order menu's colours right. A change of cube only colours the menu for that cube (a look-up, no work); a new selection, formula, fit window or scan starts the check
        on a worker thread (never on the GUI thread); other fit methods have no order, so nothing is judged."""
        if request.metric.fit_method != "polynomial":
            self._clear_quality()
            return
        key = (id(stored), roi_ids, request.formula_key, request.metric.window_key())
        if key != self._quality_key:
            self._quality_key = key
            self._start_quality((key, stored, roi_ids, request.formula_key, request.metric))
        self._order.apply_quality(self._quality, request.cube)

    def _start_quality(self, job: tuple) -> None:
        if self._quality_busy:
            self._quality_pending = job  # newest request wins: computed when the running one is back
            return
        self._quality_busy = True
        self._quality_thread = threading.Thread(
            target=self._compute_quality, args=(self._quality_generation, job), name="spectra-order-quality", daemon=True
        )
        self._quality_thread.start()

    def _compute_quality(self, generation: int, job: tuple) -> None:
        _key, stored, roi_ids, formula_key, metric = job
        try:
            with timed(logger, "spectra.order_quality", rois=len(roi_ids)):
                chosen = [roi_ids[i] for i in sorted(set(np.linspace(0, len(roi_ids) - 1, min(len(roi_ids), MAX_ROIS)).round().astype(int)))]
                inputs = [data for data in (trace_input(stored, roi_id) for roi_id in chosen) if data is not None]
                results: object = evaluate_order_quality(inputs, formula_key, metric)
        except BaseException as exc:  # nothing may escape a thread silently
            logger.exception("Judging the polynomial orders failed")
            results = exc
        self._quality_ready.emit(generation, results)

    def _on_quality_ready(self, generation: int, results: object) -> None:
        self._quality_busy = False
        if isinstance(results, BaseException):
            self._quality = None
        elif generation == self._quality_generation:
            self._quality = results  # type: ignore[assignment]
        self._order.apply_quality(self._quality, int(self._selection.current_cube()))
        pending, self._quality_pending = self._quality_pending, None
        if pending is not None:
            self._start_quality(pending)

    def _task_message(self, request: SpectraRequest) -> str:
        fit = "" if request.metric.fit_method == "none" else f", {FIT_LABELS.get(request.metric.fit_method, request.metric.fit_method).lower()} fit"
        return f"{len(request.roi_ids)} ROI{'s' if len(request.roi_ids) != 1 else ''} on cube {request.cube}{fit}"

    def cancel(self) -> None:
        """Task indicator's Cancel: forget the running (or queued) computation and clear the plot. The worker thread cannot be stopped; its
        result is dropped when it arrives (it belongs to an older generation)."""
        self._redraw_timer.stop()
        self._pending = False
        self._generation += 1
        self._last = None
        self._plot.clear()
        self._plot.set_fit_window(None)
        self._plot.set_current_wavelength(None)
        self._status.setText("Cancelled. Change a setting or the selection to compute the spectra again.")
        self.task.end("cancelled")

    def _compute(self, job: _Job) -> None:
        missing = tuple(r for r in job.request.roi_ids if r not in job.known)
        pool = self._fit_pool
        try:
            with timed(logger, "spectra.compute", rois=len(missing), cached=len(job.known), cube=job.request.cube, pool=pool is not None):
                results: object = compute_spectra(
                    job.stored, replace(job.request, roi_ids=missing), templates=self._templates,
                    fit_runner=None if pool is None else pool.run_spectra, reference_notes=self._scan.reference_notes(),
                )
        except BaseException as exc:  # nothing may escape a thread silently
            logger.exception("Computing the spectra failed")
            results = exc
        self._spectra_ready.emit(job, results)

    def _on_ready(self, job: _Job, results: object) -> None:
        self._busy = False
        if isinstance(results, BaseException):
            self._status.setText(f"The spectra could not be computed: {results}")
        elif job.generation == self._generation:
            new = {s.roi_id: s for s in results}  # type: ignore[attr-defined]
            for roi_id, spectrum in new.items():
                self._cache[_cache_key(job.request.cube, roi_id, job.request)] = spectrum
            while len(self._cache) > _CACHE_MAX:
                self._cache.popitem(last=False)
            self._last = (job, [new[r] if r in new else job.known[r] for r in job.request.roi_ids])
            self._draw_last()
        if self._pending:
            self._pending = False
            self._schedule_redraw()  # the task stays open: the newer computation continues it
            if not self._redraw_timer.isActive():  # hidden panel: nothing was started, so nothing continues it
                self.task.end("cancelled", "superseded while hidden")
        elif isinstance(results, BaseException):
            self.task.end("failed", str(results))
        else:
            self.task.end("completed")

    # -- drawing -------------------------------------------------------------------------------------------------------------------

    def _export_data(self) -> ExportData | None:
        """What "Save data" writes (export what is drawn): the spectra of the cube shown (measured points with errors, the fitted curves, the
        metric points), in nm and eV; the record holds the cube, whether it is out of date and the settings."""
        if self._last is None:
            return None
        job, spectra = self._last
        outdated = self._scan.stale_rois(job.request.cube, job.request.roi_ids)
        table = spectra_table(spectra, [f"ROI {s.roi_id}" for s in spectra], HC_EV_NM)
        if outdated:
            table = replace(table, notes=(
                f"Cube {job.request.cube}: {_rois_text(outdated)} out of date (the inputs changed since the scan); press Update (Analysis tab).",
            ))
        info = {
            "cube": int(job.request.cube),
            "out_of_date": bool(outdated),
            "out_of_date_roi_ids": [int(r) for r in outdated],
            "roi_ids": [int(r) for r in job.request.roi_ids],
            "settings": {"formula": job.request.formula_key, "metric": asdict(job.request.metric)},
            "spectral_correction": self._shown_correction(),  # the x values are the commanded wavelengths or the bands' centres: the record says which
        }
        return ExportData({"spectra": table}, info)

    def _shown_correction(self) -> dict:
        stored = self._scan.stored()
        return {"mode": "none"} if stored is None else stored.spectral_info()

    def _roi_colors(self, roi_ids: tuple[int, ...]) -> dict[int, str]:
        by_id = {roi.area_roi_id: roi for roi in self._roi_toolbox.rois()}
        colors: dict[int, str] = {}
        for index, roi_id in enumerate(roi_ids):
            roi = by_id.get(roi_id)
            chosen = roi.sample_color_hex if roi is not None else None
            if not chosen or not QColor(chosen).isValid():
                chosen = pg.intColor(index, hues=_FALLBACK_HUES).name()  # a ROI without its own colour: one per position, distinct
            colors[roi_id] = chosen
        return colors

    def _draw_last(self) -> None:
        if self._gate.defer() or self._last is None:
            return
        job, spectra = self._last
        colors = self._roi_colors(job.request.roi_ids)
        cube = job.request.cube
        current = self._scan.is_cube_current(cube, job.request.roi_ids)  # the ROIs shown, not the whole cube
        outdated = self._scan.stale_rois(cube, job.request.roi_ids)
        self._plot.set_formula(job.request.formula_key)
        self._plot.set_display(
            points=self._show_points.isChecked(), point_size=self._point_size.value(), lines=self._show_lines.isChecked(), line_style=self._line_style.style(),
            thick_broken=self._thick_broken.isChecked(),
        )
        self._plot.show_spectra(
            [(f"ROI {s.roi_id}", colors[s.roi_id], s) for s in spectra], error_bars=self._error_box.isChecked(), dimmed=frozenset(outdated)
        )
        metric = job.request.metric
        manual_min, manual_max = metric.manual_bounds()  # a per-spectrum window is not drawn: the ends of each fitted curve show it
        has_window = (manual_min is not None or manual_max is not None) and not (metric.uses_template or metric.uses_response)  # these use every point: no window to show
        wavelengths = self._plotted_wavelengths()
        if has_window and wavelengths is not None:
            self._plot.set_fit_window((manual_min if manual_min is not None else wavelengths[0],
                                       manual_max if manual_max is not None else wavelengths[1]))
        else:
            self._plot.set_fit_window(None)
        self._update_cursor()
        self._plot.set_note(_empty_roi_note(spectra))
        self._status.setText(self._status_line(job, spectra, current, outdated))

    def _status_line(self, job: _Job, spectra: list[RoiSpectrum], current: bool | None, outdated: tuple[int, ...] = ()) -> str:
        cube = job.request.cube
        parts = [f"Cube {cube}: {len(spectra)} ROI{'s' if len(spectra) != 1 else ''}"]
        if current is False:
            reason = self._scan.stale_reason()
            which = f"{_rois_text(outdated)} " if outdated and len(outdated) < len(spectra) else ""  # all of them: no need to list
            parts.append(f"{which}OUT OF DATE ({reason or 'the inputs changed since the scan'}); press Update (Analysis tab)")
        elif current is None and self._scan.is_checking():
            parts.append("checking if the scan is up to date...")
        missing = sum(1 for s in spectra if s.n_missing and s.values.size)
        if missing:
            parts.append(f"{missing} ROI{'s' if missing != 1 else ''} lack{'s' if missing == 1 else ''} some wavelengths (no valid pixel)")
        notes = [f"ROI {s.roi_id}: {s.note}" for s in spectra if s.note]
        if notes:
            parts.append("; ".join(notes[:3]) + (f" (+{len(notes) - 3} more)" if len(notes) > 3 else ""))
        return " - ".join(parts)
