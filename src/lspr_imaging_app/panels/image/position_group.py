"""The "Position" group of the Image panel's Corrections tab (2026-12-06; the button was in the Analysis tab, named "Motion", until then).

Screen purpose: start and stop the **position check** (where each frame sits on the sensor against the reference cube) and reach its window.
The position check changes with time (cube); the chromatic correction beside it changes with wavelength. Nothing is corrected yet: the check only
measures (plan: `docs/position_correction_plan_2026-12-05.md`).

One captioned icon group, like the Chromatic groups beside it:

    [play / stop]
      Position

- Click: run the check (every frame; the quick check of one wavelength was retired 2026-12-06). While it runs the button is a red **Stop**. The play
  icon is the app's "start this computation", as the chromatic Run beside it.
- Right-click: **Run position check** and **Show position results** (the position window). While a check runs only the results.
- The result is one sentence on the status bar (``status_message``); the window (`panels/position_window.py`) opens by itself only when something
  moved over the limits.

A display and a button, nothing more: the buttons only emit requests; `panels/image/position_presenter.py` starts the check and tells this group
what is running (``set_position_running``). It touches no module and no file.
"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QMenu, QToolButton, QWidget, QHBoxLayout

from lspr_ui import load_tabler_icon

from ..menu_icons import give_icon
from ..ribbon_group import labeled_icon_group
from .general_group import ICON_SIZE, style_general_icon_button

_RENDER_SIZE = ICON_SIZE * 2
_STROKE_WIDTH = 2.1
_STOP_COLOR = "#ef4444"  # as the Export tab's cancel
_POSITION_COLOR = "#38bdf8"
_POSITION_TIP = (
    "Position check: where each frame sits on the sensor against the reference cube. A click measures every frame; right-click: also the results. "
    "A shifted image moves what the sample and reference ROIs cover. Runs in the background; the status bar says the result, and the position window "
    "opens when something is over the limits. Nothing is corrected yet."
)
_POSITION_STOP_TIP = "Stop the position check."

POSITION_RUN_TEXT = "Run position check: every frame"
POSITION_SHOW_TEXT = "Show position results"

INFO_HTML = (
    "<b>Position check</b><br>Where each frame sits against one reference cube (the reference frame's cube), each frame compared at its own wavelength. "
    "Click: measure every frame. Right-click: also the results. The position window shows the shift of every cube (Per cube) or range and jitter per "
    "experiment step (Per step), with their limits. Results are saved in the session; nothing is corrected yet. While it runs the button is Stop."
)


class PositionGroup(QWidget):
    position_requested = pyqtSignal()
    position_stop_requested = pyqtSignal()
    position_show_requested = pyqtSignal()
    status_message = pyqtSignal(str)  # a message to show on the status bar (see `announce`)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._position_running = False
        self._icon_cache: dict[tuple[str, str], QIcon] = {}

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
            run = give_icon(menu.addAction(POSITION_RUN_TEXT), "position_run")
            run.triggered.connect(lambda _checked=False: self.position_requested.emit())
            menu.addSeparator()
        show = give_icon(menu.addAction(POSITION_SHOW_TEXT), "position_show")
        show.triggered.connect(lambda _checked=False: self.position_show_requested.emit())
        return menu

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
            self.position_button.setToolTip(_POSITION_TIP)
            self._caption.setText("Position")
