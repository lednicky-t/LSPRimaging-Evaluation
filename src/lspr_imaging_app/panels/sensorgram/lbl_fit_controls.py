"""``LblFitControls``: the Fitting menu of the LbL plot window's ribbon, the options of the per-ROI LbL fit (the S0 column of the ROI table, the Signal map).

Screen purpose: set how every ROI's LbL series is fitted with y = B + A (1 - exp(-n / τ)) (`analysis/lbl_fit.py`), see how many ROIs the options leave without a fit or
flagged, and show the fitted curves on the plot. One icon in the ribbon (dots of a growth that levels off and the curve through them); a click opens the panel:

    Fit window
    First fitted cycle   [ 3 ]          the cycle before it is the origin (n = 0)
    End                  (Falls in a row) (At last cycle) (All)
    Falls in a row       [ 2 ]          only with "Falls in a row"
    Last cycle           [    ]         empty = the series' end; caps every end rule
    Limits
    τ (bilayers)         [ 0.3 ] to [ 100 ]
    A (trace unit)       [ 0 ]   to [    ]   empty = no upper limit
    Fit
    Weighting            (1/SEM²) (Equal)
    Minimum points       [ 5 ]
    Flags
    Not levelled off     window < [ 2 ] × τ
    Poor fit             χ²red > [ 3 ] × the median
    Plot
    Fitted curves        [toggle]       ROI lines only
    status: the summary (S0 for 1,640 ROIs · none for 12 · 8.7 % poor fit ...) or, in red, why the typed options cannot be used
    [Reset to default]

Every accepted change is one Edit > Undo step (`LblFitSettings.set_options`); options that cannot be used (`LblFitOptions.problem`, or a field that is not a number) are shown
in red with the reason and **not applied**: the fits keep the last usable options. The options are the session's (block "lbl_fit"); the curve toggle is a remembered display
choice. The panel holds no options of its own: it shows the settings object's and writes back into it.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QLabel, QLineEdit, QSpinBox, QWidget

from lspr_ui import get_active_theme

from ...analysis.lbl_fit import END_ALL, END_FALLS, END_LAST, FLAG_NOT_LEVELLED, FLAG_POOR_FIT, WEIGHT_EQUAL, WEIGHT_INVERSE_VARIANCE, LblFitOptions
from ...selection.lbl_fit_module import FitSummary, LblFitSettings
from ..spectra.view_menu import IconToggle
from ..ui_state import UiStateStore
from .group_menu import GroupMenuButton, segment_stylesheet, segmented_buttons, widgets_row
from .plot_look import reset_button
from .window_look_icons import fit_curves_toggle_icon, fit_menu_icon

CURVES_KEY = "sensorgram/lbl_plot_fit_curves"
FIT_TIP = "Fitting: how every ROI's LbL series is fitted (the ROI table's S0 column), and the fitted curves on this plot."
END_LABELS = {END_FALLS: "Falls in a row", END_LAST: "At last cycle", END_ALL: "All"}
END_TIPS = {
    END_FALLS: "The window ends before the first run of shifts against the rise (as many in a row as 'Falls in a row' says).",
    END_LAST: "The window ends at the last cycle given below.",
    END_ALL: "The window takes every cycle to the end of the series.",
}
WEIGHT_LABELS = {WEIGHT_INVERSE_VARIANCE: "1/SEM²", WEIGHT_EQUAL: "Equal"}
WEIGHT_TIPS = {
    WEIGHT_INVERSE_VARIANCE: "Each cycle weighs 1/SEM² of its step mean: a noisy step counts less. A cycle with no SEM is left out.",
    WEIGHT_EQUAL: "Every cycle counts the same (no reduced χ², so no poor-fit flag).",
}
CURVES_TIP = (
    "Draw each ROI line's fitted curve (dashed, in the line's colour) over the fitted window. Only ROI lines: a group's S0 is the mean of its ROIs' own fits, "
    "it has no curve of its own."
)
_FIELD_WIDTH = 64


def _number(box: QLineEdit, name: str, *, empty: float | None = None, integer: bool = False) -> float | int | None:
    """The number typed in `box`; `empty` when it is blank (ValueError naming the field when blank is not allowed or it is not a number)."""
    text = box.text().strip().replace(",", ".")
    if not text:
        if empty is None:
            raise ValueError(f"{name}: give a number")
        return None if math.isinf(empty) and integer else empty
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{name}: {text!r} is not a number") from None
    if integer:
        if not value.is_integer():
            raise ValueError(f"{name}: a whole number")
        return int(value)
    return value


class LblFitControls(QObject):
    """The Fitting menu (`menu`, put it in the ribbon). `settings`: the session's fit options; `summary()`: the fit module's numbers for the status line (None: no module).
    `curves_changed` when the Fitted curves toggle changes."""

    curves_changed = pyqtSignal()

    def __init__(self, parent: QWidget, settings: LblFitSettings | None = None, summary: Callable[[], FitSummary | None] | None = None, *, object_prefix: str = "lbl_fit") -> None:
        super().__init__(parent)
        self._settings = settings if settings is not None else LblFitSettings(self)
        self._summary = summary
        self._store: UiStateStore | None = None
        self._syncing = False
        self._problem = ""

        def spin(name: str, low: int, high: int) -> QSpinBox:
            box = QSpinBox(parent)
            box.setObjectName(f"{object_prefix}_{name}")
            box.setRange(low, high)
            box.setKeyboardTracking(False)  # typed digits count when Enter is pressed or the field is left, the arrows at once
            box.valueChanged.connect(self._commit)
            return box

        def field(name: str, tip: str) -> QLineEdit:
            box = QLineEdit(parent)
            box.setObjectName(f"{object_prefix}_{name}")
            box.setFixedWidth(_FIELD_WIDTH)
            box.setToolTip(tip)
            box.editingFinished.connect(self._commit)
            return box

        self.start_cycle = spin("start_cycle", 1, 999)
        self.start_cycle.setToolTip("The first cycle the fit takes; the cycle before it is the origin (n = 0), where B is the level and S0 the slope.")
        end_row, self._end_group, self.end_buttons = segmented_buttons(parent, (END_FALLS, END_LAST, END_ALL), END_LABELS, END_TIPS, f"{object_prefix}_end")
        self._end_group.buttonClicked.connect(lambda _b: self._commit())
        self.falls_in_row = spin("falls_in_row", 1, 99)
        self.falls_in_row.setToolTip("How many shifts against the rise in a row end the window (it ends before the first of them).")
        self.last_cycle = field("last_cycle", "The last cycle any end rule may take (empty: the end of the series). Needed by 'At last cycle'.")
        self.tau_min = field("tau_min", "τ, the decay in bilayers, is kept at or above this.")
        self.tau_max = field("tau_max", "τ is kept at or below this.")
        self.a_min = field("a_min", "A, the size of the rise (in the trace unit, as a rise), is kept at or above this.")
        self.a_max = field("a_max", "A is kept at or below this (empty: no upper limit).")
        weight_row, self._weight_group, self.weight_buttons = segmented_buttons(
            parent, (WEIGHT_INVERSE_VARIANCE, WEIGHT_EQUAL), WEIGHT_LABELS, WEIGHT_TIPS, f"{object_prefix}_weighting"
        )
        self._weight_group.buttonClicked.connect(lambda _b: self._commit())
        self.min_points = spin("min_points", 4, 999)
        self.min_points.setToolTip("A ROI with fewer usable cycles in its window gets no fit (and says so).")
        self.levelled_factor = field("levelled_factor", f"'{FLAG_NOT_LEVELLED}' when the window is shorter than this many τ: A and τ then rest on a curve that has not bent over yet.")
        self.poor_fit_factor = field("poor_fit_factor", f"'{FLAG_POOR_FIT}' when a ROI's reduced χ² is more than this many times the median of the ROIs fitted together.")
        self.curves = IconToggle(fit_curves_toggle_icon, CURVES_TIP, parent)
        self.curves.setObjectName(f"{object_prefix}_curves")
        self.curves.toggled.connect(self._curves_toggled)
        self.note = QLabel("", parent)
        self.note.setObjectName(f"{object_prefix}_note")
        self.note.setWordWrap(True)
        self.note.setMaximumWidth(340)
        self.reset_button = reset_button(parent, f"{object_prefix}_reset", self.reset)
        self.reset_button.setToolTip("Every fit option back to its default (one undo step). The Fitted curves toggle stays.")

        def pair(low: QLineEdit, high: QLineEdit) -> QWidget:
            return widgets_row(parent, low, QLabel("to", parent), high)

        rows = [
            ("Fit window", None),
            ("First fitted cycle", self.start_cycle),
            ("End", end_row),
            ("Falls in a row", self.falls_in_row),
            ("Last cycle", self.last_cycle),
            ("Limits", None),
            ("τ (bilayers)", pair(self.tau_min, self.tau_max)),
            ("A (trace unit)", pair(self.a_min, self.a_max)),
            ("Fit", None),
            ("Weighting", weight_row),
            ("Minimum points", self.min_points),
            ("Flags", None),
            ("Not levelled off", widgets_row(parent, QLabel("window <", parent), self.levelled_factor, QLabel("× τ", parent))),
            ("Poor fit", widgets_row(parent, QLabel("χ²red >", parent), self.poor_fit_factor, QLabel("× the median", parent))),
            ("Plot", None),
            ("Fitted curves", self.curves),
            ("", self.note),
        ]
        self.menu = GroupMenuButton(fit_menu_icon, FIT_TIP, rows, parent, footer=self.reset_button)
        self.menu.setObjectName(f"{object_prefix}_menu")
        self._settings.changed.connect(self.refresh)
        self.refresh()

    # -- reading and writing ------------------------------------------------------------------------------------------------------

    def settings(self) -> LblFitSettings:
        return self._settings

    def curves_shown(self) -> bool:
        return self.curves.isChecked()

    def problem(self) -> str:
        """Why the typed options are not applied ("" when they are)."""
        return self._problem

    def typed_options(self) -> LblFitOptions:
        """The options as the fields say now (ValueError naming the field that is not a number)."""
        end = next(key for key, button in self.end_buttons.items() if button.isChecked())
        weighting = next(key for key, button in self.weight_buttons.items() if button.isChecked())
        return LblFitOptions(
            start_cycle=self.start_cycle.value(),
            end_rule=end,
            falls_in_row=self.falls_in_row.value(),
            last_cycle=_number(self.last_cycle, "Last cycle", empty=math.inf, integer=True),
            weighting=weighting,
            tau_min=float(_number(self.tau_min, "τ minimum")),
            tau_max=float(_number(self.tau_max, "τ maximum")),
            a_min=float(_number(self.a_min, "A minimum")),
            a_max=float(_number(self.a_max, "A maximum", empty=math.inf)),
            min_points=self.min_points.value(),
            levelled_factor=float(_number(self.levelled_factor, "Not levelled off")),
            poor_fit_factor=float(_number(self.poor_fit_factor, "Poor fit")),
        )

    def _commit(self, *_args: object) -> None:
        """A field was changed: apply the options it makes when they can be used, else say why in red and keep the last usable ones."""
        if self._syncing:
            return
        self.falls_in_row.setEnabled(self.end_buttons[END_FALLS].isChecked())
        try:
            options = self.typed_options()
            problem = options.problem()
        except ValueError as error:
            options, problem = None, str(error)
        if problem or options is None:
            self._problem = f"Not applied: {problem}."
            self.refresh_note()
            return
        self._problem = ""
        if options == self._settings.options():
            self.refresh()  # the same options typed another way ("3.0" for 3): show them as stored
            return
        self._settings.set_options(options)  # -> changed -> refresh

    def reset(self) -> None:
        self._problem = ""
        if self._settings.options() != LblFitOptions():
            self._settings.set_options(LblFitOptions())
        else:
            self.refresh()

    def refresh(self) -> None:
        """Show the settings' options (after an edit, an undo, a session load); a red note of options that were not applied goes."""
        o = self._settings.options()
        self._problem = ""
        self._syncing = True
        try:
            self.start_cycle.setValue(o.start_cycle)
            self.end_buttons[o.end_rule].setChecked(True)
            self.falls_in_row.setValue(o.falls_in_row)
            self.falls_in_row.setEnabled(o.end_rule == END_FALLS)
            self.last_cycle.setText("" if o.last_cycle is None else str(o.last_cycle))
            self.tau_min.setText(f"{o.tau_min:g}")
            self.tau_max.setText(f"{o.tau_max:g}")
            self.a_min.setText(f"{o.a_min:g}")
            self.a_max.setText("" if math.isinf(o.a_max) else f"{o.a_max:g}")
            self.weight_buttons[o.weighting].setChecked(True)
            self.min_points.setValue(o.min_points)
            self.levelled_factor.setText(f"{o.levelled_factor:g}")
            self.poor_fit_factor.setText(f"{o.poor_fit_factor:g}")
        finally:
            self._syncing = False
        self.reset_button.setEnabled(o != LblFitOptions())
        self.refresh_note()

    def refresh_note(self) -> None:
        """The status line: the red reason the typed options were not applied, else the fits' summary."""
        theme = get_active_theme()
        if self._problem:
            self.note.setText(self._problem)
            self.note.setStyleSheet(f"color: {theme.accent_red};")
        else:
            self.note.setText(summary_text(self._summary() if self._summary is not None else None))
            self.note.setStyleSheet(f"color: {theme.text_dim};")
        self.menu.set_row_visible(self.note, bool(self.note.text()))
        self.menu.relayout()

    # -- the curve toggle ---------------------------------------------------------------------------------------------------------

    def _curves_toggled(self, on: bool) -> None:
        if self._store is not None:
            self._store.set(CURVES_KEY, bool(on))
        self.curves_changed.emit()

    def restore_ui_state(self, store: UiStateStore) -> None:
        self._store = store
        on = store.get(CURVES_KEY)
        self.curves.blockSignals(True)
        self.curves.setChecked(bool(on) if isinstance(on, bool) else False)
        self.curves.blockSignals(False)

    def refresh_theme(self) -> None:
        self.menu.refresh_theme()
        self.curves.refresh_theme()
        segment = segment_stylesheet()
        for button in (*self.end_buttons.values(), *self.weight_buttons.values()):
            button.setStyleSheet(segment)
        self.refresh_note()


def summary_text(summary: FitSummary | None) -> str:
    """One line on the fits: how many ROIs have S0, how many none, the share with each flag."""
    if summary is None:
        return ""
    if summary.running and not summary.fitted and not summary.no_fit:
        return "Fitting..."
    total = summary.fitted + summary.no_fit
    if not total:
        return "No fits yet: they run while the ROI table shows the S0 column or this plot shows the fitted curves."
    parts = [f"S0 for {summary.fitted:,} ROI{'s' if summary.fitted != 1 else ''}"]
    if summary.no_fit:
        parts.append(f"none for {summary.no_fit:,}")
    for flag in (FLAG_POOR_FIT, FLAG_NOT_LEVELLED):
        count = summary.flags.get(flag, 0)
        if count and summary.fitted:
            parts.append(f"{100.0 * count / summary.fitted:.1f} % {flag}")
    if math.isfinite(summary.median_chi2):
        parts.append(f"median χ²red {summary.median_chi2:.2f}")
    return " · ".join(parts) + (" (fitting...)" if summary.running else "")
