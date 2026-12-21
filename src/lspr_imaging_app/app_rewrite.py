"""Entry point and wiring of the app (``lspri-evaluation`` console script,
``src/main.py``).

CLAUDE.md says what is built, and ``docs/rewrite_architecture_sketch_2026-09.md``
describes the structure. This file creates the modules (:mod:`lspr_imaging_app.dataset`, ``image_tools``,
``roi``, ``analysis``, ``selection``, ``plan``, ``storage``), creates the
panels, and connects them with signals: ``build_main_window`` is the one place
where that happens. Session restore, autosave, the panel layout and the
remembered UI state are all wired from here. ``main`` adds logging and the
QApplication; ``src/main.py`` (used by ``run.py`` and the Suite launcher) creates the
QApplication and the launch screen first, so the screen is up while this module is
imported. The console script calls ``main`` directly, without the launch screen.
"""

from __future__ import annotations

import base64
import logging
import sys

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from PyQt6.QtCore import Qt, QPoint, QTimer, QUrl
from PyQt6.QtGui import QAction, QDesktopServices, QPixmapCache
from PyQt6.QtWidgets import QApplication, QDockWidget, QMainWindow, QMenu, QMessageBox, QStatusBar

from lspr_core import ACKNOWLEDGEMENT_REQUEST, DISCLAIMER_POINTS, LICENSE_NAME, NOTICE_URL, citation_text
from lspr_ui import APP_ID_LSPRI_EVALUATION, app_icon, set_active_theme, set_windows_app_user_model_id, show_about_dialog

from .analysis import AnalysisSettingsModule
from .app_wiring.hidden_rois import connect_hidden_roi_resolver
from .app_wiring.dock_layout import DOCK_LAYOUT_STATE_VERSION, build_dock_layout, restore_window_state
from .app_wiring.preferences import wire_preferences
from .app_wiring.session import SessionParts, SessionWiring, build_session_autosave, cached_frame_naming, capture_session, carried_parts, wire_session_coordinator
from .app_wiring.theme_menu import wire_theme_menu
from .analysis.frame_cache_warmer import FrameCacheWarmer
from .analysis.scan_jobs import FrameTableCache, ScanSource, source_from_modules
from .analysis.live_state import AnalysisLiveModule
from .analysis.scan_check_process import CheckProcess
from .analysis.scan_results import ScanResultsModule
from .selection.sensorgram_axis import SensorgramAxis
from .selection.data_checks_module import DataChecksModule
from .selection.position_check_module import PositionCheckModule
from .selection.signal_map_module import SignalMapModule
from .selection.step_table_module import StepTableModule
from .analysis.trace_store import TraceStore
from .analysis.signal_map import TABLE_SHOW_OP, legend_decimals
from .storage.session_index import session_dir_for
from .analysis.scan_file_line import ScanFileLine
from .analysis.scan_store import FILE_NAME as SCAN_FILE_NAME
from .analysis.scan_pool import MODE_PERFORMANCE
from .analysis.scan_scope import RoiScope, roi_scope
from .analysis.scan_task import TASK_ID as ANALYSIS_SCAN_TASK_ID, ScanTask
from .applog import LogSystem, RingBufferHandler, configure_logging, log_event
from .position_effect_wiring import build_position_effect
from .launch_wiring import hide_windows_when_quitting, start_gui_stall_watchdog, wire_file_stats_after_startup
from .panels.image_first import ImageFirst
from .quit_timing import QuitClock
from .applog import current as current_log_system
from .dataset import DatasetModule
from .gc_freeze import LongLivedObjects
from .gil_tuning import apply_switch_interval
from .display_options import apply_saved_resolution
from .opengl_surface import configure_opengl_surface
from .gui.app_theme import LSPRI_BRIGHT_THEME, LSPRI_DARK_THEME, apply_app_theme
from .gui.windows_titlebar import apply_windows_titlebar_color
from .image_tools.mask.frame_order import follow_dataset as follow_frame_order
from .image_tools.mask_scope import MaskScope
from .image_tools.chromatic_auto_task import TASK_ID as CHROMATIC_TASK_ID, ChromaticAutoDetect
from .image_tools.corrections.module import CorrectionsModule
from .image_tools.mask.mask_pointers import MaskPointersModule
from .selection.experiment_plan_module import ExperimentPlanModule
from .selection.plot_axes_module import PlotAxesModule
from .selection.plot_line_order_module import PlotLineOrderModule
from .selection.spectral_correction_module import SpectralCorrectionModule
from .image_tools.mask_auto_task import TASK_ID as AUTO_MASK_TASK_ID
from .image_tools.mask_export_task import TASK_ID as MASK_EXPORT_TASK_ID
from .panels.feature_map_task import TASK_ID as FEATURE_MAP_TASK_ID
from .dataset.module import EXPORT_TASK_ID as ZARR_EXPORT_TASK_ID, LOAD_TASK_ID as DATASET_LOAD_TASK_ID
from .image_tools.mask_scan_task import TASK_ID as SCAN_TASK_ID, TransientScanTask
from .panels.image.auto_transforms import TASK_ID as AUTO_ROTATE_TASK_ID
from .panels.image.chromatic_tab import ChromaticUiValues
from .image_tools import (
    ActiveToolModule,
    BackgroundModule,
    ChromaticModule,
    GeometryModule,
    MaskModule,
    MaskScopeModule,
)
from .panels.dataset_info_bar import attach_to_menu_bar
from .panels.dock_container import PanelContainer
from .panels.histogram import HistogramPanel
from .panels.log import LogPanel
from .panels.image import ImagePanel
from .panels.image.movable_decoration import Anchor
from .panels.plot_export_button import ExportData, PlotExportButton
from .analysis.signal_map import signal_map_table
from .panels.image.overlay_style import OverlayStyle
from .panels.layout_presets import wire_view_menu
from .panels.menu_icons import give_persistent_icon
from .panels.panel_visibility import ensure_floating_panels_on_screen, wire_panel_visibility_menu
from .panels.help_menu import wire_help_menu
from .perf_setup import apply_saved_preferences as apply_saved_perf_preferences
from .perf_setup import install_runtime as install_perf_runtime
from .panels.roi_table import RoiTablePanel
from .panels.roi_table.column_plot_link import wire_column_plot
from .panels.check_report_window import CheckReportWindow
from .panels.image.analysis_tab import AnalysisTab
from .panels.image.position_group import PositionGroup
from .panels.image.position_presenter import PositionPresenter
from .panels.position_window import PositionWindow
from .panels.sensorgram.checks_presenter import ChecksPresenter
from .panels.sensorgram import SensorgramPanel
from .panels.session_prompts import SessionPrompts
from .panels.sensorgram.floating_plots import wire_bulk_plot, wire_lbl_plot
from .panels.roi_table.panel import TASK_ID as ROI_TABLE_TASK_ID
from .panels.sensorgram.panel import TASK_ID as SENSORGRAM_TASK_ID
from .panels.spectra import SpectraPanel
from .panels.spectra.panel import TASK_ID as SPECTRA_TASK_ID
from .launch import LaunchSplash, StageClock
from .panels.task_indicator import TaskIndicator
from .startup_tracker import STARTUP_TASK_ID, StartupStep, StartupTracker
from .panels.ui_state import UiStateStore
from .panels.dataset_manager import DatasetManagerDialog
from .panels.file_menu import FileMenu
from .panels.package_actions import PackageActions
from .dataset.package_task import TASK_ID as PACKAGE_TASK_ID
from .roi import RoiToolbox
from .roi_geometry_sync import RoiGeometrySync
from .selection import (
    AreaSelectionModule,
    CubeDisplayModule,
    HighlightRangeModule,
    ReferenceFrameModule,
    SelectionModule,
)
from .selection.frame_roles_module import FrameRolesModule
from .selection.frame_range import in_bounds
from .selection.reference_auto_task import TASK_ID as REFERENCE_TASK_ID, ReferenceAutoFind
from .storage.app_settings import AppSettings, SettingsWriter, load_app_settings, save_app_settings
from .storage.ui_state_keys import (
    CHECKS_WINDOW_NUMBERS,
    CHECKS_WINDOW_SIZE,
    POSITION_EVERY,
    POSITION_GRID,
    POSITION_SECONDS_PER_FRAME,
    POSITION_WINDOW_SIZE,
    POSITION_WINDOW_VIEW,
    SCAN_FOLLOW_RANGE,
    SENSORGRAM_CHECKS_PAIR,
    PLOT_EXPORT_FIGURE_FORMAT,
    PLOT_EXPORT_FOLDER,
    CHROMATIC_ALL_WAVELENGTHS,
    CUBE_DISPLAY_MODE,
    CHROMATIC_BORDER_PERCENT,
    CHROMATIC_FEATURE_DIAMETER,
    CHROMATIC_CHECK_STABILITY,
    CHROMATIC_LANDMARK_COUNT,
    CHROMATIC_MAX_STEP,
    CHROMATIC_SHOW_LANDMARKS,
    CHROMATIC_STRIDE,
    DISPLAY_RANGE,
    RI_AGE_WARNING_DAYS,
    RI_WAVELENGTH_NM,
    SIGNAL_MAP_LEGEND_DECIMALS,
    SIGNAL_MAP_LEGEND_PLACE,
    HIGHLIGHT_RANGE,
    HISTOGRAM_BIN_WIDTH,
    HISTOGRAM_LOG_Y,
    HISTOGRAM_Y_MODE,
    IMAGE_RIBBON_CATEGORY,
    IMAGE_SHOW_BACKGROUND,
    IMAGE_VIEW_RANGE,
    MASK_SCOPE,
    OVERLAY_KEYS,
    read,
    read_display_range,
    read_highlight_range,
    read_view_range,
)
from .selection.ri_file_look_task import TASK_ID as RI_FILE_LOOK_TASK_ID
from .storage.session_load_task import TASK_ID as SESSION_LOAD_TASK_ID, SessionLoadTask
from .dataset.session_search_task import TASK_ID as SESSION_SEARCH_TASK_ID
from .storage.session_autosave import SessionAutosave
from .storage.session_coordinator import SessionCoordinator
from .storage.session_carry_task import TASK_ID as SESSION_CARRY_TASK_ID, CarriedResult, SessionCarry
from .shortcuts import bind_action
from .undo import UndoManager, undo_manager
from .version import APP_NAME, APP_VERSION, version_string

logger = logging.getLogger(__name__)

LAUNCH_POOL_FALLBACK_MS = 20_000
"""The scan's worker processes (kept ready between scans, analysis/scan_pool.py) start when the startup tracker says the app has loaded, or this
long after launch if nothing was being loaded: seven processes importing at once would slow down the dataset that is still opening."""


class MenuBar(NamedTuple):
    """The main window's four menus, made by `_build_menu_bar` and filled once the things they act on exist."""

    file: QMenu
    edit: QMenu
    view: QMenu
    help: QMenu


def _build_menu_bar(window: QMainWindow) -> MenuBar:
    """Standard File/Edit/View/Help menus
    (``docs/rewrite_gui_shell_design_2026-09.md`` §2). File gets the dataset,
    session and metadata actions and Exit (`panels/file_menu.py`, 2026-11-11);
    View gets the panel toggles, layout presets and theme switching, Edit gets
    undo/redo (`_wire_edit_menu`) and Preferences (`app_wiring/preferences.py`), Help
    holds Getting started, Keyboard shortcuts, the Log Console and, last, About. (The Options
    menu was replaced by Edit -> Preferences on 2026-10-19.)"""
    menu_bar = window.menuBar()
    return MenuBar(menu_bar.addMenu("&File"), menu_bar.addMenu("&Edit"), menu_bar.addMenu("&View"), menu_bar.addMenu("&Help"))


def _wire_edit_menu(
    edit_menu: QMenu,
    window: QMainWindow,
    *,
    manager: UndoManager = undo_manager,
) -> tuple[QAction, QAction]:
    """Edit -> Undo / Redo (keys: `shortcuts.py`, Ctrl+Z and Ctrl+Y / Ctrl+Shift+Z). Every command already
    pushes onto the shared `undo_manager`; this is the first thing that can
    pop it.

    - The labels follow the stack ("Undo Move ROI") and the actions are
      disabled when there is nothing to do (the key then reaches whatever
      has focus - a text field keeps its own Ctrl+Z, which Qt gives the
      focused editor first).
    - Application-wide shortcut, so it also works from a floating (undocked)
      panel, which is a separate top-level window.
    - Selection is never undoable (`CLAUDE.md`), so Ctrl+Z after clicking a
      ROI undoes the last real edit, not the click."""
    undo_action = give_persistent_icon(QAction("Undo", window), "undo")
    redo_action = give_persistent_icon(QAction("Redo", window), "redo")
    bind_action(undo_action, "edit.undo", context=Qt.ShortcutContext.ApplicationShortcut)
    bind_action(redo_action, "edit.redo", context=Qt.ShortcutContext.ApplicationShortcut)
    edit_menu.addAction(undo_action)
    edit_menu.addAction(redo_action)

    def refresh() -> None:
        undo_action.setEnabled(manager.can_undo)
        redo_action.setEnabled(manager.can_redo)
        undo_action.setText(f"Undo {manager.undo_label}" if manager.undo_label else "Undo")
        redo_action.setText(f"Redo {manager.redo_label}" if manager.redo_label else "Redo")

    def run(verb: str) -> None:
        label = manager.undo_label if verb == "Undo" else manager.redo_label
        (manager.undo if verb == "Undo" else manager.redo)()
        if label:
            window.statusBar().showMessage(f"{'Undid' if verb == 'Undo' else 'Redid'}: {label}", 3000)

    undo_action.triggered.connect(lambda: run("Undo"))
    redo_action.triggered.connect(lambda: run("Redo"))
    manager.changed.connect(refresh)

    def forget_window() -> None:
        # The manager is shared by the whole app and `refresh` is a closure over this window's two actions, so Qt cannot drop the connection
        # when the window goes. Left connected, every later change raised "wrapped C/C++ object of type QAction has been deleted" (one
        # such listener per window ever built; in a long test run that was tens of thousands of tracebacks, 2026-10-30).
        try:
            manager.changed.disconnect(refresh)
        except (TypeError, RuntimeError):  # already disconnected
            pass

    window.destroyed.connect(forget_window)
    edit_menu.aboutToShow.connect(refresh)  # a running analysis changes no undo state, so the menu re-checks on opening
    refresh()
    return undo_action, redo_action


def _wire_check_follows_displays(scan_results: ScanResultsModule, docks: dict[str, QDockWidget]) -> None:
    """The out-of-date check runs only while a display that shows its answer is on screen (2026-11-23). Only the Spectra and Sensorgram panels draw
    the result (the grey diamonds), and both do nothing while hidden; the check, which belongs to no panel, kept running after every mask edit and
    froze the window for seconds (the snapshot of the app's inputs is on the GUI thread) with nobody to see the answer. With both hidden the check
    waits; when one is shown it runs once. The user's Live / Paused choice is a separate hold (`AnalysisLiveModule`) and is never changed here, so
    it is still what it was when the displays come back. Like `HiddenPanelGate`, a dock counts as shown until its `visibilityChanged` says otherwise."""
    shown = {name: True for name in docks}

    def follow(name: str, visible: bool) -> None:
        shown[name] = bool(visible)
        scan_results.set_displays_hidden(not any(shown.values()))

    for name, dock in docks.items():
        dock.visibilityChanged.connect(lambda visible, name=name: follow(name, visible))


def analysis_scan_source(m: _Modules) -> ScanSource:
    """What an analysis scan reads from the live modules (``analysis/scan_jobs.py``). Call on the GUI thread and hand the result to
    ``m.analysis_scan.start(...)``, which snapshots it before the task thread starts."""
    return source_from_modules(
        dataset=m.dataset, frame_roles=m.frame_roles, roi_toolbox=m.roi_toolbox, geometry=m.geometry, background=m.background,
        chromatic=m.corrections, mask=m.mask, records=m.dataset.record_map(), frame_cache=m.frame_cache,
    )


def _connect_roi_renumbering(roi_toolbox: RoiToolbox, selection: SelectionModule, analysis_settings: AnalysisSettingsModule | None = None) -> None:
    """Everything that holds a ROI id follows ``RoiToolbox.roi_ids_renumbered``
    (a delete closing the gap, a fresh detection). The selection holds no
    toolbox reference of its own, so this is the one place that connects
    them. Kept as a function so a test can wire exactly what the app wires.
    The analysis settings hold a ROI's own anchor points of the drift
    baseline (2026-11-09)."""
    roi_toolbox.roi_ids_renumbered.connect(selection.remap_roi_ids)
    if analysis_settings is not None:
        roi_toolbox.roi_ids_renumbered.connect(analysis_settings.remap_roi_ids)


@dataclass(frozen=True)
class _Modules:
    """Every rewrite module `build_main_window` constructs, in one place, so the
    functions below take one argument instead of a dozen (2026-10-07: the
    single 630-line function was split by what it wires)."""

    dataset: DatasetModule
    geometry: GeometryModule
    active_tool: ActiveToolModule
    mask: MaskModule
    mask_scope: MaskScopeModule
    chromatic: ChromaticModule
    corrections: CorrectionsModule  # every frame's transform (chromatic + position); what everything outside the chromatic tab reads transforms from
    background: BackgroundModule
    roi_toolbox: RoiToolbox
    roi_geometry_sync: RoiGeometrySync
    selection: SelectionModule
    reference_frame: ReferenceFrameModule
    reference_auto: ReferenceAutoFind
    frame_roles: FrameRolesModule
    experiment_plan: ExperimentPlanModule
    spectral: SpectralCorrectionModule  # the measured LCTF passbands and the spectral correction mode (a session value)
    line_order: PlotLineOrderModule  # the plots' manual stacking order of the lines (a session value, schema 1.16)
    plot_axes: PlotAxesModule  # the plots' tick spacing, display range and grid (a session value, schema 1.17)
    cube_display: CubeDisplayModule
    highlight_range: HighlightRangeModule
    area_selection: AreaSelectionModule
    analysis_settings: AnalysisSettingsModule
    session_coordinator: SessionCoordinator
    session_autosave: SessionAutosave
    chromatic_auto: ChromaticAutoDetect
    mask_pointers: MaskPointersModule
    transient_scan: TransientScanTask
    analysis_scan: ScanTask
    scan_results: ScanResultsModule
    analysis_live: AnalysisLiveModule
    session_carry: SessionCarry
    session_load: SessionLoadTask
    trace_store: TraceStore  # the fitted metric traces and the helper process, shared by the Sensorgram and the ROI table's step columns
    sensorgram_axis: SensorgramAxis  # the Sensorgram's x axis and Subtract switch, shared with the same table
    step_table: StepTableModule  # the numbers of the ROI table's step columns
    data_checks: DataChecksModule  # the Sensorgram's data-quality checks (report, run, whether it is current)
    position_check: PositionCheckModule  # the Image panel's position check
    signal_map: SignalMapModule  # the Image panel's signal map (ROIs coloured by the step table's numbers)
    session_parts: SessionParts  # the modules a session is made of, as the session wiring takes them (app_wiring/session.py)
    session_wiring: SessionWiring  # what the session wiring leaves for later (the session lock, released at quit)
    session_prompts: SessionPrompts  # the session's questions and messages, the editing pause while it loads, the "not saved" mark
    frame_cache: FrameTableCache | None = None  # the snapshot's per-frame tables, kept between snapshots (analysis/scan_jobs.py)


def _build_modules() -> _Modules:
    """Construct every module and connect them to each other (no panels yet)."""
    dataset = DatasetModule()
    session_coordinator = SessionCoordinator()
    # Connected FIRST, before any module that resets itself on `dataset_cleared` (2026-11-12): Qt calls the slots in connection order,
    # and the unbind hands the session over (writes what is pending, then points autosave at nothing). A module clearing itself
    # earlier would schedule a save of its cleared state into the still-bound session (the plan edits and RI table were lost that way).
    dataset.dataset_cleared.connect(session_coordinator.unbind)
    geometry = GeometryModule()
    # Transient UI mode (which canvas tool is on) - not undoable/persisted; see its docstring.
    active_tool = ActiveToolModule()
    mask = MaskModule()
    follow_frame_order(mask, dataset)  # "from this frame on" is recording order; connected before anything that reads masks on load
    # Transient UI mode (which scope a *new* mask edit would land in), shown on the
    # Image panel's Mask tab; see image_tools/mask_scope.py's docstring.
    mask_scope = MaskScopeModule()
    chromatic = ChromaticModule()
    corrections = CorrectionsModule(chromatic)  # every frame's transform: chromatic + the optional position correction (the one surface for transforms)
    background = BackgroundModule()
    roi_toolbox = RoiToolbox()
    # Keeps existing ROI positions/masks aligned with the image whenever
    # rotation/flip/crop changes - see its own module docstring for why this
    # lives outside both `image_tools/` and `roi/`.
    roi_geometry_sync = RoiGeometrySync(
        geometry, roi_toolbox, dataset, chromatic=chromatic, corrections=corrections,
    )  # the chromatic fits and the position table follow too (2026-12-16)
    geometry.set_raw_shape_source(dataset.raw_plane_shape)  # a rotation / flip moves the crop with the sample
    selection = SelectionModule()
    reference_frame = ReferenceFrameModule()
    frame_roles = FrameRolesModule(dataset, reference_frame)
    experiment_plan = ExperimentPlanModule(dataset)  # the measured steps with the user's edits on top; the edits are part of the session
    spectral = SpectralCorrectionModule()  # the measured LCTF passbands and the correction mode; part of the session (its table is a file in the session folder)
    line_order = PlotLineOrderModule()  # which line lies over which in the Sensorgram / LbL / S_bulk plots, set by hand; part of the session
    plot_axes = PlotAxesModule()  # their tick spacing, display range and grid; part of the session
    highlight_range = HighlightRangeModule()
    # The pointers a Mask-tab scan finds (cosmetic: never a mask, never a recompute); part of the session.
    mask_pointers = MaskPointersModule()
    # Rectangle/lasso/wand area selection limiting the Image panel's editing tools
    # and the Histogram plot (not persisted; its changes are undo steps); lives in displayed
    # pixel space, so it is dropped (`reset`: not an undo step, older steps become void)
    # when rotate/flip/crop changes the grid.
    area_selection = AreaSelectionModule()
    geometry.geometry_changed.connect(lambda _change: area_selection.reset())
    analysis_settings = AnalysisSettingsModule()

    # SelectionModule holds no RoiToolbox reference of its own (CLAUDE.md,
    # "no module reaches into another's internals") - this is the one place
    # that connects RoiToolbox's roi_ids_renumbered signal to Selection's
    # remap_roi_ids(), so a delete-driven ROI renumber never leaves a stale
    # selected id behind (see roi/toolbox.py's module docstring, "Cross-
    # module consequence", and selection/module.py).
    _connect_roi_renumbering(roi_toolbox, selection, analysis_settings)
    connect_hidden_roi_resolver(roi_toolbox, selection)  # the table's Show filter: which ROIs a selection must leave out

    # Which session-scoped folder the session autosave points at is
    # `SessionCoordinator`'s job, not a plain
    # `ds.home` read here (2026-09-26 - see CLAUDE.md's "Sessions" section
    # and `storage/session_index.py`). `home`, not `folder`: it is the
    # folder derived data is allowed to be written into, so a session never
    # lands inside a raw TIFF/OME-Zarr folder it doesn't own (see
    # ImageDataset.home).
    session_parts = SessionParts(
        geometry=geometry, mask=mask, chromatic=chromatic, background=background, roi_toolbox=roi_toolbox, selection=selection,
        analysis_settings=analysis_settings, frame_roles=frame_roles, mask_pointers=mask_pointers, experiment_plan=experiment_plan,
        spectral=spectral, line_order=line_order, plot_axes=plot_axes, corrections=corrections,
    )
    session_autosave = build_session_autosave(dataset, session_parts)
    session_load = SessionLoadTask()
    session_prompts = SessionPrompts(session_autosave)  # attached to the window once it exists (build_main_window)
    session_wiring = wire_session_coordinator(
        session_coordinator, session_autosave, session_parts, session_load=session_load, dataset_cubes=dataset.spectral_cubes,
        ask_when_locked=session_prompts.ask_when_locked, on_loading=session_prompts.set_loading, on_load_notes=session_prompts.show_load_notes,
    )
    session_coordinator.failed.connect(session_prompts.show_failure)
    session_coordinator.notice.connect(session_prompts.show_notice)
    session_coordinator.no_session_reason_changed.connect(session_prompts.set_no_session_reason)
    dataset.dataset_loaded.connect(lambda ds: session_coordinator.bind_dataset(ds.home))

    # An OME-Zarr export can take the session with it, moved into the exported pixels' coordinates (2026-10-22,
    # `storage/session_carry.py`). The OME-Zarr tab calls `prepare` when the user starts an export; a finished export
    # starts the carry, a failed or cancelled one drops it. What it leaves out of the session, and why: `carried_parts`.
    session_carry = SessionCarry(
        capture=lambda: capture_session(carried_parts(session_parts)),
        naming=cached_frame_naming(dataset),
        source=lambda: (dataset.dataset_home(), session_coordinator.active_session_id()),
    )
    dataset.export_stats_ready.connect(session_carry.set_export_stats)  # emitted just before export_finished
    # The analysis scan belongs to the dataset and session it was started in: a dataset opened or cleared, or a session switched, stops it.
    analysis_scan = ScanTask()
    modules_holder: list[_Modules] = []  # the results module needs the finished module set to read the app (analysis_scan_source)
    # No look at the scan file while it is being written by a scan.
    scan_results = ScanResultsModule(
        lambda: analysis_scan_source(modules_holder[0]),
        scan_running=analysis_scan.is_running,
        rois=roi_toolbox.rois,  # the roles and links the display pairs the stored numbers by (never the stored numbers themselves)
    )
    analysis_live = AnalysisLiveModule()  # Live / Paused: the Spectra and Sensorgram plots and the out-of-date check stop recomputing while paused
    analysis_live.live_changed.connect(lambda live: scan_results.set_paused(not live))
    # The spectral correction (2026-11-20): the scan the display sees carries it; a changed table or mode makes that a different object (`results_changed`: every panel redraws, every cache of
    # fitted traces is dropped). Nothing is scanned and the scan file is never touched.
    spectral.changed.connect(lambda: scan_results.set_spectral_correction(spectral.passbands(), spectral.mode()))
    spectral.set_wavelength_source(lambda: None if scan_results.stored() is None else scan_results.stored().wavelength_nm)
    dataset.dataset_loaded.connect(lambda _dataset: analysis_scan.invalidate())
    dataset.dataset_cleared.connect(analysis_scan.invalidate)
    session_coordinator.active_session_changed.connect(lambda _root: analysis_scan.invalidate())
    app = QApplication.instance()
    if app is not None:  # the thread must be stopped where the application ends, not in a widget's destructor (sip crash-on-close)
        app.aboutToQuit.connect(analysis_scan.shutdown)
        app.aboutToQuit.connect(scan_results.shutdown)
        app.aboutToQuit.connect(spectral.shutdown)
    dataset.export_finished.connect(session_carry.start)
    dataset.export_failed.connect(lambda _message: session_carry.discard())
    cube_display = CubeDisplayModule(dataset)
    trace_store = TraceStore(scan_results)  # shut down after the panels (build_main_window), which may still be fitting
    sensorgram_axis = SensorgramAxis.of(scan_results, dataset, cube_display, analysis_settings)
    step_table = StepTableModule(scan_results, roi_toolbox, dataset, analysis_settings, experiment_plan, trace_store, sensorgram_axis)
    data_checks = DataChecksModule(scan_results, roi_toolbox, dataset, analysis_settings, experiment_plan, trace_store)
    position_check = PositionCheckModule(dataset, experiment_plan, geometry, reference_frame, session_coordinator)
    if app is not None:
        app.aboutToQuit.connect(step_table.shutdown)
        app.aboutToQuit.connect(data_checks.shutdown)
        app.aboutToQuit.connect(position_check.shutdown)
    # What may change the snapshot's per-frame tables (FrameTableCache): the dataset or session replaced, frame roles / reference, chromatic models, masks.
    frame_cache = FrameTableCache()
    frame_cache.invalidate_on(
        dataset.dataset_loaded, dataset.dataset_cleared, session_coordinator.active_session_changed, frame_roles.roles_changed,
        reference_frame.reference_frame_changed, corrections.transform_changed, mask.mask_changed,
    )
    modules = _Modules(
        dataset=dataset, geometry=geometry, active_tool=active_tool, mask=mask, mask_scope=mask_scope,
        chromatic=chromatic, corrections=corrections, background=background, roi_toolbox=roi_toolbox,
        roi_geometry_sync=roi_geometry_sync, selection=selection, reference_frame=reference_frame,
        highlight_range=highlight_range, area_selection=area_selection, analysis_settings=analysis_settings,
        session_coordinator=session_coordinator,
        session_autosave=session_autosave, chromatic_auto=ChromaticAutoDetect(chromatic),
        mask_pointers=mask_pointers, transient_scan=TransientScanTask(mask_pointers), analysis_scan=analysis_scan, scan_results=scan_results, analysis_live=analysis_live, session_carry=session_carry,
        session_load=session_load,
        reference_auto=ReferenceAutoFind(dataset, selection, reference_frame, frame_roles),
        frame_roles=frame_roles,
        experiment_plan=experiment_plan,
        spectral=spectral,
        line_order=line_order,
        plot_axes=plot_axes,
        cube_display=cube_display,
        trace_store=trace_store, sensorgram_axis=sensorgram_axis, step_table=step_table, data_checks=data_checks, position_check=position_check,
        signal_map=SignalMapModule(step_table, roi_toolbox, experiment_plan),
        session_parts=session_parts,
        session_wiring=session_wiring,
        session_prompts=session_prompts,
        frame_cache=frame_cache,
    )
    modules_holder.append(modules)
    scan_results.set_frame_warmer(FrameCacheWarmer(frame_cache, lambda: analysis_scan_source(modules), parent=scan_results))  # the check's snapshot, read in short steps
    return modules


def _wire_highlight_range_persistence(m: _Modules, ui_state: UiStateStore, settings: AppSettings) -> None:
    """Highlight range: remembered per dataset (an intensity range from one
    dataset means nothing on another), so the saved value carries the folder
    it was set on. `dataset_cleared` wipes the module's range on every load, so
    the saved one is put back when the same dataset finishes loading - before
    the Histogram would seed the full frame range."""
    highlight_range = m.highlight_range

    def _restore_highlight_range(ds) -> None:
        saved = read_highlight_range(ui_state)
        if saved is not None and saved[0] == str(ds.home) and highlight_range.current_range() is None:
            highlight_range.set_range(saved[1], saved[2])

    def _on_highlight_range_changed(range_: object) -> None:
        if range_ is None:  # cleared by a dataset load, not a user choice: keep what was saved
            return
        lo, hi = range_  # type: ignore[misc]
        ui_state.set(
            HIGHLIGHT_RANGE,
            {"dataset": settings.last_dataset_folder, "min": float(lo), "max": float(hi)},
        )

    m.dataset.dataset_loaded.connect(_restore_highlight_range)
    highlight_range.range_changed.connect(_on_highlight_range_changed)


def _wire_display_range_persistence(
    m: _Modules, ui_state: UiStateStore, settings: AppSettings, image_panel: ImagePanel
) -> None:
    """The Image panel's fixed display range: remembered per dataset, like the highlight range (an intensity
    range from one dataset means nothing on another). When a dataset finishes loading the saved range is put back
    if it was set on this same dataset; otherwise the display goes back to automatic per frame, so a range from
    another dataset can never leave the new one looking all white or all black."""

    def _restore_display_range(ds) -> None:
        saved = read_display_range(ui_state)
        if saved is not None and saved[0] == str(ds.home):
            image_panel.set_display_range(saved[1], saved[2], saved[3])
        else:
            _fixed, low, high = image_panel.display_range()
            image_panel.set_display_range(False, low, high)

    def _on_display_range_changed(fixed: bool, low: float, high: float) -> None:
        ui_state.set(
            DISPLAY_RANGE,
            {"dataset": settings.last_dataset_folder, "fixed": bool(fixed), "min": float(low), "max": float(high)},
        )

    m.dataset.dataset_loaded.connect(_restore_display_range)
    image_panel.display_range_changed.connect(_on_display_range_changed)


def _overlay_style(visible: bool, color: str | None, alpha: float, default_color: str) -> OverlayStyle:
    return OverlayStyle(visible, color or default_color, alpha)


def _build_image_panel(m: _Modules, ui_state: UiStateStore, theme_obj) -> ImagePanel:
    """The Image panel, seeded from the saved UI state and reporting every
    user-changeable display option back to it (keys: `storage/ui_state_keys.py`)."""
    mask_visible, mask_color, mask_alpha = (read(ui_state, key) for key in OVERLAY_KEYS["mask"])
    highlight_visible, highlight_color, highlight_alpha = (read(ui_state, key) for key in OVERLAY_KEYS["highlight"])
    image_panel = ImagePanel(
        m.dataset, m.geometry, m.mask, m.chromatic, m.background, m.roi_toolbox, m.selection, m.active_tool,
        m.reference_frame, m.highlight_range,
        mask_scope=m.mask_scope,
        area_selection=m.area_selection,
        chromatic_auto=m.chromatic_auto,
        corrections=m.corrections,
        mask_pointers=m.mask_pointers,
        transient_scan=m.transient_scan,
        session_carry=m.session_carry,
        cube_display=m.cube_display,
        frame_roles=m.frame_roles,
        initial_chromatic_view=(read(ui_state, CHROMATIC_SHOW_LANDMARKS), read(ui_state, CHROMATIC_ALL_WAVELENGTHS)),
        initial_chromatic_values=ChromaticUiValues(
            landmark_count=read(ui_state, CHROMATIC_LANDMARK_COUNT),
            stride=read(ui_state, CHROMATIC_STRIDE),
            border_percent=read(ui_state, CHROMATIC_BORDER_PERCENT),
            max_step_px=read(ui_state, CHROMATIC_MAX_STEP),
            feature_diameter_px=read(ui_state, CHROMATIC_FEATURE_DIAMETER),
            check_stability=read(ui_state, CHROMATIC_CHECK_STABILITY),
        ),
        # `None` unless all four numbers were saved together (first launch, or a
        # partial/hand-edited value): `ImagePanel` then lets pyqtgraph auto-range
        # fit the first image, which is not an error.
        initial_view_range=read_view_range(ui_state),
        initial_mask_overlay=_overlay_style(mask_visible, mask_color, mask_alpha, theme_obj.mask_color),
        initial_highlight_overlay=_overlay_style(
            highlight_visible, highlight_color, highlight_alpha, theme_obj.highlight_color
        ),
        initial_ribbon_category=read(ui_state, IMAGE_RIBBON_CATEGORY),
        initial_show_background=read(ui_state, IMAGE_SHOW_BACKGROUND),
    )
    image_panel.background_view_changed.connect(lambda shown: ui_state.set(IMAGE_SHOW_BACKGROUND.key, bool(shown)))
    image_panel.ribbon_category_changed.connect(lambda label: ui_state.set(IMAGE_RIBBON_CATEGORY.key, label))

    def _on_overlay_style_changed(kind: str, style: OverlayStyle) -> None:
        visible_key, color_key, alpha_key = OVERLAY_KEYS[kind]
        ui_state.set(visible_key.key, style.visible)
        ui_state.set(color_key.key, style.color)
        ui_state.set(alpha_key.key, style.alpha)

    image_panel.overlay_style_changed.connect(_on_overlay_style_changed)

    def _on_chromatic_settings_applied(values) -> None:
        ui_state.set(CHROMATIC_LANDMARK_COUNT.key, values.landmark_count)
        ui_state.set(CHROMATIC_STRIDE.key, values.stride)
        ui_state.set(CHROMATIC_BORDER_PERCENT.key, values.border_percent)
        ui_state.set(CHROMATIC_MAX_STEP.key, values.max_step_px)
        ui_state.set(CHROMATIC_FEATURE_DIAMETER.key, values.feature_diameter_px)
        ui_state.set(CHROMATIC_CHECK_STABILITY.key, bool(values.check_stability))

    image_panel.chromatic_settings_applied.connect(_on_chromatic_settings_applied)

    def _on_chromatic_view_changed(show: bool, every: bool) -> None:
        ui_state.set(CHROMATIC_SHOW_LANDMARKS.key, bool(show))
        ui_state.set(CHROMATIC_ALL_WAVELENGTHS.key, bool(every))

    image_panel.chromatic_view_changed.connect(_on_chromatic_view_changed)
    image_panel.view_range_changed.connect(
        lambda x_min, x_max, y_min, y_max: ui_state.set(
            IMAGE_VIEW_RANGE, [[float(x_min), float(x_max)], [float(y_min), float(y_max)]]
        )
    )
    return image_panel


def _build_histogram_panel(m: _Modules, image_panel: ImagePanel, ui_state: UiStateStore) -> HistogramPanel:
    histogram_panel = HistogramPanel(
        image_panel, m.geometry, m.mask, m.corrections, m.roi_toolbox, m.highlight_range,
        initial_y_mode=read(ui_state, HISTOGRAM_Y_MODE),
        initial_log_y=read(ui_state, HISTOGRAM_LOG_Y),
        initial_bin_width=read(ui_state, HISTOGRAM_BIN_WIDTH),
        selection=m.selection,
        value_step=m.dataset.value_step,  # bins in multiples of the camera step (16 for 12-bit data)
    )

    def _on_display_settings_changed(y_mode: str, log_y: bool, bin_width_px: float) -> None:
        ui_state.set(HISTOGRAM_Y_MODE.key, y_mode)
        ui_state.set(HISTOGRAM_LOG_Y.key, bool(log_y))
        ui_state.set(HISTOGRAM_BIN_WIDTH.key, float(bin_width_px))

    histogram_panel.display_settings_changed.connect(_on_display_settings_changed)
    return histogram_panel


def _wire_file_menu(file_menu: QMenu, window: QMainWindow, m: _Modules, ui_state: UiStateStore) -> FileMenu:
    """File menu + the Dataset Manager window (2026-11-11; they replace the Workflow panel). The manager is built now,
    hidden, so it hears the first `dataset_loaded` (`panels/dataset_manager/dialog.py`). The saved RI settings
    (Preferences) are applied here, before any dataset or session opens."""
    manager = DatasetManagerDialog(
        m.dataset, m.selection, m.session_coordinator, cube_display=m.cube_display, ui_state=ui_state, parent=window,
        experiment_plan=m.experiment_plan,
    )
    actions = FileMenu(file_menu, window, m.dataset, m.session_coordinator, manager, experiment_plan=m.experiment_plan, spectral=m.spectral, ui_state=ui_state)
    _apply_ri_settings(m, actions, float(read(ui_state, RI_WAVELENGTH_NM)), int(read(ui_state, RI_AGE_WARNING_DAYS)))
    actions.packages = PackageActions(actions.export_menu, actions.import_menu, window, m.dataset, m.session_coordinator, flush=m.session_autosave.flush)
    return actions


def _apply_ri_settings(m: _Modules, file_actions: FileMenu, wavelength_nm: float, age_warning_days: int) -> None:
    """Preferences -> Refractive indices: the wavelength is stamped on the next import (0 = not given); the age limit only colours the table."""
    m.experiment_plan.ri_wavelength_nm = float(wavelength_nm) if wavelength_nm > 0 else None
    if file_actions.manager.refractive is not None:
        file_actions.manager.refractive.set_age_warning_days(int(age_warning_days))


def _wire_analysis_scan(m: _Modules, row: AnalysisTab, ui_state: UiStateStore) -> None:
    """The Image panel's Analysis tab (Update / Complete scan / Scan file) and the scan task: the tab only emits requests and shows text; this
    decides where the file goes, starts the task on the GUI thread and turns its outcome into the tab's status line, and tells the Update button
    how many cubes are out of date for the selected ROIs (`ScanResultsModule.stale_cubes(roi_ids)`).
    The worker processes kept ready between scans (Performance mode, the only one since 2026-12-04) are switched on by `main()` and started by
    `_wire_startup_calculation` once the application has finished starting up; a bare window (tests) keeps Normal, so no processes start there.
    `ui_state` remembers the menu tick "Follow the cube range"."""
    row.set_follow_range(bool(read(ui_state, SCAN_FOLLOW_RANGE)))
    row.bind_live(m.analysis_live)  # not remembered: a pause is a working state, the app always starts live
    m.analysis_scan.pool_state_changed.connect(row.set_pool_state)  # a bound method of the tab: delivered on the GUI thread

    def scan_file() -> Path | None:
        home, session_id = m.dataset.dataset_home(), m.session_coordinator.active_session_id()
        if home is None or session_id is None:
            return None
        return session_dir_for(home, session_id) / "analysis" / SCAN_FILE_NAME

    scan_line = ScanFileLine(row.set_status, scan_file, parent=row)  # the scan file is read on a thread (analysis/scan_file_line.py)

    def show_saved_scan(*_args: object) -> None:
        scan_line.show(scan_file())
        refresh_file_button()

    def refresh_file_button(*_args: object) -> None:
        path = scan_file()
        row.set_scan_file_available(path is not None and path.is_file())

    def open_scan_folder() -> None:
        path = scan_file()
        if path is None or not path.is_file():
            row.set_scan_file_available(False)
            row.set_status("There is no scan file to show.", announce=True)
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))):
            row.set_status(f"Could not open the folder {path.parent}.", announce=True)

    def run(only_stale: bool) -> None:  # True = Update (a click), False = Complete scan (the right-click menu: every cube)
        path = scan_file()
        if path is None:
            row.set_status("Open a dataset first: the scan is saved in its session.", announce=True)
            return
        if m.session_load.is_running():
            row.set_status("The session is still loading; run the scan when it has finished.", announce=True)
            return
        try:
            source = analysis_scan_source(m)
        except RuntimeError as exc:
            row.set_status(str(exc), announce=True)
            return
        row.set_status("Starting...")
        m.analysis_scan.start(
            source, store_path=path, only_stale=only_stale, roi_ids=scope().roi_ids, compute_cubes=range_cubes(),
            dataset_label=m.dataset.dataset_home().name,
        )

    def range_cubes() -> tuple[int, ...] | None:  # the cubes of the Range, while the scan follows it; None = every cube
        bounds = m.selection.cube_range()
        if not row.follows_range() or bounds is None:
            return None
        return tuple(c for c in m.dataset.spectral_cubes() if in_bounds(c, bounds))

    def scope() -> RoiScope:  # the selected ROIs (with the references they are linked to), or every ROI
        return roi_scope(m.selection.selected_roi_ids(), (r.area_roi_id for r in m.roi_toolbox.rois()), m.roi_toolbox.references_of)

    def show_scope(*_args: object) -> None:
        now = scope()
        row.set_scope(now.selected, now.added_references)

    for changed in (m.selection.roi_selection_changed, m.roi_toolbox.geometry_changed, m.roi_toolbox.roi_ids_renumbered, m.roi_toolbox.links_changed):
        changed.connect(show_scope)
    show_scope()

    def finished(_task_id: str, outcome: str, message: str) -> None:
        if outcome == "cancelled":
            row.set_status(message or "Stopped. Cubes that were finished are saved; run again to continue.", announce=True)
        else:
            row.set_status(message, announce=True)
        refresh_file_button()

    results = m.scan_results
    results.set_scan_file(scan_file())
    m.session_coordinator.active_session_changed.connect(lambda _root: results.set_scan_file(scan_file()))
    m.dataset.dataset_cleared.connect(lambda: results.set_scan_file(None))
    # The file changed under the results module: a scan finished (also a stopped or failed one: the finished cubes are saved).
    m.analysis_scan.completed.connect(lambda summary: results.reload() if summary.cubes or summary.file_rewritten else results.request_check())
    m.analysis_scan.cancelled.connect(results.reload)
    m.analysis_scan.failed.connect(lambda _message: results.reload())
    def show_out_of_date() -> None:
        """The Update button's face: amber "Update" while cubes are out of date or it is not known, dim "Up to date" when every cell is current.
        A check held back (paused, or no display on screen) answers for an older state: not known."""
        anyone = None if results.check_is_waiting() else results.stale_cubes()
        if anyone is None:
            row.set_out_of_date(None)
            return
        mine, inside = results.stale_cubes(scope().roi_ids), range_cubes()  # the face answers for what a click would read
        here = mine if inside is None else mine.intersection(inside)
        row.set_out_of_date(len(here), outside=len(mine) - len(here), others=len(anyone - mine))

    def show_range(*_args: object) -> None:
        row.set_range_cubes(m.selection.cube_range())
        show_out_of_date()

    def follow_changed(follow: bool) -> None:
        ui_state.set(SCAN_FOLLOW_RANGE.key, follow)
        show_out_of_date()

    def inputs_changed(*_args: object) -> None:
        results.request_check()
        row.set_out_of_date(None)  # not known until the check has run (debounced, ~2-5 s): never "Up to date" meanwhile
        m.analysis_scan.wake_pool()  # a scan is likely: workers closed for idleness start again now, not when Update is pressed

    results.staleness_changed.connect(show_out_of_date)
    results.results_changed.connect(show_out_of_date)
    m.selection.range_changed.connect(show_range)
    for changed in (m.selection.roi_selection_changed, m.roi_toolbox.links_changed):  # the face is about the selected ROIs
        changed.connect(show_out_of_date)
    row.follow_range_toggled.connect(follow_changed)
    show_range()
    # Anything that can change a stored number: look again at which cubes are out of date (debounced, off the GUI thread).
    # Formula / fit / metric settings are deliberately not here: they never make a stored cell stale.
    for changed in (
        m.geometry.geometry_changed, m.mask.mask_changed, m.corrections.transform_changed, m.background.background_model_changed,
        m.roi_toolbox.geometry_changed, m.roi_toolbox.roi_ids_renumbered, m.frame_roles.roles_changed,
    ):
        changed.connect(inputs_changed)
    # A link, an unlink, a role change or a restored session changes which stored numbers a sample is measured against, never a stored number
    # (plan 2026-11-18): the display's view is made again from what is stored, so no check and no scan.
    m.roi_toolbox.links_changed.connect(lambda *_args: results.request_pairing())
    # Deleted or renumbered ROIs: the file keeps the old numbers until Update, so a number that now names another ROI must show nothing (2026-12-19)
    m.roi_toolbox.roi_ids_renumbered.connect(lambda *_args: results.request_pairing_after_renumbering())
    row.run_requested.connect(run)
    row.stop_requested.connect(m.analysis_scan.cancel)
    m.analysis_scan.running_changed.connect(row.set_running)
    m.analysis_scan.task_finished.connect(finished)
    m.analysis_scan.failed.connect(lambda message: row.set_status(message, announce=True))
    row.open_folder_requested.connect(open_scan_folder)
    results.results_changed.connect(refresh_file_button)  # a scan file came, was reloaded or went
    m.dataset.dataset_cleared.connect(refresh_file_button)
    m.session_coordinator.active_session_changed.connect(show_saved_scan)
    show_saved_scan()


def _wire_data_checks(window: QMainWindow, m: _Modules, sensorgram_panel: SensorgramPanel, ui_state: UiStateStore) -> ChecksPresenter:
    """The Sensorgram's "Checks" button, its report window and the data-checks module (2026-11-07): the button opens the window, the window runs the checks. The chosen
    evaluation pair is remembered. Returns the presenter (the status bar shows its runs)."""
    report_window = CheckReportWindow(
        "Data checks", size_key=CHECKS_WINDOW_SIZE, numbers_key=CHECKS_WINDOW_NUMBERS, ui_state=ui_state, with_pairs=True, parent=window,
    )
    saved_pair = read(ui_state, SENSORGRAM_CHECKS_PAIR)
    m.data_checks.set_pair(saved_pair if isinstance(saved_pair, int) else None)
    m.data_checks.pair_changed.connect(lambda number: ui_state.set(SENSORGRAM_CHECKS_PAIR.key, number))
    return ChecksPresenter(m.data_checks, sensorgram_panel.checks_controls, report_window, window)


def _wire_position_check(window: QMainWindow, m: _Modules, row: PositionGroup, ui_state: UiStateStore, sensorgram_panel: SensorgramPanel) -> PositionPresenter:
    """The Corrections tab's "Position" button and its menu, the position window and the position module (2026-11-07; rebuilt 2026-12-05). Returns the presenter."""
    position_window = PositionWindow(size_key=POSITION_WINDOW_SIZE, view_key=POSITION_WINDOW_VIEW, ui_state=ui_state, parent=window)
    presenter = PositionPresenter(
        m.position_check, row, position_window, m.selection, m.dataset.spectral_cubes, m.dataset.cube_start_seconds, m.cube_display, m.geometry,
        m.experiment_plan, sensorgram_panel.plan_bar_on, window, corrections=m.corrections, effect=build_position_effect(m, window, row.grid),
    )
    sensorgram_panel.plan_bar_settings_changed.connect(presenter.refresh)  # the window's plan bar looks as the Sensorgram's
    row.set_density(int(read(ui_state, POSITION_EVERY)))  # the density and this machine's speed are remembered across launches
    row.density_changed.connect(lambda every: ui_state.set(POSITION_EVERY.key, every))
    row.set_grid(float(read(ui_state, POSITION_GRID)))  # the correction grid, remembered too (applied to the next table the wand builds)
    row.grid_changed.connect(lambda step: ui_state.set(POSITION_GRID.key, step))
    speed = read(ui_state, POSITION_SECONDS_PER_FRAME)
    if isinstance(speed, float) and speed > 0:
        m.position_check.seconds_per_frame = speed

    def remember_speed(outcome: str, _message: str) -> None:
        if outcome == "completed":
            ui_state.set(POSITION_SECONDS_PER_FRAME.key, m.position_check.seconds_per_frame)

    m.position_check.finished.connect(remember_speed)
    return presenter


def _wire_signal_map(m: _Modules, image_panel: ImagePanel, ui_state: UiStateStore) -> PlotExportButton:
    """The Analysis tab's Signal map group, the `SignalMapModule` and the Image panel's drawing of it (2026-11-10). Restores the remembered controls (and hands
    them to the module), passes the user's choices on, hands the module's view to the panel, and makes the group's export button (the Image plot as a figure, the
    map's values as CSV), which is returned so it gets the same export context as the other plots.

    The on / off switch itself is **not** remembered: switching the map on calculates, and the app calculates only when asked (the analysis rule)."""
    module, group, display = m.signal_map, image_panel.analysis_tab.signal_map, image_panel.signal_map
    tab = image_panel.analysis_tab
    for key, widget in (
        ("signal_map/show", group.show_combo), ("signal_map/pair", group.pair_combo), ("signal_map/per", group.per_combo),
        ("signal_map/scheme", group.scheme_combo), ("signal_map/range", group.range_combo), ("signal_map/low", group.low_spin),
        ("signal_map/high", group.high_spin), ("signal_map/legend", group.legend_button), ("signal_map/hover", group.hover_button),
    ):
        ui_state.bind(key, widget)
    module.set_show(group.show_key())
    module.set_pair(group.pair())
    module.set_per(group.per())
    module.set_scheme(group.scheme())
    module.set_range(group.range_mode(), *group.fixed_range())
    group.set_legend_decimals(legend_decimals(read(ui_state, SIGNAL_MAP_LEGEND_DECIMALS)))  # a remembered value outside the range (a hand-edited file) is brought inside it
    display.set_legend_decimals(group.legend_decimals())
    display.set_legend_visible(group.legend_button.isChecked())
    display.set_hover_enabled(group.hover_button.isChecked())

    def refresh_steps(*_args: object) -> None:
        group.step_picker.set_steps(m.experiment_plan.steps(), None, group.step_picker.current_ref())

    def announce_if_blocked() -> None:
        reason = module.blocked_reason()
        if reason:
            tab.status_message.emit(reason)

    def enabled(on: bool) -> None:
        module.set_enabled(on)
        if on:
            announce_if_blocked()

    def refresh() -> None:
        if not module.calculate():
            tab.status_message.emit(module.status())

    def state(*_args: object) -> None:
        group.set_state(module.status(), module.needs_refresh())
        tab.info_changed.emit()

    # TODO(item 16, quantity catalogue): the Show list follows the table by hand here; the catalogue makes this one line.
    def follow_table_columns(*_args: object) -> None:  # the Show list offers the ROI table's own columns (S_bulk) while the table has them: one pool
        group.set_table_shows([key for key, op in TABLE_SHOW_OP.items() if m.step_table.compare_ref(op) is not None])

    refresh_steps()
    follow_table_columns()
    m.step_table.columns_changed.connect(follow_table_columns)
    m.experiment_plan.steps_changed.connect(refresh_steps)
    group.enabled_toggled.connect(enabled)
    group.show_changed.connect(module.set_show)
    group.pair_changed.connect(module.set_pair)
    group.step_changed.connect(module.set_step)
    group.per_changed.connect(module.set_per)
    group.scheme_changed.connect(module.set_scheme)
    group.range_changed.connect(module.set_range)
    group.refresh_requested.connect(refresh)
    group.legend_toggled.connect(display.set_legend_visible)
    group.legend_decimals_changed.connect(display.set_legend_decimals)
    group.legend_decimals_changed.connect(lambda decimals: ui_state.set(SIGNAL_MAP_LEGEND_DECIMALS.key, decimals))
    group.hover_toggled.connect(display.set_hover_enabled)
    module.view_changed.connect(display.set_view)
    module.status_changed.connect(state)
    state()

    def edit_bound(which: str, where: QPoint) -> None:  # a click on a legend number: the other end keeps the value shown now
        view = module.view()
        if view is not None:
            group.popup_bound_editor(which, view.low, view.high, view.decimals(), where)

    # Cube signal follows the Image panel's cube; Subtract baseline is the Sensorgram's switch, shown and changed here too.
    module.set_cube(m.selection.current_cube())
    m.selection.cube_changed.connect(module.set_cube)
    group.set_baseline_checked(module.baseline_enabled())
    m.analysis_settings.settings_changed.connect(lambda _change: group.set_baseline_checked(module.baseline_enabled()))
    group.baseline_toggled.connect(module.set_baseline_enabled)

    display.legend.scheme_clicked.connect(group.popup_scheme_menu)
    display.legend.context_requested.connect(lambda where: group.popup_context_menu(where, legend_moved=display.legend.anchor() is not None))
    display.legend.set_anchor(Anchor.from_payload(read(ui_state, SIGNAL_MAP_LEGEND_PLACE)))
    display.legend.moved.connect(lambda anchor: ui_state.set(SIGNAL_MAP_LEGEND_PLACE.key, anchor.to_payload() if anchor is not None else None))
    group.legend_reset_requested.connect(display.legend.reset_place)
    display.legend.bound_clicked.connect(edit_bound)

    def data() -> ExportData | None:
        view = module.view()
        if view is None:
            return None
        return ExportData({"signal_map": signal_map_table(view, module.roi_ids())}, module.export_info())

    button = image_panel.image_figure.export_button("signal_map", group, data)
    group.set_export_button(button)
    return button


def _build_startup_tracker(
    m: _Modules, image_panel: ImagePanel, spectra_panel: SpectraPanel, sensorgram_panel: SensorgramPanel
) -> StartupTracker:
    """The status-bar "Starting up" entry for a launch that reopens the last dataset (2026-10-24, `startup_tracker.py`). Idle until
    `_auto_reopen_last_dataset` calls `start()`. The steps are asked in this order; each says what the app is waiting for."""
    first_image = {"drawn": False}
    image_panel.image_rendered.connect(lambda *_: first_image.update(drawn=True))
    scan = m.scan_results

    def scan_settled() -> bool:
        # No file, or a file that has been read *and* compared with the current setup (stale_cubes() is None until that check ran).
        if scan.is_loading() or scan.is_checking():
            return False
        if scan.check_is_waiting():
            return True  # held back (paused, or Spectra and Sensorgram hidden): it runs when they are shown; the start-up must not wait for it
        return scan.stored() is None or scan.stale_cubes() is not None or bool(scan.message())

    tracker = StartupTracker([
        StartupStep("dataset", "opening the dataset", lambda: m.dataset.dataset_home() is not None and not m.dataset.is_loading()),
        # The autosave root is set only once the session has been applied (or found not to exist), see app_wiring/session.wire_session_coordinator.
        StartupStep("session", "reading the session", lambda: m.session_autosave.root() is not None and not m.session_load.is_running()),
        StartupStep("first image", "drawing the first image", lambda: first_image["drawn"]),
        StartupStep("scan results", "reading the scan results", scan_settled),
        StartupStep("panels", "Spectra / Sensorgram calculating", lambda: not (spectra_panel.task.is_active() or sensorgram_panel.task.is_active())),
    ])
    # Both signals come from the loader thread; connecting to the tracker's own slots makes Qt deliver them on the GUI thread.
    m.dataset.dataset_load_failed.connect(tracker.fail)
    m.dataset.dataset_choice_needed.connect(tracker.on_choice_needed)
    return tracker


def _wire_startup_calculation(startup: StartupTracker, roi_table_panel: RoiTablePanel, start_pool: Callable[[], None]) -> None:
    """The ROI / Groups table's step columns are calculated once after a launch that reopened the last dataset (2026-11-06, maintainer's request). The moment is the tracker's
    "completed": dataset, session (ROIs, groups, plan), first image, scan results and the Spectra / Sensorgram fits are all settled, so the numbers are not out of date as
    they arrive, and the fits the Sensorgram already made are reused. A failed or cancelled start-up, or a dataset opened later by hand, calculates nothing.

    `start_pool` (the analysis scan's Performance-mode workers; does nothing in Normal mode or when they run) is called only once that calculation has ended, or at once
    when there is none: seven worker processes starting (~1,000 imports each, ~8 s) took the CPU from the fit helper, which runs at low priority, and the calculation
    took 11 s instead of ~1.2 s (2026-11-11). The 20 s fallback for a launch that opens no dataset waits in the same way, and also for a
start-up that is still running at 20 s (a large dataset, a slow disk; until 2026-12-17 the fallback started the workers in the middle of it)."""

    def start_pool_when_free() -> None:
        # Otherwise the start-up's `task_finished` or the calculation's `ended` calls this again.
        if not startup.is_running() and not roi_table_panel.task.is_active():
            start_pool()

    def on_finished(_task_id: str, outcome: str, _message: str) -> None:
        if outcome == "completed":
            roi_table_panel.calculate_at_startup()
        start_pool_when_free()

    startup.task_finished.connect(on_finished)
    roi_table_panel.task.ended.connect(lambda _outcome: start_pool_when_free())
    QTimer.singleShot(LAUNCH_POOL_FALLBACK_MS, start_pool_when_free)


def _build_status_bar(
    window: QMainWindow,
    m: _Modules,
    file_actions: FileMenu,
    image_panel: ImagePanel,
    roi_table_panel: RoiTablePanel,
    spectra_panel: SpectraPanel,
    sensorgram_panel: SensorgramPanel,
    startup: StartupTracker,
    check_presenters: tuple = (),
) -> None:
    """`check_presenters`: the data-checks and position presenters (each has a `task` and a `cancel`), whose long runs join the task indicator like the rest."""
    status_bar = QStatusBar(window)
    window.setStatusBar(status_bar)
    # App-wide task indicator (spinner, progress, elapsed/ETA, Cancel). Every
    # heavy task joins it with the same three connects below: its
    # `task_progress` -> report, its `task_finished` -> finish, and the
    # indicator's `cancel_requested` -> that task's own cancel.
    task_indicator = TaskIndicator(status_bar)
    status_bar.addPermanentWidget(task_indicator, 1)  # stretch: takes the free width, text clips instead of overlapping
    window.long_lived_objects = long_lived = LongLivedObjects()  # a loaded dataset's objects skip full garbage collections (gc_freeze.py)
    window.scan_results_module = m.scan_results  # (main() gives it the check's worker process: scan_check_process.py)
    window.analysis_scan_task = m.analysis_scan  # (main() switches its warm workers on: analysis/scan_pool.py)
    task_indicator.task_done.connect(long_lived.on_task_done)
    m.dataset.dataset_loaded.connect(lambda _dataset: long_lived.thaw("dataset_loaded"))
    m.reference_auto.task_progress.connect(task_indicator.report)
    m.reference_auto.task_finished.connect(task_indicator.finish)
    m.chromatic_auto.task_progress.connect(task_indicator.report)
    m.chromatic_auto.task_finished.connect(task_indicator.finish)
    m.transient_scan.task_progress.connect(task_indicator.report)
    m.transient_scan.task_finished.connect(task_indicator.finish)
    m.analysis_scan.task_progress.connect(task_indicator.report)
    m.analysis_scan.task_finished.connect(task_indicator.finish)
    image_panel.mask_export.task_progress.connect(task_indicator.report)
    image_panel.mask_export.task_finished.connect(task_indicator.finish)
    image_panel.mask_auto.task_progress.connect(task_indicator.report)
    image_panel.mask_auto.task_finished.connect(task_indicator.finish)
    image_panel.feature_map.task_progress.connect(task_indicator.report)
    image_panel.feature_map.task_finished.connect(task_indicator.finish)
    image_panel.auto_transforms.task_progress.connect(task_indicator.report)
    image_panel.auto_transforms.task_finished.connect(task_indicator.finish)
    for roi_tool_task in image_panel.roi_tool_tasks().values():  # the ROIs tab's Find* and Stripes
        roi_tool_task.task_progress.connect(task_indicator.report)
        roi_tool_task.task_finished.connect(task_indicator.finish)
    m.dataset.task_progress.connect(task_indicator.report)  # OME-Zarr export (Image panel, OME-Zarr tab) and "Open dataset" (which step of the load)
    m.dataset.task_finished.connect(task_indicator.finish)
    m.session_carry.task_progress.connect(task_indicator.report)  # the session that goes with that export
    m.session_carry.task_finished.connect(task_indicator.finish)
    m.session_load.task_progress.connect(task_indicator.report)  # reading the session when a dataset opens
    m.session_load.task_finished.connect(task_indicator.finish)
    m.experiment_plan.ri_look.task_progress.connect(task_indicator.report)  # the look for RIs.txt in the dataset folder
    m.experiment_plan.ri_look.task_finished.connect(task_indicator.finish)
    QApplication.instance().aboutToQuit.connect(m.experiment_plan.ri_look.shutdown)
    session_search = file_actions.session_extras.search_task  # File -> Session -> Find Sessions
    session_search.task_progress.connect(task_indicator.report)
    session_search.task_finished.connect(task_indicator.finish)
    QApplication.instance().aboutToQuit.connect(session_search.shutdown)
    packages = file_actions.packages  # File -> Export / Import -> packages; refused while another task runs
    packages.task.task_progress.connect(task_indicator.report)
    packages.task.task_finished.connect(task_indicator.finish)
    packages.set_busy_check(task_indicator.has_running)
    packages.status_message.connect(status_bar.showMessage)
    QApplication.instance().aboutToQuit.connect(packages.task.shutdown)
    roi_table_panel.task.task_progress.connect(task_indicator.report)  # the ROI table's step columns being calculated (fitting many ROIs)
    roi_table_panel.task.task_finished.connect(task_indicator.finish)
    spectra_panel.task.task_progress.connect(task_indicator.report)  # a Spectra recompute that lasts (metric, fit, formula)
    spectra_panel.task.task_finished.connect(task_indicator.finish)
    sensorgram_panel.task.task_progress.connect(task_indicator.report)  # a Sensorgram recompute that lasts (fitting many ROIs)
    sensorgram_panel.task.task_finished.connect(task_indicator.finish)
    for presenter in check_presenters:
        presenter.task.task_progress.connect(task_indicator.report)
        presenter.task.task_finished.connect(task_indicator.finish)
    startup.task_progress.connect(task_indicator.report)  # "Starting up": the launch is not finished until the dataset and all that follows is in
    startup.task_finished.connect(task_indicator.finish)
    cancel_by_task = {
        STARTUP_TASK_ID: startup.cancel,  # stops the status-bar entry only; loading is not interrupted
        SPECTRA_TASK_ID: spectra_panel.cancel,
        SENSORGRAM_TASK_ID: sensorgram_panel.cancel,
        ROI_TABLE_TASK_ID: roi_table_panel.cancel,
        SESSION_LOAD_TASK_ID: m.session_load.cancel,
        RI_FILE_LOOK_TASK_ID: m.experiment_plan.ri_look.cancel,
        SESSION_SEARCH_TASK_ID: session_search.cancel,
        ZARR_EXPORT_TASK_ID: m.dataset.cancel_export,
        DATASET_LOAD_TASK_ID: m.dataset.cancel_load,  # ends at the load's next step
        SESSION_CARRY_TASK_ID: m.session_carry.cancel,
        PACKAGE_TASK_ID: packages.task.cancel,
        CHROMATIC_TASK_ID: m.chromatic_auto.cancel,
        SCAN_TASK_ID: m.transient_scan.cancel,
        ANALYSIS_SCAN_TASK_ID: m.analysis_scan.cancel,
        AUTO_MASK_TASK_ID: image_panel.mask_auto.cancel,
        MASK_EXPORT_TASK_ID: image_panel.mask_export.cancel,
        FEATURE_MAP_TASK_ID: image_panel.feature_map.cancel,
        AUTO_ROTATE_TASK_ID: image_panel.auto_transforms.cancel,
        **{task_id: task.cancel for task_id, task in image_panel.roi_tool_tasks().items()},
        REFERENCE_TASK_ID: m.reference_auto.cancel,
        **{presenter.task.task_id: presenter.cancel for presenter in check_presenters},
    }
    task_indicator.cancel_requested.connect(lambda task_id: cancel_by_task[task_id]())
    # The session autosave waits for the running tasks instead of landing in the middle of them (capture on the GUI thread + a write that holds the interpreter lock: +1-2 s on a fit run).
    m.session_autosave.set_busy_check(task_indicator.has_running)
    # The File menu's state text ("Loading dataset from ...") shows as a transient
    # message on the bar's left side; the task indicator above is permanent, on the
    # right, so neither covers the other.
    file_actions.status_message.connect(status_bar.showMessage)
    m.spectral.notice.connect(lambda message: status_bar.showMessage(message, 15000))
    m.experiment_plan.ri_notice.connect(lambda message: status_bar.showMessage(message, 15000))  # RIs.txt imported / changed (15 s: easy to miss)
    m.roi_geometry_sync.status_changed.connect(status_bar.showMessage)
    roi_table_panel.status_message.connect(status_bar.showMessage)
    # A failed session write must reach the user, not only the log (30 s: long enough to be seen,
    # and it is shown again on every failed retry).
    m.session_autosave.save_failed.connect(lambda message: status_bar.showMessage(message, 30000))
    # A canvas tool's live status (e.g. the rotate tool's angle readout
    # while placing point 2) - 2026-09-29, replacing an always-in-layout
    # text row under the Image panel with a permanent info icon there for
    # the *static* controls; the *live* per-gesture text belongs here, on
    # the same bar every other panel's transient status already uses.
    image_panel.tool_status_changed.connect(status_bar.showMessage)
    # Play shows its live fps on the bar; a finished task's result (kept until dismissed) would cover it (2026-11-11).
    image_panel.playback_changed.connect(lambda playing: task_indicator.dismiss_result() if playing else None)


def _wire_session_carry_prompt(window: QMainWindow, m: _Modules) -> None:
    """When a session has been carried into an exported dataset, offer to open that dataset (2026-10-22). Opening it loads the
    Zarr and makes the carried session the active one, the same as choosing it by hand; the dataset that is open now, and its
    session, are left exactly as they are. The box does not block (``open``, not ``exec``): the user may keep working."""

    def _ask(result: CarriedResult) -> None:
        box = QMessageBox(window)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Session carried")
        box.setText(f"The export is finished, and your session was carried into {result.destination.name}.")
        lines = [] if result.export_stats is None else [result.export_stats.describe(), ""]
        lines += [f"Session ({result.seconds:.1f} s): {result.report.summary()}", "", "Open the exported dataset now?"]
        box.setInformativeText("\n".join(lines))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.Yes)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        def _answered(button: int) -> None:
            if button == QMessageBox.StandardButton.Yes.value:
                m.dataset.load_dataset_from_folder(result.destination)

        box.finished.connect(_answered)
        box.open()

    m.session_carry.carried.connect(_ask)


def _follow_plan_bar(sensorgram_panel: SensorgramPanel, step_table: StepTableModule, roi_table_panel: RoiTablePanel, plan: ExperimentPlanModule) -> None:
    """The step columns of the ROI table look as the Sensorgram's plan bar looks, now and whenever the user changes it there: the same part of each step's note as the title
    (whole note or the solution before the separator, and which separators), and the same fill (the step's colour at the bar's opacity).

    **The step selection is one** (2026-11-26): steps selected on the bar are the selected step columns of the table and the other way round (`panels/roi_table/step_link.py`).
    Selecting a step on the bar also scrolls the table to its column (the newly selected one when several are selected; nothing when the table is hidden, and nothing when the
    selection came from a click in the table itself)."""

    selected: set[int] = set()
    from_table = False  # the bar's selection is being set because the user clicked a column header: the table shows it already, no scrolling

    def on_bar(indices: object) -> None:
        now = {int(i) for i in indices}  # type: ignore[attr-defined]
        added = sorted(now - selected)  # a step dropped from the selection moves nothing
        selected.clear()
        selected.update(now)
        steps = plan.steps()
        link = roi_table_panel.step_link
        link.set_selected([steps[i].ref for i in sorted(now) if i < len(steps)])
        if added and not from_table and added[0] < len(steps):
            link.reveal(steps[added[0]].ref)

    def on_table(refs: object) -> None:
        nonlocal from_table
        position = {step.ref: i for i, step in enumerate(plan.steps())}
        from_table = True
        try:
            sensorgram_panel.select_plan_steps(sorted(position[ref] for ref in refs if ref in position))  # type: ignore[attr-defined]
        finally:
            from_table = False

    sensorgram_panel.plan_steps_selected.connect(on_bar)
    roi_table_panel.step_link.selected.connect(on_table)

    def apply() -> None:
        settings = sensorgram_panel.plan_bar_settings()
        step_table.set_title_style(settings.text_mode, settings.separators)
        roi_table_panel.set_step_tint_alpha(settings.alpha)

    sensorgram_panel.plan_bar_settings_changed.connect(apply)
    apply()
    bulk = sensorgram_panel.bulk_controls()  # the S_bulk fit's weighting (2026-11-12): chosen in the Sensorgram, used by the table's S_bulk column
    bulk.weighting_changed.connect(step_table.set_bulk_weighting)
    step_table.set_bulk_weighting(bulk.weighting())


def _wire_quit_persistence(
    window: QMainWindow,
    m: _Modules,
    writer: SettingsWriter,
    ui_state: UiStateStore,
    layout_preset_manager,
) -> None:
    # Parented now that there is a window to own it, so it dies with the
    # window rather than living on as an orphan QObject holding a timer.
    m.session_autosave.setParent(window)
    # On the application, not on `closeEvent`: the same reasoning ImagePanel
    # documents for its render thread - `closeEvent` reaches only top-level
    # windows, and `aboutToQuit` is where a normal quit actually arrives.
    # Unsaved edits inside the debounce window would otherwise be lost every
    # time the app is closed within 2.5 s of the last edit.
    app = QApplication.instance()
    if app is None:
        return
    app.aboutToQuit.connect(m.session_autosave.flush)
    app.aboutToQuit.connect(m.session_wiring.release_lock)  # after the last save: another copy of the app may open the session now

    def _persist_on_quit() -> None:
        ui_state.flush()
        # Window geometry/state and layout-preset blobs only make sense
        # to capture here, at quit - unlike theme/last-dataset
        # above, there is no single "the user just changed this" moment
        # to write on; every dock drag would otherwise mean a write.
        writer.persist(
            main_window_geometry=base64.b64encode(bytes(window.saveGeometry())).decode("ascii"),
            main_window_state=base64.b64encode(
                bytes(window.saveState(DOCK_LAYOUT_STATE_VERSION))
            ).decode("ascii"),
            layout_presets={
                name: base64.b64encode(bytes(blob)).decode("ascii")
                for name, blob in layout_preset_manager.custom_blobs().items()
            },
            active_layout_preset=layout_preset_manager.current(),
        )

    app.aboutToQuit.connect(_persist_on_quit)


def _auto_reopen_last_dataset(dataset: DatasetModule, settings: AppSettings, startup: StartupTracker | None = None) -> None:
    """Auto-reopen the last dataset (2026-09-26, on by default - see the
    "Reopen Last Dataset on Launch" toggle). Safe on a fresh/test
    `AppSettings()` (no `on_settings_changed` given): `last_dataset_folder`
    is `None` until a real settings file has actually recorded one, so
    this is a no-op for every existing zero-argument caller.

    `startup` (2026-10-24) is the status-bar "Starting up" entry: started here, only when a
    dataset is really being reopened, and ended by the tracker itself once everything is loaded."""
    if not (settings.auto_reopen_last_dataset and settings.last_dataset_folder):
        return
    last_folder = Path(settings.last_dataset_folder)
    if last_folder.is_dir():
        if startup is not None:
            startup.start()
        try:
            dataset.load_dataset_from_folder(last_folder)
        except RuntimeError:
            logger.exception("Could not auto-reopen the last dataset at %s", last_folder)
            if startup is not None:
                startup.fail(f"could not reopen {last_folder.name}")
    else:
        logger.info("Last dataset folder %s no longer exists - skipping auto-reopen", last_folder)


_fallback_log_ring: RingBufferHandler | None = None


def _log_ring() -> tuple[RingBufferHandler, LogSystem | None]:
    """The ring buffer the Log panel reads. Normally the one `main()` configured; a
    window built without `configure_logging` (tests, embedding) gets a private ring
    attached to the root logger once, so the panel still works (without a log file)."""
    global _fallback_log_ring
    system = current_log_system()
    if system is not None:
        return system.ring, system
    if _fallback_log_ring is None:
        _fallback_log_ring = RingBufferHandler()
        logging.getLogger().addHandler(_fallback_log_ring)
    return _fallback_log_ring, None


APP_TITLE = "LSPRimaging Evaluation"  # the name the About dialog and the citation use


def _wire_about(window: QMainWindow, help_menu: QMenu) -> None:
    """Help -> About, the last Help entry: the version, how to cite the software and its licence. The dialog is shared by the apps
    (`lspr_ui.about_dialog`); the wording comes from `lspr_core.citation`."""
    help_menu.addSeparator()
    give_persistent_icon(help_menu.addAction(f"&About {APP_TITLE}...", lambda: _show_about(window)), "about")


def _show_about(window: QMainWindow) -> None:
    show_about_dialog(
        window,
        title=f"About {APP_TITLE}",
        app_line=f"{APP_TITLE} {APP_VERSION}",
        description="Evaluation of LSPR imaging data: ROIs, masks, chromatic correction and sensorgrams.",
        citation=citation_text(APP_TITLE, APP_VERSION),
        acknowledgement=ACKNOWLEDGEMENT_REQUEST,
        license_line=f"{LICENSE_NAME}, Copyright (c) 2026 Tomáš Lednický. Free to use, also commercially.",
        notice_url=NOTICE_URL,
        disclaimer=DISCLAIMER_POINTS,
    )


def _wire_log_console(window: QMainWindow, help_menu: QMenu, ui_state: UiStateStore, image_panel: ImagePanel | None = None) -> PanelContainer:
    """Help -> Log Console (Ctrl+Shift+L) and Help -> Open Log Folder (2026-10-14,
    docs/logging_design_2026-10-14.md). The Log panel is a normal dock, created floating
    and hidden, and deliberately not part of the workspace panels: it is not among the View
    menu's panel entries, Show/Hide all, or the layout presets (those take explicit dicts of docks).
    Created before the window state is restored so its saved position comes back too."""
    ring, system = _log_ring()
    panel = LogPanel(ring, system, ui_state)
    if image_panel is not None:
        image_panel.playback_changed.connect(panel.set_busy)  # refresh slowly while Play runs
    dock = PanelContainer("Log", panel, window)
    dock.setObjectName("LogConsolePanel")
    window.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, dock)
    dock.setFloating(True)
    dock.resize(1000, 460)
    dock.hide()
    toggle = dock.toggleViewAction()
    toggle.setText("Log Console")
    give_persistent_icon(toggle, "log")
    bind_action(toggle, "help.log_console", context=Qt.ShortcutContext.ApplicationShortcut)
    toggle.setToolTip("Show the application log: messages, timings and errors.")
    help_menu.addAction(toggle)
    folder_action = give_persistent_icon(help_menu.addAction("Open Log Folder"), "folder")
    folder_action.setEnabled(system is not None)
    folder_action.triggered.connect(panel.open_log_folder)
    return dock


def build_main_window(
    initial_settings: AppSettings | None = None,
    on_settings_changed: Callable[[AppSettings], None] | None = None,
    progress: Callable[[str], None] | None = None,
) -> QMainWindow:
    """Construct every rewrite module and wire the panels to them, per the
    module boundaries in CLAUDE.md / sketch §7. No module reaches into
    another's internals here - this function only connects the public,
    already-defined constructor seams. It is a sequence of named steps; each
    step lives in its own function above (split from one 630-line function,
    2026-10-07, with no behaviour change).

    **`initial_settings`/`on_settings_changed` (2026-09-26)** - the app-level
    settings layer (`storage/app_settings.py`): last dataset, theme, window
    geometry, layout presets. Injected the same way `SessionAutosave` takes callables instead of reading global state
    directly - `main()` is the only real caller that passes a loaded
    `AppSettings` and a callback that actually writes to disk; every
    existing test that calls `build_main_window()` with no arguments keeps
    doing zero settings-file I/O and no auto-reopen (`AppSettings()`'s
    defaults have `last_dataset_folder=None`, so the auto-reopen guard
    is always a no-op without a real settings file behind it).

    **`progress` (2026-10-24)**: called with a short message at the main steps (the launch screen shows it, `launch.py`). Every step is
    also timed (`app.build_stage` DEBUG events, `stages.done(...)` below): add a `done` after a new step that may be slow."""
    stages = StageClock(progress)
    settings = initial_settings if initial_settings is not None else AppSettings()
    writer = SettingsWriter(settings, on_settings_changed)

    # Applied before any panel is constructed - several read `get_active_
    # theme()` at construction time (e.g. `DatasetFolderRow`), so the right
    # theme has to already be active, not just switched on afterward.
    theme_obj = LSPRI_BRIGHT_THEME if settings.theme == "bright" else LSPRI_DARK_THEME
    set_active_theme(theme_obj)
    app_for_theme = QApplication.instance()
    if app_for_theme is not None:
        apply_app_theme(app_for_theme, theme_obj)

    # Small UI choices (toggles, picks, Export options...) - panels/ui_state.py.
    ui_state = UiStateStore(settings.ui_state, on_changed=lambda values: writer.persist(ui_state=values))
    apply_saved_perf_preferences(ui_state)  # parallel work: automatic / fixed number, cores kept free, low priority (perf_setup.py)
    stages.done("theme and saved settings", "Creating the modules...")

    m = _build_modules()
    # The cube unit (number / start time) is one app-wide display choice, remembered across restarts.
    saved_cube_mode = read(ui_state, CUBE_DISPLAY_MODE)
    if saved_cube_mode in ("cube", "time"):
        m.cube_display.set_mode(str(saved_cube_mode))
    m.cube_display.mode_changed.connect(lambda _mode: ui_state.set(CUBE_DISPLAY_MODE.key, m.cube_display.mode()))
    # A Highlight range selected against one dataset's intensity scale is
    # meaningless for whatever gets opened next.
    m.dataset.dataset_cleared.connect(m.highlight_range.clear_range)
    # Remembers the last-opened dataset for the next launch's auto-reopen
    # (see the end of this function) - a dataset open is already a
    # deliberate, infrequent action, so this writes immediately rather than
    # going through the session autosave's debounce. Connected *before* the
    # highlight-range restore below, which records `last_dataset_folder`
    # alongside the range it puts back.
    m.dataset.dataset_loaded.connect(lambda ds: writer.persist(last_dataset_folder=str(ds.home)))
    stages.done("modules", "Building the Image panel...")

    image_panel = _build_image_panel(m, ui_state, theme_obj)
    _wire_highlight_range_persistence(m, ui_state, settings)
    _wire_display_range_persistence(m, ui_state, settings, image_panel)
    m.scan_results.set_start_gate(ImageFirst(image_panel.image_work_pending).should_wait)  # the out-of-date check starts after the image and its neighbour planes
    stages.done("Image panel", "Building the panels...")
    histogram_panel = _build_histogram_panel(m, image_panel, ui_state)
    image_panel.restore_ui_state(ui_state)
    histogram_panel.restore_ui_state(ui_state)
    stages.done("Histogram panel")
    try:
        m.mask_scope.set_scope(MaskScope(ui_state.get(MASK_SCOPE.key)))
    except ValueError:  # nothing saved yet
        pass
    m.mask_scope.choice_changed.connect(lambda scope: ui_state.set(MASK_SCOPE.key, scope.value))
    roi_table_panel = RoiTablePanel(m.roi_toolbox, m.selection, m.geometry, edit_target=image_panel.edit_target,
        display_style=image_panel.roi_display, step_table=m.step_table,
    )
    roi_table_panel.restore_ui_state(ui_state)
    image_panel.roi_edit_running.connect(roi_table_panel.set_edit_running)  # no table rebuild in the middle of a ROI drag (2026-11-19)
    spectra_panel = SpectraPanel(m.scan_results, m.roi_toolbox, m.selection, m.analysis_settings, live=m.analysis_live, spectral=m.spectral)
    spectra_panel.restore_ui_state(ui_state)
    sensorgram_panel = SensorgramPanel(
        m.scan_results, m.roi_toolbox, m.dataset, m.selection, m.analysis_settings, m.cube_display, image_busy=image_panel.render_pending,
        live=m.analysis_live, mask=m.mask, experiment_plan=m.experiment_plan, trace_store=m.trace_store, axis=m.sensorgram_axis, line_order=m.line_order, plot_axes=m.plot_axes,
    )
    if sensorgram_panel.bulk_overlays().actions is not None:  # the table waits while a plan boundary or step is dragged: it reformatted ~42 000 cells per mouse move (2026-11-29)
        sensorgram_panel.bulk_overlays().actions.drag_running.connect(roi_table_panel.set_edit_running)
    sensorgram_panel.restore_ui_state(ui_state)
    # During Play the Sensorgram cursor marks the frame on screen and moves first, so image and cursor reach the screen in one repaint.
    image_panel.playback_changed.connect(sensorgram_panel.follow_play)
    image_panel.play_frame_showing.connect(sensorgram_panel.show_play_frame)
    image_panel.play_frame_shown.connect(sensorgram_panel.repaint_after_play_frame)  # the cursor strip, just before the image view repaints
    _follow_plan_bar(sensorgram_panel, m.step_table, roi_table_panel, m.experiment_plan)  # the table's step columns are titled and coloured as the Sensorgram's plan bar titles and colours its steps
    app_instance = QApplication.instance()
    if app_instance is not None:  # after the panels' own shutdowns (connected in their constructors): nothing may still be fitting when the helper process ends
        app_instance.aboutToQuit.connect(m.trace_store.shutdown)
    spectra_panel.set_fit_pool(sensorgram_panel.fit_pool())  # Spectra fits in the same helper process (never competing with the window)

    def export_context() -> tuple[Path | None, dict[str, object]]:
        """For the plots' export buttons: the dialogs open where the last export was saved (remembered across launches) while that folder exists,
        else in `<session>/exports` (made on first use); the record names the dataset and session."""
        session_root = m.session_autosave.root()
        dataset_home = m.dataset.dataset_home()
        last = read(ui_state, PLOT_EXPORT_FOLDER)
        if last and Path(str(last)).is_dir():
            folder: Path | None = Path(str(last))
        else:
            folder = None if session_root is None else Path(session_root) / "exports"
        return (
            folder,
            {"dataset": None if dataset_home is None else str(dataset_home), "session": None if session_root is None else str(session_root)},
        )

    def remember_export_folder(folder: Path) -> None:
        ui_state.set(PLOT_EXPORT_FOLDER.key, str(folder))

    def remember_export_format(kind: str) -> None:
        ui_state.set(PLOT_EXPORT_FIGURE_FORMAT.key, kind)

    # Every plot's export button gets the same context: where its dialog opens, what the record names, the remembered figure format.
    plot_export_args = (export_context, remember_export_folder, lambda: str(read(ui_state, PLOT_EXPORT_FIGURE_FORMAT)), remember_export_format)
    signal_map_export = _wire_signal_map(m, image_panel, ui_state)
    for button in (
        sensorgram_panel.export_button, spectra_panel.export_button, histogram_panel.export_button(), roi_table_panel.export_button, signal_map_export,
        image_panel.image_export,  # right-click on the image > Export image with overlays...
    ):
        button.set_context(*plot_export_args)
    stages.done("ROI table, Spectra and Sensorgram panels", "Assembling the window...")

    window = QMainWindow()
    window.setWindowTitle(version_string())
    window.resize(1400, 900)
    plot_modules = {
        "roi_toolbox": m.roi_toolbox, "experiment_plan": m.experiment_plan, "step_table": m.step_table, "line_order": m.line_order, "plot_axes": m.plot_axes,
    }
    window.bulk_plot = wire_bulk_plot(window, sensorgram_panel, ui_state, plot_export_args, **plot_modules)  # (kept for tests)
    window.lbl_plot = wire_lbl_plot(window, sensorgram_panel, ui_state, plot_export_args, **plot_modules)
    window.column_plot = wire_column_plot(window, roi_table_panel, m.selection, m.step_table, m.line_order, m.plot_axes, ui_state, plot_export_args)  # the ROI table's selected columns as a graph
    # Qt's default dock options include AllowTabbedDocks, which is what let
    # a plain drag of one panel's title bar onto another's create a tab
    # group interactively - the exact behavior the maintainer asked to
    # remove (2026-09-27), not just the one `tabifyDockWidget` call this
    # function used to make in code. AnimatedDocks/AllowNestedDocks are
    # Qt's other two defaults, kept so ordinary dragging and the nested
    # Image/Histogram/ROI-table split tree built below still work; leaving
    # AllowTabbedDocks out means dropping a panel onto another's center now
    # simply isn't offered as a target - only the split zones are.
    window.setDockOptions(QMainWindow.DockOption.AnimatedDocks | QMainWindow.DockOption.AllowNestedDocks)
    menus = _build_menu_bar(window)
    file_actions = _wire_file_menu(menus.file, window, m, ui_state)
    sensorgram_panel.bulk_controls().ri_requested.connect(lambda: file_actions.manager.present("plan"))  # S_bulk pop-up's "Refractive indices..." link
    attach_to_menu_bar(window.menuBar(), m.dataset)  # dataset path, type / size / cubes, and the Time / Plan checks
    startup = _build_startup_tracker(m, image_panel, spectra_panel, sensorgram_panel)
    _wire_startup_calculation(startup, roi_table_panel, m.analysis_scan.start_pool)
    wire_file_stats_after_startup(m.dataset, startup, ui_state)
    data_checks = _wire_data_checks(window, m, sensorgram_panel, ui_state)
    position = _wire_position_check(window, m, image_panel.position_group, ui_state, sensorgram_panel)
    check_presenters = (data_checks, position, position.effect)  # Estimate effect is a task of its own (status bar, Stop)
    _build_status_bar(window, m, file_actions, image_panel, roi_table_panel, spectra_panel, sensorgram_panel, startup, check_presenters)
    m.session_prompts.attach(window, window.statusBar(), (menus.edit, file_actions.import_menu, file_actions.export_menu))  # menus that change a session
    _wire_analysis_scan(m, image_panel.analysis_tab, ui_state)
    _wire_session_carry_prompt(window, m)
    _wire_edit_menu(menus.edit, window)
    stages.done("menus and status bar")
    panel_docks = build_dock_layout(window, image_panel, histogram_panel, roi_table_panel, spectra_panel, sensorgram_panel)
    stages.done("dock layout")

    def _open_zarr_export() -> None:  # File > Export > Dataset as OME-Zarr...: bring the Image panel forward on its OME-Zarr tab
        panel_docks["Image"].show()
        panel_docks["Image"].raise_()
        image_panel.open_export_tab()

    file_actions.export_zarr_action.triggered.connect(_open_zarr_export)
    wire_help_menu(menus.help, window, ui_state)  # Getting started, Keyboard shortcuts: the first Help entries
    log_dock = _wire_log_console(window, menus.help, ui_state, image_panel)
    _wire_about(window, menus.help)  # after the other Help entries: it is the last one
    stages.done("Log console")
    # A display panel does no work while its dock is hidden (closed, behind a tab, window minimised) and
    # catches up once when it is shown again (panels/visibility_gate.py).
    for dock_name, hidden_aware_panel in (("Histogram", histogram_panel), ("ROI / Groups", roi_table_panel), ("Spectra", spectra_panel),
                                             ("Sensorgram", sensorgram_panel)):
        panel_docks[dock_name].visibilityChanged.connect(hidden_aware_panel.set_panel_visible)
    _wire_check_follows_displays(m.scan_results, {name: panel_docks[name] for name in ("Spectra", "Sensorgram")})

    # View menu, top to bottom (the order of these calls is the menu order):
    # Show/Hide all + one checkable, Ctrl+1..5-shortcut toggleViewAction()
    # per dock (panels/panel_visibility.py) - the recovery path a
    # closed-and-lost panel had no way back from before this (found
    # 2026-09-27: an undocked panel, once lost, had no fix short of
    # restarting) - then Panel Presets (wire_view_menu below), then Theme.
    # Until 2026-10-19 the panels sat in a "Panels" submenu under Theme.
    wire_panel_visibility_menu(menus.view, panel_docks)

    # Named panel presets (design doc §5). A never-customized preset is
    # not applied at startup - every dock stays visible until the user picks
    # one. A preset slot that *was* customized and saved does get its real
    # geometry back, but only via the raw `window.restoreState()` call in
    # `restore_window_state` (the most recent on-screen arrangement,
    # whichever preset produced it) - not by re-`apply()`-ing the preset
    # itself, which would restore that slot's own blob from whenever it was
    # last explicitly saved, possibly older. (Applying a preset when the
    # Workflow stage changed went with the Workflow panel, 2026-11-11.)
    layout_preset_manager = wire_view_menu(menus.view, window, dict(panel_docks), state_version=DOCK_LAYOUT_STATE_VERSION)
    wire_theme_menu(menus.view, window, initial_theme=settings.theme, on_theme_changed=lambda name: writer.persist(theme=name))
    stages.done("View menu and layout presets")
    restore_window_state(window, settings, panel_docks, layout_preset_manager)
    ensure_floating_panels_on_screen({"Log": log_dock}, window)
    stages.done("saved window layout")

    # Edit -> Preferences...: reopen-last-dataset, the overlay cache size and the rest of the app-wide settings (2026-10-19;
    # they were in the Options menu, which is gone).
    wire_preferences(
        menus.edit, window, image_panel, writer, ui_state,
        apply_ri_settings=lambda wavelength_nm, age_days: _apply_ri_settings(m, file_actions, wavelength_nm, age_days),
    )

    _wire_quit_persistence(window, m, writer, ui_state, layout_preset_manager)
    stages.done("preferences and quit wiring", "Opening the last dataset...")
    _auto_reopen_last_dataset(m.dataset, settings, startup)
    if m.dataset.is_loading():  # a dataset is being reopened, so a Sensorgram fit will be asked for: the helper process starts in parallel
        sensorgram_panel.start_helper_early()
    apply_windows_titlebar_color(window, theme_obj)
    stages.done("dataset reopen start and title bar")
    stages.finish()
    return window


_GC_SUMMARY_MS = 5000

# Qt keeps the plots' cached items (axes with their grid, the Sensorgram's plan bar and step table) as screen-sized pictures
# in one shared pixmap cache, 10 MB by default. One axis of a 2400 x 1000 px plot is ~9 MB, so on a large screen the pictures
# pushed each other out at every frame of Play and were all drawn again (91 vs 10 ms per cursor move, offscreen, 2026-11-11;
# ~26 % of the GUI thread in Play). A limit, not an allocation: memory is used only by pictures actually cached.
_PIXMAP_CACHE_KB = 256 * 1024


def main(app: QApplication | None = None, splash: LaunchSplash | None = None) -> None:
    """`app` / `splash`: `src/main.py` creates the QApplication and the launch screen first, so the screen is up while the
    modules above are imported; `splash` is closed once the window is shown. Both default to None (own QApplication, no screen)."""
    system = configure_logging(app_version=version_string())
    apply_switch_interval()  # before any worker thread exists; see gil_tuning.py
    if app is None:
        set_windows_app_user_model_id(APP_ID_LSPRI_EVALUATION)  # before any window; `src/main.py` does it for the launch-screen start
        configure_opengl_surface()  # before the QApplication, as `src/main.py` does (opengl_surface.py)
        apply_saved_resolution()  # likewise (display_options.py)
        app = QApplication(sys.argv)
    QPixmapCache.setCacheLimit(max(QPixmapCache.cacheLimit(), _PIXMAP_CACHE_KB))
    if splash is not None:
        splash.show("Starting...")
    log_event(
        logger, "app.start", logging.INFO,
        version=version_string(), log_file=str(system.log_path),
        screens=len(app.screens()), platform=sys.platform,
    )
    quit_clock = QuitClock()  # the marks of the close (quit_timing.py); its first slot is the first aboutToQuit slot
    quit_clock.connect_start(app)
    if system.gc_trace is not None:  # one `gc.summary` DEBUG record per 5 s of garbage-collector activity (applog/gc_trace.py)
        gc_timer = QTimer(app)
        gc_timer.setInterval(_GC_SUMMARY_MS)
        gc_timer.timeout.connect(system.gc_trace.flush)
        gc_timer.start()
        app.aboutToQuit.connect(system.gc_trace.flush)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName("LSPRi Evaluation")
    app.setApplicationVersion(version_string())
    app.setWindowIcon(app_icon())

    initial_settings = load_app_settings()
    runtime = install_perf_runtime(initial_settings.ui_state)  # learned worker counts + saved choices; never in tests (perf_setup.py)
    log_event(logger, "perf.machine", logging.INFO, machine=runtime.probe().describe(), fingerprint=runtime.last_system().fingerprint())
    window = build_main_window(initial_settings, on_settings_changed=save_app_settings, progress=splash.show if splash is not None else None)
    window.long_lived_objects.switch_on()  # never in tests (gc_freeze.py)
    window.scan_results_module.use_check_process(CheckProcess())  # the scan file's check in a process of its own; tests keep it on a thread
    # Scan workers kept ready between scans (the only mode since 2026-12-04, analysis/scan_pool.py); started once the app has loaded
    # (`_wire_startup_calculation`), closed after IDLE_CLOSE_SECONDS without a scan. Tests keep Normal: no worker processes in a test window.
    window.analysis_scan_task.set_mode(MODE_PERFORMANCE, start_pool=False)
    window.show()
    if splash is not None:
        splash.finish(window)
    hide_windows_when_quitting(app)  # after the slots that save the window state; before the teardown (a ghost window frame was left on screen, 2026-11-29)
    quit_clock.connect_end(app)  # last slot: runs after the others connected so far
    start_gui_stall_watchdog(app, system)  # one `gui.stall` record per GUI-thread block over 300 ms (applog/gui_stall.py)
    exit_code = app.exec()
    quit_clock.exec_returned()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
