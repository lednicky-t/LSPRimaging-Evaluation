"""The main window's status bar: the app-wide task indicator every long task reports to (progress, finish, Cancel) and the
transient messages of the modules and panels.

A new long task joins here with three connects: its `task_progress` -> report, its `task_finished` -> finish, and a row in `cancel_by_task`.
"""

from __future__ import annotations

from PyQt6.QtWidgets import QApplication, QMainWindow, QStatusBar

from ..analysis.scan_task import TASK_ID as ANALYSIS_SCAN_TASK_ID
from ..dataset.module import EXPORT_TASK_ID as ZARR_EXPORT_TASK_ID, LOAD_TASK_ID as DATASET_LOAD_TASK_ID
from ..dataset.package_task import TASK_ID as PACKAGE_TASK_ID
from ..dataset.session_search_task import TASK_ID as SESSION_SEARCH_TASK_ID
from ..gc_freeze import LongLivedObjects
from ..image_tools.chromatic_auto_task import TASK_ID as CHROMATIC_TASK_ID
from ..image_tools.mask_auto_task import TASK_ID as AUTO_MASK_TASK_ID
from ..image_tools.mask_export_task import TASK_ID as MASK_EXPORT_TASK_ID
from ..image_tools.mask_scan_task import TASK_ID as SCAN_TASK_ID
from ..panels.feature_map_task import TASK_ID as FEATURE_MAP_TASK_ID
from ..panels.file_menu import FileMenu
from ..panels.image import ImagePanel
from ..panels.image.auto_transforms import TASK_ID as AUTO_ROTATE_TASK_ID
from ..panels.roi_table import RoiTablePanel
from ..panels.roi_table.panel import TASK_ID as ROI_TABLE_TASK_ID
from ..panels.sensorgram import SensorgramPanel
from ..panels.sensorgram.panel import TASK_ID as SENSORGRAM_TASK_ID
from ..panels.spectra import SpectraPanel
from ..panels.spectra.panel import TASK_ID as SPECTRA_TASK_ID
from ..panels.panel_task import PanelTask
from ..panels.task_indicator import TaskIndicator
from ..selection.reference_auto_task import TASK_ID as REFERENCE_TASK_ID
from ..selection.ri_file_look_task import TASK_ID as RI_FILE_LOOK_TASK_ID
from ..startup_tracker import STARTUP_TASK_ID, StartupTracker
from ..storage.session_carry_task import TASK_ID as SESSION_CARRY_TASK_ID
from ..storage.session_load_task import TASK_ID as SESSION_LOAD_TASK_ID
from ..storage.session_parts_task import TASK_ID as SESSION_PARTS_TASK_ID
from .modules import AppModules

LBL_FIT_TASK_ID = "lbl_fit"


def build_status_bar(
    window: QMainWindow,
    m: AppModules,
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
    image_panel.tab_tools.auto_transforms.task_progress.connect(task_indicator.report)
    image_panel.tab_tools.auto_transforms.task_finished.connect(task_indicator.finish)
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
    session_parts = file_actions.session_parts  # File -> Import -> Session Parts...: its jobs, its Keep / Revert strip, its messages
    session_parts.importer.task.task_progress.connect(task_indicator.report)
    session_parts.importer.task.task_finished.connect(task_indicator.finish)
    session_parts.status_message.connect(lambda text: status_bar.showMessage(text, 15000))
    session_parts.attach(status_bar)
    QApplication.instance().aboutToQuit.connect(session_parts.importer.task.shutdown)
    roi_table_panel.task.task_progress.connect(task_indicator.report)  # the ROI table's step columns being calculated (fitting many ROIs)
    roi_table_panel.task.task_finished.connect(task_indicator.finish)
    lbl_task = PanelTask(LBL_FIT_TASK_ID, "LbL fit", window)  # the S0 column's fits (by themselves, in the background, while the column is shown)
    m.lbl_fit.started.connect(lbl_task.begin)
    m.lbl_fit.progress.connect(lbl_task.update)
    m.lbl_fit.finished.connect(lbl_task.end)
    lbl_task.task_progress.connect(task_indicator.report)
    lbl_task.task_finished.connect(task_indicator.finish)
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
        LBL_FIT_TASK_ID: m.lbl_fit.cancel,
        SESSION_LOAD_TASK_ID: m.session_load.cancel,
        RI_FILE_LOOK_TASK_ID: m.experiment_plan.ri_look.cancel,
        SESSION_SEARCH_TASK_ID: session_search.cancel,
        ZARR_EXPORT_TASK_ID: m.dataset.cancel_export,
        DATASET_LOAD_TASK_ID: m.dataset.cancel_load,  # ends at the load's next step
        SESSION_CARRY_TASK_ID: m.session_carry.cancel,
        PACKAGE_TASK_ID: packages.task.cancel,
        SESSION_PARTS_TASK_ID: session_parts.importer.task.cancel,
        CHROMATIC_TASK_ID: m.chromatic_auto.cancel,
        SCAN_TASK_ID: m.transient_scan.cancel,
        ANALYSIS_SCAN_TASK_ID: m.analysis_scan.cancel,
        AUTO_MASK_TASK_ID: image_panel.mask_auto.cancel,
        MASK_EXPORT_TASK_ID: image_panel.mask_export.cancel,
        FEATURE_MAP_TASK_ID: image_panel.feature_map.cancel,
        AUTO_ROTATE_TASK_ID: image_panel.tab_tools.auto_transforms.cancel,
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
    # while placing point 2), not an always-in-layout
    # text row under the Image panel with a permanent info icon there for
    # the *static* controls; the *live* per-gesture text belongs here, on
    # the same bar every other panel's transient status already uses.
    image_panel.tool_status_changed.connect(status_bar.showMessage)
    # Play shows its live fps on the bar; a finished task's result (kept until dismissed) would cover it.
    image_panel.playback_changed.connect(lambda playing: task_indicator.dismiss_result() if playing else None)
