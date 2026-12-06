"""The Image panel's "Analysis" ribbon tab (2026-10-24, maintainer request: move the Workflow panel's Analysis section here; the Workflow
panel is on its way out).

Screen purpose: start and stop the scan (step 1 of the analysis: mean / STD / pixel counts per ROI, cube, wavelength and side, saved to
``analysis/scan.h5`` of the session), choose how much of it to redo, and reach the file.

Layout (one ribbon row, captioned groups):

    [live]  |  [refresh / stop]  |  [move]  |  [map gear refresh legend hover export]  |  [folder]
     Live        Update             Motion                 Signal map                       Scan file

- **Update** (one button since 2026-12-04, maintainer request; before, two buttons "Scan" and "Fast scan" and a Mode pick-up):
  - Left click: **Update** reads again only the cubes whose inputs changed since the last scan (``analysis/scan_fingerprint.py``); on a
    session with no scan that is every cube. The same numbers as a complete scan, less waiting.
  - Right click: a menu with **Update** and **Complete scan** (read every cube again for every ROI, whatever the file holds: for when the
    raw files may have changed under the same names, which the out-of-date check cannot see). The menu's third entry is the tick **Follow the cube range** (below).
  - Its face says what a click does and whether there is work to do: the refresh icon in amber with the caption "Update" while some cubes are
    out of date, there is no scan yet or it is not known; the same icon dim with the caption "Up to date" when every stored cell is current (a
    click then checks and says "up to date"). While a scan runs it is a red **Stop** (as the Export tab's), which stops it like the Cancel in
    the status bar's task indicator; cubes that were finished stay saved. No menu while a scan runs.
- **Selected ROIs** (2026-12-04, maintainer request): with ROIs selected, Update and Complete scan cover those only (and the reference ROIs they
  are linked to); with nothing selected, every ROI. The tooltip, the menu entries and the "i" text say which (``set_scope``). ROIs the
  selected ones' edit put out of date are read with them (``analysis/scan_neighbours.py``). The button's amber / "Up to date" face answers
  for what a click would read; the tooltip says how many more cubes are out of date for other ROIs only.
- **Follow the cube range** (2026-12-04, maintainer request): a tick in the Update button's right-click menu, with the range icon; off by
  default and remembered. On, with a cube range set above the sliders, Update and Complete scan read the cubes inside it only, and the
  button's face answers for those cubes (the tooltip says how many outside are out of date). The wavelength range is **not** used: a scan
  file holds every wavelength of a cube.
- **Worker processes:** the app keeps them ready between scans (``analysis/scan_pool.py``); there is no control any more (the Normal / Performance
  pick-up was retired 2026-12-04). What they are doing is a line of the "i" text; a pool that cannot start is announced on the status bar.
- **Motion** (2026-11-07; rebuilt 2026-12-05): the image-motion check, how far the image moves against one reference cube. A moving image shifts what the sample and
  reference ROIs cover, so it adds noise or a trend. A click runs the quick check (the wavelength of the image on screen, every cube); the right-click menu has the quick
  and the full check (every frame) and **Show motion results**. It runs in the background (while it runs the same button is a red Stop). The result is one sentence on the
  status bar (``announce``); the motion window (``panels/motion_window.py``) opens by itself only when something moved over the limits.
- **Signal map** (2026-11-10): every ROI coloured by its response; its own widget and docstring, ``signal_map_group.py``.
- **Scan file:** opens the folder that holds the scan file the Spectra and Sensorgram panels are showing. Visible only while the file exists.
- **Text:** what the last scan did ("scanned in ...", "up to date", why it could not start) is the "i" icon's text while this tab is open and the
  Update button's tooltip; a message that must be seen (a refusal, an outcome) also goes to the status bar. Progress and Cancel are the
  task indicator's.

A display and a few buttons, nothing more: the buttons only emit requests, and the owner (``app_rewrite._wire_analysis_scan``) starts
``analysis/scan_task.ScanTask`` and tells this tab what is running (``set_running``), how many cubes are out of date (``set_out_of_date``), what
to say (``set_status``) and whether the file exists (``set_scan_file_available``). It touches no module and no file.
"""

from __future__ import annotations

import html

from PyQt6.QtCore import QPoint, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QMenu, QToolButton, QWidget

from lspr_ui import get_active_theme, load_tabler_icon

from ...analysis.motion_store import FULL, QUICK
from ...analysis.live_state import AnalysisLiveModule
from ...analysis.scan_pool import IDLE_WORKER_MB
from ..live_toggle import LiveToggle
from ..menu_icons import give_icon
from ..ribbon_group import labeled_icon_group, ribbon_separator
from .general_group import ICON_SIZE, style_general_icon_button
from .signal_map_group import SignalMapGroup

_RENDER_SIZE = ICON_SIZE * 2
_STROKE_WIDTH = 2.1
_STOP_COLOR = "#ef4444"  # as the Export tab's cancel
_WORK_COLOR = "#f59e0b"  # amber: something to do (the Signal map's and the ROI table's refresh wear it too)
_UPDATE_TIP = (
    "Update: read again only the cubes whose inputs changed since the last scan (ROIs, masks, chromatic correction, background, frame "
    "roles) and save them to analysis/scan.h5 of this session. The same numbers as a complete scan, less waiting.\n"
    "Right-click: Complete scan (every cube again)."
)
_STOP_TIP = "Stop the scan. Cubes that are already finished stay saved; Update continues."
_FILE_TIP = "Open the folder of the scan file (analysis/scan.h5 of this session)."
_MOTION_COLOR = "#38bdf8"
_MOTION_TIP = (
    "Motion: how far the image moves against the reference cube. A click runs the quick check (the wavelength of the image on screen, every cube). "
    "Right-click: quick check, full check (every frame) and the results. A moving image shifts what the sample and reference ROIs cover. "
    "Runs in the background; the status bar says the result, and the motion window opens when something is over the limits."
)
_MOTION_STOP_TIP = "Stop the motion measurement."

MOTION_QUICK_TEXT = "Quick motion check: this wavelength, every cube"
MOTION_FULL_TEXT = "Full motion check: every frame"
MOTION_SHOW_TEXT = "Show motion results"

UPDATE_TEXT = "Update: only what is out of date"
COMPLETE_TEXT = "Complete scan: every cube again"
_COMPLETE_TIP = (
    "Read every frame of every cube again for every ROI, whatever the scan file holds. Gives the same numbers as Update when nothing changed; "
    "use it when the raw files may have been replaced under the same names (the out-of-date check looks at file names, not contents)."
)


FOLLOW_TEXT = "Follow the cube range"
_FOLLOW_TIP = (
    "On: Update and Complete scan read only the cubes inside the Range set above the sliders. The wavelength range is not used: "
    "a scan reads every wavelength of a cube."
)


def pool_state_text(state: str, workers: int) -> str:
    """One line about the worker processes kept ready between scans, for the "i" text."""
    if state == "starting":
        return f"Starting {workers} worker processes..." if workers else "Starting the worker processes..."
    if state == "ready":
        return f"Worker processes: {workers} ready (about {workers * IDLE_WORKER_MB} MB while idle)."
    if state == "idle":
        return "Worker processes: closed after a while without a scan; they start again when something is out of date, or with the next scan."
    if state == "failed":
        return "The worker processes could not be kept ready; each scan starts its own (a few seconds more per scan)."
    return ""


class AnalysisTab(QWidget):
    run_requested = pyqtSignal(bool)  # True = Update (only what is out of date), False = Complete scan (every cube)
    stop_requested = pyqtSignal()
    follow_range_toggled = pyqtSignal(bool)  # the menu tick "Follow the cube range" was changed by the user
    open_folder_requested = pyqtSignal()
    motion_requested = pyqtSignal(str)  # the depth of the check: "quick" or "full" (`analysis/motion_store.py`)
    motion_stop_requested = pyqtSignal()
    motion_show_requested = pyqtSignal()
    status_message = pyqtSignal(str)  # a message to show on the status bar (see `set_status`)
    info_changed = pyqtSignal()  # the "i" text changed (the panel re-reads it while this tab is open)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._running = False
        self._motion_running = False
        self._out_of_date: int | None = None  # cubes out of date; None = not known (no scan, not checked yet, or a change since the check)
        self._pool_line = ""
        self._selected = 0  # selected ROIs a scan would be limited to; 0 = every ROI
        self._added_references = 0
        self._follow_range = False
        self._range_cubes: tuple[int, int] | None = None  # (first, last) cube of the range set above the sliders; None = no cube range
        self._outside = 0  # cubes out of date outside the range a scan is limited to
        self._others = 0  # cubes out of date only for ROIs outside the selection
        self._status = "No scan yet."
        self._icon_cache: dict[tuple[str, str], QIcon] = {}

        self.live_toggle = LiveToggle(self)  # bound to the shared live / paused flag by `bind_live`
        self.run_button = self._icon_button()
        self.run_button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.folder_button = self._icon_button(_FILE_TIP)
        self.motion_button = self._icon_button()
        self.motion_button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        live_group, _ = labeled_icon_group(self, self.live_toggle, "Live")
        run_group, self._run_caption = labeled_icon_group(self, self.run_button, "Update")
        motion_group, self._motion_caption = labeled_icon_group(self, self.motion_button, "Motion")
        self.signal_map = SignalMapGroup(self)  # ROIs coloured by their response (2026-11-10, `signal_map_group.py`); wired by `app_rewrite._wire_signal_map`
        self._folder_group, _ = labeled_icon_group(self, self.folder_button, "Scan file")
        self._folder_group.setVisible(False)  # until the owner says the file exists

        self._separators: list[QFrame] = []
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        for index, group in enumerate((live_group, run_group, motion_group, self.signal_map, self._folder_group)):
            if index:
                separator = ribbon_separator(self)
                self._separators.append(separator)
                layout.addWidget(separator)
            layout.addWidget(group)
        layout.addStretch(1)

        self.run_button.clicked.connect(lambda _checked=False: self._clicked())
        self.run_button.customContextMenuRequested.connect(self._show_menu)
        self.folder_button.clicked.connect(lambda _checked=False: self.open_folder_requested.emit())
        self.motion_button.clicked.connect(lambda _checked=False: self._motion_clicked())
        self.motion_button.customContextMenuRequested.connect(self._show_motion_menu)
        self._refresh_icons()

    # -- driven by the owner -------------------------------------------------------------------------------------------------

    def bind_live(self, module: AnalysisLiveModule) -> None:
        """Share the live / paused flag with the Spectra and Sensorgram panels (the owner makes the module)."""
        self.live_toggle.bind(module)

    def set_running(self, running: bool) -> None:
        self._running = bool(running)
        self._refresh_icons()

    def set_out_of_date(self, cubes: int | None, outside: int = 0, others: int = 0) -> None:
        """How many cubes of the scan file are out of date: 0 = every stored cell is current ("Up to date"), None = not known (no scan file, the
        check has not run, or something changed since it ran). ``cubes`` are those a click would read; with a limit, ``outside`` counts the
        selection's cubes outside the cube range and ``others`` the cubes out of date only for ROIs outside the selection. Only the button's face
        and tooltip follow it; a click always runs Update."""
        cubes = None if cubes is None else max(int(cubes), 0)
        if (cubes, outside, others) != (self._out_of_date, self._outside, self._others):
            self._out_of_date, self._outside, self._others = cubes, max(int(outside), 0), max(int(others), 0)
            self._refresh_icons()

    def out_of_date(self) -> int | None:
        return self._out_of_date

    def set_scope(self, selected: int, added_references: int = 0) -> None:
        """What a click on Update would cover: ``selected`` ROIs (0 = every ROI), plus the linked references that come with them."""
        scope = (max(int(selected), 0), max(int(added_references), 0))
        if scope != (self._selected, self._added_references):
            self._selected, self._added_references = scope
            self._refresh_icons()
            self.info_changed.emit()

    def follows_range(self) -> bool:
        return self._follow_range

    def set_follow_range(self, follow: bool) -> None:
        """Restore the menu tick (does not emit ``follow_range_toggled``)."""
        if bool(follow) != self._follow_range:
            self._follow_range = bool(follow)
            self._refresh_icons()
            self.info_changed.emit()

    def set_range_cubes(self, bounds: tuple[float, float] | None) -> None:
        """The cube range set above the sliders, ``(first, last)``; None = none. It only matters while the menu tick is on."""
        bounds = None if bounds is None else (int(bounds[0]), int(bounds[1]))
        if bounds != self._range_cubes:
            self._range_cubes = bounds
            self._refresh_icons()
            self.info_changed.emit()

    def _limit_cubes(self) -> tuple[int, int] | None:
        """The cube range a click is limited to, or None."""
        return self._range_cubes if self._follow_range else None

    def scope_line(self) -> str:
        """What a limited scope covers, a sentence per limit; empty when every ROI and cube is covered."""
        lines = []
        if self._selected:
            what = f"{self._selected} selected ROI{'s' if self._selected != 1 else ''}"
            if self._added_references:
                what += f" and {self._added_references} linked reference ROI{'s' if self._added_references != 1 else ''}"
            lines.append(f"Limited to {what}. Clear the ROI selection to cover all.")
        if self._limit_cubes() is not None:
            first, last = self._limit_cubes()
            lines.append(f"Limited to cubes {first} to {last} (the Range; every wavelength is read). Right-click to stop following it.")
        return "\n".join(lines)

    def _scope_suffix(self) -> str:
        parts = [f"{self._selected} selected ROI{'s' if self._selected != 1 else ''}"] if self._selected else []
        if self._limit_cubes() is not None:
            parts.append("cubes {}-{}".format(*self._limit_cubes()))
        return f" ({', '.join(parts)})" if parts else ""

    def set_motion_running(self, running: bool) -> None:
        """The motion measurement is running (the button is the Stop meanwhile) or not."""
        self._motion_running = bool(running)
        self._refresh_icons()

    def is_motion_running(self) -> bool:
        return self._motion_running

    def announce(self, text: str) -> None:
        """Say ``text`` on the status bar without touching the scan's own status (the "i" text and the Update tooltip): the motion check's result."""
        if text:
            self.status_message.emit(text)

    def set_pool_state(self, state: str, workers: int = 0) -> None:
        """What the worker processes kept ready between scans are doing (from the scan task): a line of the "i" text; a failure is announced."""
        self._pool_line = pool_state_text(state, workers)
        self.info_changed.emit()
        if state == "failed":
            self.status_message.emit(self._pool_line)

    def pool_state_line(self) -> str:
        return self._pool_line

    def set_status(self, text: str, *, announce: bool = False) -> None:
        """What the last scan did. `announce`: also show it on the status bar (a refusal or an outcome; not the quiet "No scan yet")."""
        self._status = text
        self._refresh_icons()
        self.info_changed.emit()
        if announce and text:
            self.status_message.emit(text)

    def status_text(self) -> str:
        return self._status

    def set_scan_file_available(self, available: bool) -> None:
        self._folder_group.setVisible(bool(available))
        self._sync_separators()

    def scan_file_button_visible(self) -> bool:
        return self._folder_group.isVisibleTo(self)

    def is_running(self) -> bool:
        return self._running

    def context_menu(self) -> QMenu | None:
        """The Update button's right-click menu: Update, Complete scan and the tick "Follow the cube range". None while a scan runs (nothing to choose then; the button is Stop).
        Made new for each right-click; the caller deletes it (tests trigger its actions without showing it)."""
        if self._running:
            return None
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        update = give_icon(menu.addAction(UPDATE_TEXT + self._scope_suffix()), "scan_update")
        update.setToolTip(_UPDATE_TIP.split("\n")[0])
        update.triggered.connect(lambda _checked=False: self.run_requested.emit(True))
        complete = give_icon(menu.addAction(COMPLETE_TEXT + self._scope_suffix()), "scan_complete")
        complete.setToolTip(_COMPLETE_TIP)
        complete.triggered.connect(lambda _checked=False: self.run_requested.emit(False))
        menu.addSeparator()
        now = "no cube range set" if self._range_cubes is None else "cubes {}-{}".format(*self._range_cubes)
        follow = give_icon(menu.addAction(f"{FOLLOW_TEXT} ({now})"), "range_follow_on" if self._follow_range else "range_follow")
        follow.setCheckable(True)
        follow.setChecked(self._follow_range)
        follow.setToolTip(_FOLLOW_TIP)
        follow.toggled.connect(self._on_follow_toggled)
        return menu

    def _on_follow_toggled(self, checked: bool) -> None:
        self.set_follow_range(checked)
        self.follow_range_toggled.emit(self._follow_range)

    def info_html(self) -> str:
        """The "i" icon's text while this tab is open: what the tab does, then what the last scan did."""
        return (
            "<b>Update</b><br>Click: read again only the cubes whose inputs changed and save the mean, spread and pixel counts of every ROI to "
            "this session's <i>analysis/scan.h5</i>; the Spectra and Sensorgram panels draw from it. Amber: something is out of date; dim "
            "(\"Up to date\"): every stored number is current. Right-click: <b>Complete scan</b> reads every cube again. While a scan runs the "
            "button is Stop (finished cubes stay saved). With ROIs selected, both cover the selected ROIs (with their linked references and "
            "the ROIs their edit put out of date); with none selected, all. Right-click tick <b>Follow the cube range</b>: both read only the cubes of the Range set above the "
            "sliders (the wavelength range is not used). Folder icon (when a scan file exists): open its folder."
            f"{('<br>' + html.escape(self.scope_line()).replace(chr(10), '<br>')) if self.scope_line() else ''}"
            f"{('<br>' + html.escape(self._pool_line)) if self._pool_line else ''}"
            "<br><br><b>Motion</b><br>How far the image moves against one reference cube, each frame compared at its own wavelength. Click: quick check (the "
            "wavelength on screen, every cube). Right-click: also the full check (every frame) and the results. The motion window shows the shift per cube, "
            "range and jitter per experiment step and the problems found (jumps, a single frame out, blurred); a click on one shows that frame. Results are saved in the session; nothing is corrected. "
            "While it runs the button is Stop."
            "<br><br><b>Signal map</b><br>Colour every ROI by how much it changed: the shift S − B of an evaluation pair (default), S/N, or one step's mean, "
            "each ROI or by group, in a colour scheme and range of your choice (gear). The numbers are the Sensorgram's lines as drawn (the ROI / Groups table's step numbers). "
            "Refresh (amber) calculates missing or out-of-date numbers; legend and hover values have their own switches; export saves the figure or the values."
            f"<br>{html.escape(self.signal_map.status_text())}"
            f"<br><br>{html.escape(self._status).replace(chr(10), '<br>')}"
        )

    def refresh_theme(self) -> None:
        self.live_toggle.refresh_theme()
        for button in (self.run_button, self.folder_button, self.motion_button):
            style_general_icon_button(button)
        self.signal_map.refresh_theme()
        self._icon_cache.clear()
        self._refresh_icons()
        for separator in self._separators:
            separator.setStyleSheet(f"color: {get_active_theme().control_border};")

    # -- internals ------------------------------------------------------------------------------------------------------------

    def _icon_button(self, tooltip: str = "", *, checkable: bool = False) -> QToolButton:
        button = QToolButton(self)
        button.setCheckable(checkable)
        button.setToolTip(tooltip)
        style_general_icon_button(button)
        button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        return button

    def _icon(self, name: str, color: str) -> QIcon:
        key = (name, color)
        icon = self._icon_cache.get(key)
        if icon is None:
            icon = self._icon_cache[key] = load_tabler_icon(name, color=color, size=_RENDER_SIZE, stroke_width=_STROKE_WIDTH)
        return icon

    def _sync_separators(self) -> None:
        # The separator before the folder group goes with it.
        if self._separators:
            self._separators[-1].setVisible(self._folder_group.isVisibleTo(self))

    def _motion_clicked(self) -> None:
        if self._motion_running:
            self.motion_stop_requested.emit()
        else:
            self.motion_requested.emit(QUICK)

    def motion_menu(self) -> QMenu:
        """The Motion button's right-click menu. While a check runs only the results can be looked at (the button itself is the Stop). Made new for each
        right-click; the caller deletes it."""
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        if not self._motion_running:
            quick = give_icon(menu.addAction(MOTION_QUICK_TEXT), "motion_quick")
            quick.triggered.connect(lambda _checked=False: self.motion_requested.emit(QUICK))
            full = give_icon(menu.addAction(MOTION_FULL_TEXT), "motion_full")
            full.triggered.connect(lambda _checked=False: self.motion_requested.emit(FULL))
            menu.addSeparator()
        show = give_icon(menu.addAction(MOTION_SHOW_TEXT), "motion_show")
        show.triggered.connect(lambda _checked=False: self.motion_show_requested.emit())
        return menu

    def _show_motion_menu(self, pos: QPoint) -> None:
        menu = self.motion_menu()
        menu.exec(self.motion_button.mapToGlobal(pos))
        menu.deleteLater()

    def _clicked(self) -> None:
        if self._running:  # while a scan runs the button is Stop
            self.stop_requested.emit()
            return
        self.run_requested.emit(True)

    def _show_menu(self, pos: QPoint) -> None:
        menu = self.context_menu()
        if menu is None:
            return
        menu.exec(self.run_button.mapToGlobal(pos))
        menu.deleteLater()

    def _state_line(self) -> str:
        if self._out_of_date is None:
            return ""
        limited, selected = self._limit_cubes() is not None, self._selected > 0
        of = (" for the selected ROIs" if selected else "") + (" in the range" if limited else "")
        rest = f" {self._outside} cube{'s' if self._outside != 1 else ''} outside the range out of date." if limited and self._outside else ""
        if selected and self._others:
            rest += f" {self._others} more cube{'s' if self._others != 1 else ''} out of date for other ROIs only."
        if self._out_of_date == 0:
            return (f"Up to date{of}." if of else "Up to date: every stored number is current.") + rest
        return f"{self._out_of_date} cube{'s' if self._out_of_date != 1 else ''} out of date{of}." + rest

    def _refresh_icons(self, *_args: object) -> None:
        theme = get_active_theme()
        if self._running:
            self.run_button.setIcon(self._icon("player-stop", _STOP_COLOR))
            self.run_button.setToolTip(_STOP_TIP)
            self._run_caption.setText("Stop")
        else:
            current = self._out_of_date == 0
            self.run_button.setIcon(self._icon("refresh", theme.text_dim if current else _WORK_COLOR))
            self._run_caption.setText("Up to date" if current else "Update")
            lines = [_UPDATE_TIP, self.scope_line(), self._state_line(), self._status]
            self.run_button.setToolTip("\n\n".join(line for line in lines if line))
        self.folder_button.setIcon(self._icon("folder-open", theme.text_dim))
        if self._motion_running:
            self.motion_button.setIcon(self._icon("player-stop", _STOP_COLOR))
            self.motion_button.setToolTip(_MOTION_STOP_TIP)
            self._motion_caption.setText("Stop")
        else:
            self.motion_button.setIcon(self._icon("arrows-move", _MOTION_COLOR))
            self.motion_button.setToolTip(_MOTION_TIP)
            self._motion_caption.setText("Motion")
        self._sync_separators()
