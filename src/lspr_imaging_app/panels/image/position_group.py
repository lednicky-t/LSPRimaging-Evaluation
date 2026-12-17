"""The "Position" group of the Image panel's Corrections tab (2026-12-06; the button was in the Analysis tab, named "Motion", until then).

Screen purpose: start and stop the **position check** (where each frame sits on the sensor against the reference cube) and reach its window.
The position check changes with time (cube); the chromatic correction beside it changes with wavelength. The check measures; the **position
correction** made from it is optional (2026-12-06, plan: `docs/corrections_unification_plan_2026-12-06.md` section 13).

One captioned icon group, like the Chromatic groups beside it:

    [play / stop] [wand]
          Position

- The wand (checkable) switches the position correction on and off, like the chromatic correction's wand: green while applied. Available once a
  check result that fits the images is there; its tooltip says what is applied (from the owner, ``set_apply_state``).

- Click: run the check at the chosen **density**, one frame in every N in recording order (default 5; 1 = every frame; 2026-12-06). While it runs
  the button is a red **Stop**. The play icon is the app's "start this computation", as the chromatic Run beside it.
- Right-click: **Correction grid**, the step the correction's shifts are rounded to (0.02 / 0.05 / 0.1 px; 2026-12-07). Changing it while the
  correction is on rebuilds the correction (the owner does). Measured on LbL (plan doc section 16): the grid does not change the noise; a finer
  grid follows the measured shift more closely but makes more distinct positions, so the scan and the out-of-date check after every edit are
  slower (against 0.05, 5 s check: 0.02 check ~14 s, scan 1.6x; 0.1 check ~3.6 s, scan 0.75x, single cubes up to ~0.36 nm off the exact
  correction).
- Right-click also offers **Estimate effect** once an up-to-date check exists (`panels/image/position_effect_presenter.py`): would the correction
  help these data? While it runs the entry is its Stop.
- Right-click: the density (a spin box, with what it measures: how many frames, the time between two measured frames when the frames have times, and
  about how long the run takes), **Run position check** and **Show position results** (the position window). While a check runs only the results.
  The text under the spin box comes from the owner (``set_density_info_source``): this group knows nothing of the dataset.
- The result is one sentence on the status bar (``status_message``); the window (`panels/position_window.py`) opens by itself only when something
  moved over the limits.

A display and a button, nothing more: the buttons only emit requests; `panels/image/position_presenter.py` starts the check and tells this group
what is running (``set_position_running``). It touches no module and no file.
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QPoint, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QMenu, QSpinBox, QToolButton, QVBoxLayout, QWidget, QWidgetAction

from ...analysis.position_check import DEFAULT_EVERY

from lspr_ui import load_tabler_icon

from ..menu_icons import give_icon
from ..ribbon_group import labeled_icon_group
from .general_group import ICON_SIZE, style_general_icon_button

_RENDER_SIZE = ICON_SIZE * 2
_STROKE_WIDTH = 2.1
_STOP_COLOR = "#ef4444"  # as the OME-Zarr tab's cancel
_POSITION_COLOR = "#38bdf8"
_POSITION_TIP = (
    "Position check: where each frame sits on the sensor against the reference cube. A click measures {density}; right-click: the density and the "
    "results. A shifted image moves what the sample and reference ROIs cover. Runs in the background; the status bar says the result, and the position "
    "window opens when something is over the limits. The wand beside it applies the correction."
)
DENSITY_LABEL = "Measure one frame in every"
_DENSITY_TIP = (
    "How densely the check measures: one frame in every N, in the order they were recorded, so the measured frames are evenly spread in time (each "
    "cube keeps at least one). 1 = every frame. A skipped frame is time not looked at; a larger N is faster."
)
_POSITION_STOP_TIP = "Stop the position check."
_APPLY_COLOR = "#22c55e"  # green while applied, as the chromatic correction's wand
_OFF_COLOR = "#94a3b8"
_APPLY_UNAVAILABLE_TIP = (
    "Position correction (off). Run the position check first: the correction moves the ROIs with the measured position of each cube. Whether it helps "
    "your data: right-click Position, Estimate effect."
)
_APPLY_ON_TIP = "Position correction applied (click to switch it off)."

POSITION_RUN_TEXT = "Run position check"
POSITION_SHOW_TEXT = "Show position results"
GRID_TEXT = "Correction grid"
GRID_STEPS_PX = (0.02, 0.05, 0.1)
DEFAULT_GRID_PX = 0.05
_GRID_LABELS = {0.02: "0.02 px (finer, slower)", 0.05: "0.05 px (default)", 0.1: "0.1 px (coarser, faster)"}
_GRID_TIP = (
    "The step the position correction's shifts are rounded to. It does not change the noise (measured); a finer grid follows the measured shift "
    "more closely but gives more distinct positions, so scans and the out-of-date check after each edit are slower. Changing it while the "
    "correction is on marks the cubes whose rounded position changes out of date."
)
EFFECT_TEXT = "Estimate effect"
EFFECT_STOP_TEXT = "Stop Estimate effect"
_EFFECT_TIP = (
    "Would the position correction help these data? Scans the stretches of cubes where it moves the image most, without and with it, fits them "
    "with the session's metric and compares noise and drift per ROI (a few minutes; nothing is saved)."
)

INFO_HTML = (
    "<b>Position check</b><br>Where each frame sits against one reference cube (the reference frame's cube), each frame compared at its own wavelength. "
    "Click: measure one frame in every N (the density, right-click; 5 unless changed). Right-click: also the results. The position window shows the shift of every cube (Per cube) or range and jitter per "
    "experiment step (Per step), with their limits. Results are saved in the session. While it runs the button is Stop.<br><br>"
    "<b>Position correction</b> (the wand): optional. Each cube's ROIs (and, by whole pixels, its masks) follow that cube's measured position, one "
    "shift per cube, rounded to the correction grid (right-click: 0.02, 0.05 or 0.1 px). Switching it on or off marks the moved cubes out of "
    "date; Update rescans them."
)


class PositionGroup(QWidget):
    position_requested = pyqtSignal()
    position_stop_requested = pyqtSignal()
    position_show_requested = pyqtSignal()
    status_message = pyqtSignal(str)  # a message to show on the status bar (see `announce`)
    density_changed = pyqtSignal(int)  # the user picked another N (one frame in every N)
    apply_toggled = pyqtSignal(bool)  # the user switched the position correction on / off
    effect_requested = pyqtSignal()  # Estimate effect (the menu)
    effect_stop_requested = pyqtSignal()
    grid_changed = pyqtSignal(float)  # the user picked another correction grid (px)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._position_running = False
        self._icon_cache: dict[tuple[str, str], QIcon] = {}
        self._every = DEFAULT_EVERY
        self._info_source: Callable[[int], tuple[int, str]] | None = None  # N -> (largest N allowed, what N measures)
        self._effect_running = False
        self._effect_available = False  # an up-to-date check exists (the owner says): only then can the effect be estimated
        self._grid = DEFAULT_GRID_PX

        self.position_button = QToolButton(self)
        style_general_icon_button(self.position_button)
        self.position_button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        self.position_button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.apply_button = QToolButton(self)
        style_general_icon_button(self.apply_button)
        self.apply_button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        self.apply_button.setCheckable(True)
        self.apply_button.setEnabled(False)
        self._apply_tip = _APPLY_UNAVAILABLE_TIP
        row = QWidget(self)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(2)
        row_layout.addWidget(self.position_button)
        row_layout.addWidget(self.apply_button)
        group, self._caption = labeled_icon_group(self, row, "Position")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(group)

        self.position_button.clicked.connect(lambda _checked=False: self._clicked())
        self.position_button.customContextMenuRequested.connect(self._show_menu)
        self.apply_button.toggled.connect(self._on_apply_toggled)
        self._refresh_icons()

    # -- driven by the owner -------------------------------------------------------------------------------------------------

    def set_position_running(self, running: bool) -> None:
        """The position check is running (the button is the Stop meanwhile) or not."""
        self._position_running = bool(running)
        self._refresh_icons()

    def is_position_running(self) -> bool:
        return self._position_running

    def set_apply_state(self, applied: bool, available: bool, tip: str) -> None:
        """Show the position correction as applied or not; ``available``: the wand may be pressed (a switched-on correction can always be switched
        off). ``tip``: what is applied, or why it cannot be. Emits nothing."""
        self.apply_button.blockSignals(True)
        self.apply_button.setChecked(bool(applied))
        self.apply_button.blockSignals(False)
        self.apply_button.setEnabled(bool(available) or bool(applied))
        self._apply_tip = tip or (_APPLY_ON_TIP if applied else _APPLY_UNAVAILABLE_TIP)
        self._refresh_icons()

    def set_effect_running(self, running: bool) -> None:
        """Estimate effect is running (its menu entry is then its Stop)."""
        self._effect_running = bool(running)

    def set_effect_available(self, available: bool) -> None:
        """Whether Estimate effect can run now (an up-to-date check exists); the menu offers it only then."""
        self._effect_available = bool(available)

    def _on_apply_toggled(self, checked: bool) -> None:
        self._refresh_icons()
        self.apply_toggled.emit(bool(checked))

    def density(self) -> int:
        """N: a click measures one frame in every N."""
        return self._every

    def set_density(self, every: int) -> None:
        """Show ``every`` as the density (a saved choice being restored); emits nothing."""
        self._every = max(int(every), 1)
        self._refresh_icons()

    def grid(self) -> float:
        """The correction grid (px) the correction's shifts are rounded to."""
        return self._grid

    def set_grid(self, step_px: float) -> None:
        """Show ``step_px`` as the grid (a saved choice being restored; the nearest offered step); emits nothing."""
        self._grid = min(GRID_STEPS_PX, key=lambda q: abs(q - float(step_px)))

    def _pick_grid(self, step_px: float) -> None:
        if step_px != self._grid:
            self._grid = step_px
            self.grid_changed.emit(step_px)

    def set_density_info_source(self, source: Callable[[int], tuple[int, str]] | None) -> None:
        """``source(N)`` -> (the largest N the dataset allows, one line on what N measures); asked when the menu opens and at each spin box step."""
        self._info_source = source

    def _density_text(self) -> str:
        return "every frame" if self._every == 1 else f"one frame in every {self._every}"

    def announce(self, text: str) -> None:
        """Say ``text`` on the status bar: the position check's result or why it did not start."""
        if text:
            self.status_message.emit(text)

    def info_html(self) -> str:
        return INFO_HTML

    def refresh_theme(self) -> None:
        style_general_icon_button(self.position_button)
        self._icon_cache.clear()
        self._refresh_icons()

    # -- the button -----------------------------------------------------------------------------------------------------------

    def _clicked(self) -> None:
        if self._position_running:
            self.position_stop_requested.emit()
        else:
            self.position_requested.emit()

    def position_menu(self) -> QMenu:
        """The right-click menu. While a check runs only the results can be looked at (the button itself is the Stop). Made new for each
        right-click; the caller deletes it."""
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        if not self._position_running:
            density = QWidgetAction(menu)
            density.setDefaultWidget(self._density_editor(menu))
            menu.addAction(density)
            run = give_icon(menu.addAction(POSITION_RUN_TEXT), "position_run")
            run.triggered.connect(lambda _checked=False: self.position_requested.emit())
            grid = menu.addMenu(GRID_TEXT)
            grid.setToolTipsVisible(True)
            give_icon(grid.menuAction(), "position_grid")
            grid.menuAction().setToolTip(_GRID_TIP)
            for step in GRID_STEPS_PX:
                choice = grid.addAction(_GRID_LABELS[step])
                choice.setCheckable(True)
                choice.setChecked(step == self._grid)
                choice.setToolTip(_GRID_TIP)
                choice.triggered.connect(lambda _checked=False, q=step: self._pick_grid(q))
            menu.addSeparator()
        show = give_icon(menu.addAction(POSITION_SHOW_TEXT), "position_show")
        show.triggered.connect(lambda _checked=False: self.position_show_requested.emit())
        if self._effect_running:
            stop = give_icon(menu.addAction(EFFECT_STOP_TEXT), "position_effect_stop")
            stop.triggered.connect(lambda _checked=False: self.effect_stop_requested.emit())
        elif self._effect_available and not self._position_running:
            effect = give_icon(menu.addAction(EFFECT_TEXT), "position_effect")
            effect.setToolTip(_EFFECT_TIP)
            effect.triggered.connect(lambda _checked=False: self.effect_requested.emit())
        return menu

    def _density_editor(self, parent: QWidget) -> QWidget:
        """The density row of the menu: the spin box and, under it, what that N measures (from the owner)."""
        editor = QWidget(parent)
        column = QVBoxLayout(editor)
        column.setContentsMargins(8, 4, 8, 4)
        row = QHBoxLayout()
        label = QLabel(DENSITY_LABEL, editor)
        spin = QSpinBox(editor)
        spin.setObjectName("position_density")
        maximum = self._info_source(self._every)[0] if self._info_source is not None else 10_000
        spin.setRange(1, max(maximum, 1))
        spin.setValue(min(self._every, spin.maximum()))
        spin.setToolTip(_DENSITY_TIP)
        label.setToolTip(_DENSITY_TIP)
        row.addWidget(label)
        row.addWidget(spin)
        row.addStretch(1)
        column.addLayout(row)
        info = QLabel(editor)
        info.setObjectName("position_density_info")
        column.addWidget(info)

        def show(value: int) -> None:
            info.setText(self._info_source(value)[1] if self._info_source is not None else "")
            if value != self._every:
                self._every = value
                self._refresh_icons()
                self.density_changed.emit(value)

        spin.valueChanged.connect(show)
        info.setText(self._info_source(spin.value())[1] if self._info_source is not None else "")
        return editor

    def _show_menu(self, pos: QPoint) -> None:
        menu = self.position_menu()
        menu.exec(self.position_button.mapToGlobal(pos))
        menu.deleteLater()

    def _icon(self, name: str, color: str) -> QIcon:
        key = (name, color)
        icon = self._icon_cache.get(key)
        if icon is None:
            icon = self._icon_cache[key] = load_tabler_icon(name, color=color, size=_RENDER_SIZE, stroke_width=_STROKE_WIDTH)
        return icon

    def _refresh_icons(self) -> None:
        applied = self.apply_button.isChecked()
        self.apply_button.setIcon(self._icon("wand" if applied else "wand-off", _APPLY_COLOR if applied else _OFF_COLOR))
        self.apply_button.setToolTip(self._apply_tip)
        if self._position_running:
            self.position_button.setIcon(self._icon("player-stop", _STOP_COLOR))
            self.position_button.setToolTip(_POSITION_STOP_TIP)
            self._caption.setText("Stop")
        else:
            self.position_button.setIcon(self._icon("player-play", _POSITION_COLOR))
            self.position_button.setToolTip(_POSITION_TIP.format(density=self._density_text()))
            self._caption.setText("Position")
