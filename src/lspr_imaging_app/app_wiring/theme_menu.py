"""View -> Theme: Dark / Bright (moved from `app_rewrite.py` on 2026-12-17, `docs/app_rewrite_audit_2026-12-17.md`)."""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QActionGroup
from PyQt6.QtWidgets import QApplication, QMainWindow, QMenu, QWidget

from lspr_ui import set_active_theme

from ..gui.app_theme import LSPRI_BRIGHT_THEME, LSPRI_DARK_THEME, apply_app_theme
from ..gui.windows_titlebar import apply_windows_titlebar_color
from ..panels.dataset_info_bar import DatasetInfoBar
from ..panels.dock_container import PanelContainer
from ..panels.menu_icons import give_persistent_icon, refresh_menu_icons


def themed_parts(window: QMainWindow) -> list[QWidget]:
    """What a live theme switch calls ``refresh_theme()`` on: every dock (its title bar) and the panel inside it, and every window
    whose parent is the main window (the floating S_bulk / LbL / column plots, the Data checks and Position windows, the Dataset
    Manager). Each once, panels before their dock.

    Found, not listed by type (2026-12-17): the list by type missed the Histogram, which kept the old theme until a restart. A new panel
    or window is reached as soon as it is docked or parented to the main window and has a ``refresh_theme()`` without arguments. Only
    direct children are taken as windows: pop-up pickers inside the panels are windows too, but their ``refresh_theme(theme)`` is
    called by the panel that owns them."""
    found: list[QWidget] = []
    seen: set[int] = set()

    def add(widget: QWidget | None) -> None:
        if widget is not None and id(widget) not in seen and callable(getattr(widget, "refresh_theme", None)):
            seen.add(id(widget))
            found.append(widget)

    for dock in window.findChildren(PanelContainer):
        add(dock.content)
        add(dock)
    for child in window.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
        if child.isWindow():
            add(child)
    return found


def wire_theme_menu(
    view_menu: QMenu,
    window: QMainWindow,
    *,
    initial_theme: str = "dark",
    on_theme_changed: Callable[[str], None] | None = None,
) -> None:
    """View -> Theme: Dark / Bright, exclusive-checkable (design doc §6).

    **Persisted since 2026-09-26** via `storage/app_settings.py`: the caller applies `initial_theme` (a plain "dark"/"bright" string,
    matching `AppSettings.theme`) *before* this function runs (`build_main_window` calls `set_active_theme`/`apply_app_theme` at the
    very top, before any panel reads `get_active_theme()`); this function only makes the menu's checked action match that, and reports
    every later change through `on_theme_changed` so the caller can write it out. A live switch touches, in this order:

    1. The QApplication-level palette/QSS (``apply_app_theme``): every standard Qt widget.
    2. The menu icons, drawn in the theme's text colour (`panels/menu_icons.py`).
    3. Every panel and its dock, and every window of the main window (`themed_parts`): their title bars and pyqtgraph canvases have
       styles set at construction, which QSS does not reach.
    4. The dataset line in the menu bar, and the Windows title bar.
    """
    view_menu.addSeparator()
    theme_menu = give_persistent_icon(view_menu.addMenu("Theme"), "theme")
    group = QActionGroup(window)
    group.setExclusive(True)

    dark_action = give_persistent_icon(theme_menu.addAction("Dark"), "theme_dark")
    dark_action.setCheckable(True)
    dark_action.setChecked(initial_theme != "bright")
    group.addAction(dark_action)

    bright_action = give_persistent_icon(theme_menu.addAction("Bright"), "theme_bright")
    bright_action.setCheckable(True)
    bright_action.setChecked(initial_theme == "bright")
    group.addAction(bright_action)

    def switch_theme(theme, name: str) -> None:
        set_active_theme(theme)
        app = QApplication.instance()
        if app is not None:
            apply_app_theme(app, theme)
        refresh_menu_icons()
        for part in themed_parts(window):
            part.refresh_theme()
        for info_bar in window.findChildren(DatasetInfoBar):
            info_bar.refresh()
        apply_windows_titlebar_color(window, theme)
        if on_theme_changed is not None:
            on_theme_changed(name)

    dark_action.triggered.connect(lambda checked: switch_theme(LSPRI_DARK_THEME, "dark") if checked else None)
    bright_action.triggered.connect(lambda checked: switch_theme(LSPRI_BRIGHT_THEME, "bright") if checked else None)
