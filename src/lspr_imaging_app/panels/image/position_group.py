"""The "Position" group of the Image panel's Corrections tab (2026-12-06; the button was in the Analysis tab, named "Motion", until then).

Screen purpose: start and stop the **position check** (where each frame sits on the sensor against the reference cube) and reach its window.
The position check changes with time (cube); the chromatic correction beside it changes with wavelength. Nothing is corrected yet: the check only
measures (plan: `docs/position_correction_plan_2026-12-05.md`).

One captioned icon group, like the Chromatic groups beside it:

    [play / stop]
      Position

- Click: run the check at the chosen **density**, one frame in every N in recording order (default 5; 1 = every frame; 2026-12-06). While it runs
  the button is a red **Stop**. The play icon is the app's "start this computation", as the chromatic Run beside it.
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
_STOP_COLOR = "#ef4444"  # as the Export tab's cancel
_POSITION_COLOR = "#38bdf8"
_POSITION_TIP = (
    "Position check: where each frame sits on the sensor against the reference cube. A click measures {density}; right-click: the density and the "
    "results. A shifted image moves what the sample and reference ROIs cover. Runs in the background; the status bar says the result, and the position "
    "window opens when something is over the limits. Nothing is corrected yet."
)
DENSITY_LABEL = "Measure one frame in every"
_DENSITY_TIP = (
    "How densely the check measures: one frame in every N, in the order they were recorded, so the measured frames are evenly spread in time (each "
    "cube keeps at least one). 1 = every frame. A skipped frame is time not looked at; a larger N is faster."
)
_POSITION_STOP_TIP = "Stop the position check."

POSITION_RUN_TEXT = "Run position check"
POSITION_SHOW_TEXT = "Show position results"

INFO_HTML = (
    "<b>Position check</b><br>Where each frame sits against one reference cube (the reference frame's cube), each frame compared at its own wavelength. "
    "Click: measure one frame in every N (the density, right-click; 5 unless changed). Right-click: also the results. The position window shows the shift of every cube (Per cube) or range and jitter per "
    "experiment step (Per step), with their limits. Results are saved in the session; nothing is corrected yet. While it runs the button is Stop."
)


class PositionGroup(QWidget):
    position_requested = pyqtSignal()
    position_stop_requested = pyqtSignal()
    position_show_requested = pyqtSignal()
    status_message = pyqtSignal(str)  # a message to show on the status bar (see `announce`)
    density_changed = pyqtSignal(int)  # the user picked another N (one frame in every N)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._position_running = False
        self._icon_cache: dict[tuple[str, str], QIcon] = {}
        self._every = DEFAULT_EVERY
        self._info_source: Callable[[int], tuple[int, str]] | None = None  # N -> (largest N allowed, what N measures)

        self.position_button = QToolButton(self)
        style_general_icon_button(self.position_button)
        self.position_button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        self.position_button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        group, self._caption = labeled_icon_group(self, self.position_button, "Position")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(group)

        self.position_button.clicked.connect(lambda _checked=False: self._clicked())
        self.position_button.customContextMenuRequested.connect(self._show_menu)
        self._refresh_icons()

    # -- driven by the owner -------------------------------------------------------------------------------------------------

    def set_position_running(self, running: bool) -> None:
        """The position check is running (the button is the Stop meanwhile) or not."""
        self._position_running = bool(running)
        self._refresh_icons()

    def is_position_running(self) -> bool:
        return self._position_running

    def density(self) -> int:
        """N: a click measures one frame in every N."""
        return self._every

    def set_density(self, every: int) -> None:
        """Show ``every`` as the density (a saved choice being restored); emits nothing."""
        self._every = max(int(every), 1)
        self._refresh_icons()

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
            menu.addSeparator()
        show = give_icon(menu.addAction(POSITION_SHOW_TEXT), "position_show")
        show.triggered.connect(lambda _checked=False: self.position_show_requested.emit())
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
        if self._position_running:
            self.position_button.setIcon(self._icon("player-stop", _STOP_COLOR))
            self.position_button.setToolTip(_POSITION_STOP_TIP)
            self._caption.setText("Stop")
        else:
            self.position_button.setIcon(self._icon("player-play", _POSITION_COLOR))
            self.position_button.setToolTip(_POSITION_TIP.format(density=self._density_text()))
            self._caption.setText("Position")
