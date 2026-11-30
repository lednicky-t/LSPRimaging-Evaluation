"""The first two entries of the Help menu: Getting started, Keyboard shortcuts (2026-11-30).

Moved here from `app_rewrite.py` (Keyboard shortcuts, written 2026-10-30; the file was at its size budget) so the Help entries that open a
window have one home. The rest of the Help menu is wired where it was: Log Console / Open Log Folder (`app_rewrite._wire_log_console`) and About
(`app_rewrite._wire_about`, the last entry).
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QMainWindow

from ..shortcuts import bind_action
from .getting_started_dialog import GettingStartedDialog
from .menu_icons import give_persistent_icon
from .shortcuts_dialog import ShortcutsDialog
from .ui_state import UiStateStore


def _help_menu(window: QMainWindow):
    return next((action.menu() for action in window.menuBar().actions() if action.text() == "&Help"), None)


def wire_help_menu(window: QMainWindow, ui_state: UiStateStore) -> None:
    """Add Help -> Getting started and Help -> Keyboard shortcuts (in that order). Call it before the Log Console is wired so they are
    the first entries of the menu."""
    if _help_menu(window) is None:
        return
    _wire_getting_started(window)
    _wire_shortcuts_dialog(window, ui_state)


def _wire_getting_started(window: QMainWindow) -> QAction | None:
    """Help -> Getting started: one non-modal window, kept and brought to the front again (it keeps the step the user was reading)."""
    help_menu = _help_menu(window)
    if help_menu is None:
        return None
    holder: dict[str, GettingStartedDialog] = {}
    action = give_persistent_icon(help_menu.addAction("Getting started"), "getting_started")
    action.setToolTip("Step by step from opening a dataset to a result, and where to find each thing.")

    def show() -> None:
        dialog = holder.get("dialog")
        if dialog is None:
            dialog = holder["dialog"] = GettingStartedDialog(window)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    action.triggered.connect(show)
    return action


def _wire_shortcuts_dialog(window: QMainWindow, ui_state: UiStateStore) -> QAction | None:
    """Help -> Keyboard shortcuts (F1; 2026-10-30, `docs/keyboard_shortcut_registry_design_2026-10-30.md`). One non-modal dialog, kept
    and reused: F1 (or the menu entry) while it is open closes it, otherwise it opens with an empty search."""
    help_menu = _help_menu(window)
    if help_menu is None:
        return None
    holder: dict[str, ShortcutsDialog] = {}
    action = give_persistent_icon(help_menu.addAction("Keyboard shortcuts"), "shortcuts")
    action.setToolTip("Every keyboard shortcut and mouse gesture of the app.")
    bind_action(action, "help.shortcuts", context=Qt.ShortcutContext.ApplicationShortcut)

    def toggle() -> None:
        dialog = holder.get("dialog")
        if dialog is None:
            dialog = holder["dialog"] = ShortcutsDialog(ui_state, window)
        if dialog.isVisible():
            dialog.close()
            return
        dialog.reset_search()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    action.triggered.connect(toggle)
    return action
