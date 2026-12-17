"""Edit -> Preferences... (moved from `app_rewrite.py` on 2026-12-17, `docs/app_rewrite_audit_2026-12-17.md`)."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction, QGuiApplication
from PyQt6.QtWidgets import QMainWindow, QMenu, QMessageBox

from lspr_core.perf import get_runtime

from ..applog import log_event
from ..display_options import RESOLUTION_FULL, ResolutionSizes, format_size, monitor_pixels, resolution_sizes, running_resolution
from ..panels.image import ImagePanel
from ..panels.image.overlay_cache import environment_budget_mb
from ..panels.menu_icons import give_persistent_icon
from ..panels.preferences_dialog import Preferences, PreferencesDialog
from ..panels.ui_state import UiStateStore
from ..perf_setup import saved_count as perf_saved_count
from ..perf_setup import status_text as perf_status_text
from ..perf_setup import write_perf_preferences
from ..shortcuts import bind_action
from ..storage.app_settings import SettingsWriter
from ..storage.ui_state_keys import DISPLAY_RESOLUTION, RI_AGE_WARNING_DAYS, RI_WAVELENGTH_NM, read

logger = logging.getLogger(__name__)


def screen_resolution_sizes(window: QMainWindow) -> ResolutionSizes | None:
    """The real and the reduced pixel size of the screen the window is on (Preferences -> Screen resolution), or None when not known.

    The reduced size is Qt's size of the screen; the real one comes from Windows (a 96-dpi run cannot get it from Qt). Windows only.
    """
    screen = window.screen()
    if screen is None:
        return None
    geometry = screen.geometry()
    real = monitor_pixels(int(window.winId())) if QGuiApplication.platformName() == "windows" else None  # winId is no HWND on other platforms
    return resolution_sizes(
        (geometry.width(), geometry.height()), running_resolution(), screen.devicePixelRatio(), real
    )


def wire_preferences(
    edit_menu: QMenu,
    window: QMainWindow,
    image_panel: ImagePanel,
    writer: SettingsWriter,
    ui_state: UiStateStore,
    apply_ri_settings: Callable[[float, int], None] = lambda _wavelength_nm, _age_days: None,
) -> QAction:
    """Edit -> Preferences... (Ctrl+, anywhere in the app): the app-wide settings that belong to no panel
    (`panels/preferences_dialog.py`; replaced the Options menu on 2026-10-19).

    - The dialog is shown with `open()` (window-modal, does not block the event loop) and applies nothing until OK. OK
      applies only what changed, through the setters the Options menu used: `AppSettings` via the writer (reopen last
      dataset; the "arrange panels when the Workflow stage changes" toggle went with the Workflow panel, 2026-11-11) and
      `ImagePanel.set_overlay_cache_mb` (applied at once, saved with the other UI state). The parallel-work choices
      (2026-10-22) go to the `lspr_core.perf` runtime, which the next export or scan reads, and into the UI-state store.
    - A second press of Ctrl+, while the dialog is open just brings it forward."""
    edit_menu.addSeparator()
    action = give_persistent_icon(edit_menu.addAction("Preferences..."), "settings")
    bind_action(action, "edit.preferences", context=Qt.ShortcutContext.ApplicationShortcut)

    def current() -> Preferences:
        return Preferences(
            reopen_last_dataset=bool(writer.settings.auto_reopen_last_dataset),
            ri_wavelength_nm=float(read(ui_state, RI_WAVELENGTH_NM)),
            ri_age_warning_days=int(read(ui_state, RI_AGE_WARNING_DAYS)),
            overlay_cache_mb=image_panel.overlay_cache_mb,
            gpu_drawing=image_panel.gpu_drawing,
            screen_resolution=str(read(ui_state, DISPLAY_RESOLUTION)),  # the saved choice (applied at the next start)
            perf=get_runtime().preferences,
        )

    def apply(old: Preferences, new: Preferences) -> None:
        changed: list[str] = []
        if new.reopen_last_dataset != old.reopen_last_dataset:
            writer.persist(auto_reopen_last_dataset=new.reopen_last_dataset)
            changed.append("reopen_last_dataset")
        if (new.ri_wavelength_nm, new.ri_age_warning_days) != (old.ri_wavelength_nm, old.ri_age_warning_days):
            ui_state.set(RI_WAVELENGTH_NM.key, float(new.ri_wavelength_nm))
            ui_state.set(RI_AGE_WARNING_DAYS.key, int(new.ri_age_warning_days))
            apply_ri_settings(new.ri_wavelength_nm, new.ri_age_warning_days)
            changed.append("refractive_index")
        if new.overlay_cache_mb != old.overlay_cache_mb:
            image_panel.set_overlay_cache_mb(new.overlay_cache_mb)
            changed.append("overlay_cache_mb")
        restart_reasons: list[str] = []  # what only a new start completes: one box for all of them
        if new.gpu_drawing != old.gpu_drawing:
            image_panel.set_gpu_drawing(new.gpu_drawing)  # stays off (WARNING in the log) where OpenGL is not available
            changed.append("gpu_drawing")
            if not new.gpu_drawing:  # switching on works at once; off leaves the window an OpenGL window until the app starts again
                restart_reasons.append(
                    "Drawing the image with the processor is complete only after the app starts again "
                    "(until then the window still goes through the graphics card)."
                )
        if new.screen_resolution != old.screen_resolution:
            ui_state.set(DISPLAY_RESOLUTION.key, new.screen_resolution)  # read before the next start's QApplication (display_options.py)
            changed.append("screen_resolution")
            if new.screen_resolution != running_resolution():  # a choice that goes back to what this run already has needs no restart
                sizes = screen_resolution_sizes(window)
                size_text = ""
                if sizes is not None:
                    size_text = f" ({format_size(sizes.full if new.screen_resolution == RESOLUTION_FULL else sizes.reduced)})"
                restart_reasons.append(f"The new screen resolution{size_text} is used the next time the app starts.")
        if new.perf != old.perf:
            get_runtime().set_preferences(new.perf)  # takes effect for the next export or scan; a running one keeps its own
            changed.extend(f"perf_{name}" for name in write_perf_preferences(ui_state, new.perf))
        if changed:
            log_event(logger, "app.preferences_changed", logging.INFO, changed=",".join(changed))
        if restart_reasons:
            ask_restart(restart_reasons)

    def ask_restart(reasons: list[str]) -> None:
        """Some choices are only complete after a new start (the screen resolution is fixed when the program starts, `display_options.py`;
        switching the graphics card off leaves an OpenGL window, `gpu_view.py`): say which, and offer to close the app now.

        Not a relaunch: the Suite launcher starts the app as a process it tracks (output, "already running", crash report), and a copy started
        by the app itself would escape that. The person starts the app again as usual. Shown with `open()` (does not block the event loop).
        """
        text = "\n".join(reasons) + "\n\nClose the app now, then start it again?"
        box = QMessageBox(QMessageBox.Icon.Question, "Restart needed", text, QMessageBox.StandardButton.NoButton, window)
        close_button = box.addButton("Close the app now", QMessageBox.ButtonRole.AcceptRole)
        later_button = box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(later_button)  # closing the app is the one choice that must be made on purpose
        box.setEscapeButton(later_button)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        close_button.clicked.connect(lambda: QTimer.singleShot(0, lambda: window.close()))  # after the box is gone; the normal close path
        box.open()

    def forget_saved_counts() -> None:
        removed = get_runtime().forget_learned()
        log_event(logger, "app.perf_saved_counts_forgotten", logging.INFO, removed=removed)

    def open_dialog() -> None:
        shown = window.findChild(PreferencesDialog)
        if shown is not None and shown.isVisible():
            shown.raise_()
            shown.activateWindow()
            return
        old = current()
        dialog = PreferencesDialog(
            old,
            overlay_cache_status=image_panel.overlay_cache_status(),
            cache_set_by_environment=environment_budget_mb() is not None,
            perf_status=perf_status_text(),
            core_count=get_runtime().last_system().logical_cores,
            perf_saved_count=perf_saved_count(),
            running_resolution=running_resolution(),
            resolution_sizes=screen_resolution_sizes(window),
            resolution_available=sys.platform == "win32",
            parent=window,
        )
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.accepted.connect(lambda: apply(old, dialog.values()))
        dialog.accepted.connect(lambda: forget_saved_counts() if dialog.forget_saved_requested else None)
        dialog.open()

    action.triggered.connect(open_dialog)
    return action
