"""The main window's panel docks: the default arrangement, the ROI / Groups title switch, and the saved window layout put back at
launch."""

from __future__ import annotations

import base64
import logging

from PyQt6.QtCore import QByteArray, Qt
from PyQt6.QtWidgets import QMainWindow

from ..panels.dock_container import PanelContainer, TitleChoice
from ..panels.help_content import help_for
from ..panels.histogram import HistogramPanel
from ..panels.image import ImagePanel
from ..panels.panel_visibility import ensure_floating_panels_on_screen
from ..panels.roi_table import RoiTablePanel
from ..panels.sensorgram import SensorgramPanel
from ..panels.sensorgram.scan_file_header import ScanFileHeader
from ..panels.spectra import SpectraPanel
from ..storage.app_settings import AppSettings

logger = logging.getLogger(__name__)

# Bump this whenever a change reshapes the dock area *topology* - which
# splitDockWidget/addDockWidget calls build the tree, not just panel
# content (found the hard way: reordering the Spectra/Image/
# ROI-table split calls to fix a resize bug - see the comments around
# those calls below - silently corrupted every existing saved layout.
# QMainWindow.restoreState() maps a saved blob's per-node sizes onto the
# *current* tree by position, not by identity; a differently-shaped tree
# still "restores successfully" (returns True) but applies old sizes to
# the wrong nodes - reproduced headlessly: one panel getting squeezed to
# ~49px, doing effectively nothing, next to another ballooning to fill
# the rest, which looks exactly like a stuck/unresizable dock, not like
# what it actually is (a stale blob). Passing an explicit, mismatched
# version to both saveState()/restoreState() makes Qt reject an
# incompatible old blob outright (restoreState returns False, nothing is
# applied) instead of silently mis-applying it - falls back to this
# function's own fresh layout instead of a corrupted one.
# Bumped to 2: tabifyDockWidget(spectra_dock, sensorgram_dock)
# replaced with a plain splitDockWidget - a saved blob from before this
# change still had Spectra/Sensorgram tabified, and restoreState() was
# reapplying that tabbed grouping on every launch regardless of what this
# function's own layout calls built, which is exactly the silent-stale-blob
# failure mode this version guard exists to catch.
# Bumped to 3: dragging one panel onto another to merge them
# into a tab group was manually done at least once (Histogram onto Image)
# before `window.setDockOptions(...)` below dropped AllowTabbedDocks and
# removed that drop target - that manual tab group got saved under version
# 2 and kept being treated as a valid, current-version blob on every
# relaunch, restoring the same unwanted tab group even after the drop
# target that created it was gone. This is the same silent-stale-blob
# pattern as the version-2 bump above, just triggered by an interactive
# drag instead of a code change - restoreState() reconstructs whatever
# topology a saved blob describes (including tab groups) regardless of
# what setDockOptions currently allows *creating* interactively.
# Bumped to 4: Workflow moved from its own LeftDockWidgetArea into
# the shared split tree (see `build_dock_layout`). A version-3 blob puts it in
# the left area; restoring that onto the new tree is exactly the silent
# mis-mapping described above, so it is rejected instead. Cost, once: a window
# layout and any custom layout presets saved before this are dropped (the
# default layout is built, and a preset falls back to showing/hiding panels).
# Bumped to 5: the Workflow dock was removed (its actions are in the File
# menu, its displays in File -> Dataset Manager). A version-4 blob still holds a column
# for it; same one-time cost as above.
DOCK_LAYOUT_STATE_VERSION = 5


def wire_roi_table_title(dock: PanelContainer, panel: RoiTablePanel) -> None:
    """Make the "ROI / Groups" dock title the switch of the table's Groups-only view: "Groups" highlighted = Groups-only
    (double-click it); "ROI" = every ROI (click it).

    The title must **start from the panel's real state**. The panel restores its saved Groups-only view before the dock exists, so a
    title that started on "ROI" while the table was locked would ignore a click on "ROI" (already the current word) and a double
    click on "Groups" would change nothing (the table is already in that view): the user was stuck."""
    dock.set_title_choices(
        (
            TitleChoice("ROI", "Show the ROIs of every group (leaves the Groups-only view)."),
            TitleChoice("Groups", "Groups-only view, every group stays collapsed."),
        ),
        current=1 if panel.group_only() else 0,
    )
    dock.title_choice_picked.connect(lambda index: panel.set_group_only(index == 1))
    panel.group_only_changed.connect(lambda on: dock.set_title_current(1 if on else 0))


def scan_file_header_of(docks: dict[str, PanelContainer]) -> ScanFileHeader:
    """The scan-file path and size in the Sensorgram dock's title row (put there by `build_dock_layout`)."""
    header = docks["Sensorgram"].title_widget()
    if not isinstance(header, ScanFileHeader):
        raise TypeError("The Sensorgram dock has no scan-file header in its title row.")
    return header


def build_dock_layout(
    window: QMainWindow,
    image_panel: ImagePanel,
    histogram_panel: HistogramPanel,
    roi_table_panel: RoiTablePanel,
    spectra_panel: SpectraPanel,
    sensorgram_panel: SensorgramPanel,
) -> dict[str, PanelContainer]:
    """Dock-wrap every panel and build the default arrangement. Returns the
    docks by their panel name (the order is the View menu's order and its
    Ctrl+1..5 order).

    Each panel is dock-wrapped via the shared PanelContainer (undock/float/
    maximize/close - see panels/dock_container.py), matching how the stable
    app already docks every panel. This default arrangement is just a
    starting point, not a preset: named, user-editable presets (design doc
    §5) are applied on top of it.
    (There is no Workflow dock any more: its
    actions are in the File menu, its displays in File -> Dataset Manager.)"""
    image_dock = PanelContainer("Image", image_panel, window, help_text=help_for("Image"))
    histogram_dock = PanelContainer("Histogram", histogram_panel, window, help_text=help_for("Histogram"))
    roi_table_dock = PanelContainer("ROI / Groups", roi_table_panel, window, help_text=help_for("ROI / Groups"))
    wire_roi_table_title(roi_table_dock, roi_table_panel)
    # The counts (ROIs, groups, selected) and the panel's notices are fields of the dock's title bar, like the Image panel's frame
    # status (the row under the table is gone). Seeded once: the panel built its first fields before
    # this connection existed.
    roi_table_panel.title_columns_changed.connect(roi_table_dock.set_subtitle_columns)
    roi_table_dock.set_subtitle_columns(roi_table_panel.title_columns())
    spectra_dock = PanelContainer("Spectra", spectra_panel, window, help_text=help_for("Spectra"))
    sensorgram_dock = PanelContainer("Sensorgram", sensorgram_panel, window, help_text=help_for("Sensorgram"))
    # The scan file the plot is drawn from (path and size) in the title row; filled by app_wiring/analysis_scan.py.
    sensorgram_dock.set_title_widget(ScanFileHeader(sensorgram_dock))

    # The frame status ("Cube X", "550 nm", time, comment) shown in the Image
    # dock's own title bar rather than in a
    # row under the canvas - see `ImagePanel.frame_status_changed`'s docstring
    # for why render errors are deliberately not routed here too. Shown
    # as left-aligned fields at fixed places (`frame_columns_changed`
    # -> `set_subtitle_columns`), so a role word or a comment appearing never
    # shifts the others. Seeded once explicitly: `image_panel` already emitted
    # its initial "No dataset loaded." during its own construction, before
    # this connection existed to hear it.
    image_panel.frame_columns_changed.connect(image_dock.set_subtitle_columns)
    image_dock.set_subtitle_columns(image_panel.frame_columns())

    # Every panel lives in ONE nested split tree inside RightDockWidgetArea:
    # inside the tree, a window resize is shared out among the
    # panels, `resizeDocks` is exact, and every separator drags. A panel that
    # owned an area of its own got 100% of any extra window width (measured
    # with the old Workflow dock: a 1900 px window gave it 798 px).
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, image_dock)
    # Split order matters here, found debugging a "can't resize
    # the docks' height" report: this establishes the top-row/Spectra
    # split *before* subdividing the top row into columns, not after.
    #
    # The earlier version called `addDockWidget(Bottom, spectra_dock)`
    # instead of a split, which looked equivalent (Spectra still ended up
    # spanning the full width, visually) but isn't: it put Spectra in a
    # *separate* outer Qt dock area (Bottom) from the nested split tree
    # Image/Histogram/ROI table live in (built entirely from
    # `splitDockWidget` calls anchored on image_dock). Confirmed headlessly
    # (precise simulated mouse drags, not just reading the code) that a
    # QMainWindowLayout separator sitting *between* two different outer
    # areas - one of which contains further nested splits - resizes only
    # one direction reliably: dragging to shrink the top row worked, but
    # dragging to grow it (shrink Spectra) silently did nothing, even
    # though Spectra had hundreds of spare pixels to give up.
    #
    # Splitting Spectra off image_dock instead makes it part of the same
    # nested tree, which resizes correctly in both directions - *and*,
    # done in this order (before roi_table_dock/histogram_dock split image_
    # dock further), Spectra still ends up a sibling of the whole top-row
    # group rather than nested inside just one of its columns, so it still
    # spans the full width below Image *and* ROI table, not just below
    # Image. Reordering the two splits below (roi_table_dock/histogram_dock
    # first, this split after) reproduces the full-width look but brings
    # back the one-directional resize bug - both properties depend on this
    # exact order, confirmed by testing each ordering directly.
    window.splitDockWidget(image_dock, spectra_dock, Qt.Orientation.Vertical)
    window.splitDockWidget(image_dock, roi_table_dock, Qt.Orientation.Horizontal)
    window.splitDockWidget(image_dock, histogram_dock, Qt.Orientation.Vertical)
    # Spectra and Sensorgram are not tabified here: Qt's own
    # tabify mechanism draws the tab strip as a separate native QTabBar row
    # sitting *above* each dock's own PanelContainer title bar, so a
    # tabified pair always showed two stacked header rows (the native tab
    # strip, then whichever panel's own title bar/buttons) - not fixable by
    # styling alone, since Qt has no public way to put buttons inside its
    # own tab strip. A plain vertical split keeps both panels permanently
    # visible instead, each with its own single-row header exactly like
    # every other panel here, at the cost of splitting height between them
    # rather than only showing one at a time (maintainer's explicit choice
    # over rebuilding this as one merged panel with a custom tab strip).
    window.splitDockWidget(spectra_dock, sensorgram_dock, Qt.Orientation.Vertical)

    # Order here fixes each panel's place in the View menu and its Ctrl+1..5
    # shortcut (ROI / Groups sits right under
    # Histogram).
    return {
        "Image": image_dock,
        "Histogram": histogram_dock,
        "ROI / Groups": roi_table_dock,
        "Spectra": spectra_dock,
        "Sensorgram": sensorgram_dock,
    }


def restore_window_state(
    window: QMainWindow,
    settings: AppSettings,
    panel_docks: dict[str, PanelContainer],
    layout_preset_manager,
) -> None:
    """Put back the custom layout presets, the window's size and place, and the panels' arrangement saved at the last quit. A saved
    arrangement from before the last `DOCK_LAYOUT_STATE_VERSION` bump is refused by Qt (the default arrangement stays) and logged, so a
    layout that "reset itself" after an update can be explained."""
    if settings.layout_presets:
        layout_preset_manager.load_custom_blobs({
            name: QByteArray(base64.b64decode(blob))
            for name, blob in settings.layout_presets.items()
        })
    if settings.main_window_geometry:
        try:
            window.restoreGeometry(QByteArray(base64.b64decode(settings.main_window_geometry)))
        except Exception:
            logger.exception("Could not restore the saved window geometry")
    if settings.main_window_state:
        try:
            restored = window.restoreState(
                QByteArray(base64.b64decode(settings.main_window_state)), DOCK_LAYOUT_STATE_VERSION
            )
            if not restored:
                logger.info("The saved panel layout is from an older layout version (now %d); the default layout is used", DOCK_LAYOUT_STATE_VERSION)
        except Exception:
            logger.exception("Could not restore the saved window layout")
    # Must run after restoreState() (which is what applies a floating
    # panel's saved geometry) - a panel left floating on a monitor that's
    # since been unplugged/reordered would otherwise reopen off-screen and
    # be unreachable, the second half of the "undocked and now I can't see
    # it" report this module fixes (panels/panel_visibility.py).
    ensure_floating_panels_on_screen(panel_docks, window)
