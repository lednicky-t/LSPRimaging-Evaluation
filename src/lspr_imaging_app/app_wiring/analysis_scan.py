"""The Image panel's Analysis tab (Update / Complete scan / Scan file) wired to the scan task and the results module
."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices

from ..analysis.scan_file_line import ScanFileLine
from ..analysis.scan_scope import RoiScope, roi_scope
from ..analysis.scan_store import FILE_NAME as SCAN_FILE_NAME
from ..panels.image.analysis_tab import AnalysisTab
from ..panels.sensorgram.scan_file_header import ScanFileHeader
from ..panels.ui_state import UiStateStore
from ..selection.frame_range import in_bounds
from ..storage.session_index import session_dir_for
from ..storage.ui_state_keys import SCAN_FOLLOW_RANGE, read
from .modules import AppModules, analysis_scan_source
from .owned_connections import connect_while_alive


def wire_analysis_scan(m: AppModules, row: AnalysisTab, ui_state: UiStateStore, scan_header: ScanFileHeader | None = None) -> None:
    """The Image panel's Analysis tab (Update / Complete scan / Scan file) and the scan task: the tab only emits requests and shows text; this
    decides where the file goes, starts the task on the GUI thread and turns its outcome into the tab's status line, and tells the Update button
    how many cubes are out of date for the selected ROIs (`ScanResultsModule.stale_cubes(roi_ids)`). ``scan_header`` (the Sensorgram's
    title row): the same read of the file's facts, again after every scan (a conversion is part of one).
    The worker processes kept ready between scans (Performance mode, the only one) are switched on by `main()` and started by
    `app_rewrite._wire_startup_calculation` once the application has finished starting up; a bare window (tests) keeps Normal, so no processes start there.
    `ui_state` remembers the menu tick "Follow the cube range".
    Every function here that touches the tab is connected with `connect_while_alive`: the modules can outlive the tab, and a late signal (a
    staleness check answering after the window closed) must not reach a deleted widget."""

    def on(signal, slot) -> None:
        connect_while_alive(row, signal, slot)

    row.set_follow_range(bool(read(ui_state, SCAN_FOLLOW_RANGE)))
    row.bind_live(m.analysis_live)  # not remembered: a pause is a working state, the app always starts live
    m.analysis_scan.pool_state_changed.connect(row.set_pool_state)  # a bound method of the tab: delivered on the GUI thread

    def scan_file() -> Path | None:
        home, session_id = m.dataset.dataset_home(), m.session_coordinator.active_session_id()
        if home is None or session_id is None:
            return None
        return session_dir_for(home, session_id) / "analysis" / SCAN_FILE_NAME

    # the scan file is read on a thread (analysis/scan_file_line.py); its facts also go to the Sensorgram's header
    scan_line = ScanFileLine(row.set_status, scan_file, parent=row, on_facts=scan_header.show_facts if scan_header is not None else None)

    def show_saved_scan(*_args: object) -> None:
        scan_line.show(scan_file())
        refresh_file_button()

    def refresh_header(*_args: object) -> None:  # the facts only: the status keeps the scan's own message
        if scan_header is not None:
            scan_line.show(scan_file(), status=False)

    if scan_header is not None:
        on(m.dataset.dataset_cleared, refresh_header)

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
        on(changed, show_scope)
    show_scope()

    def finished(_task_id: str, outcome: str, message: str) -> None:
        if outcome == "cancelled":
            row.set_status(message or "Stopped. Cubes that were finished are saved; run again to continue.", announce=True)
        else:
            row.set_status(message, announce=True)
        refresh_file_button()
        refresh_header()  # size and cubes saved changed (also after a stop or a failure: finished cubes are saved)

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

    on(results.staleness_changed, show_out_of_date)
    on(results.results_changed, show_out_of_date)
    on(m.selection.range_changed, show_range)
    for changed in (m.selection.roi_selection_changed, m.roi_toolbox.links_changed):  # the face is about the selected ROIs
        on(changed, show_out_of_date)
    row.follow_range_toggled.connect(follow_changed)
    show_range()
    # Anything that can change a stored number: look again at which cubes are out of date (debounced, off the GUI thread).
    # Formula / fit / metric settings are deliberately not here: they never make a stored cell stale.
    for changed in (
        m.geometry.geometry_changed, m.mask.mask_changed, m.corrections.transform_changed, m.background.background_model_changed,
        m.roi_toolbox.geometry_changed, m.roi_toolbox.roi_ids_renumbered, m.frame_roles.roles_changed,
    ):
        on(changed, inputs_changed)
    # A link, an unlink, a role change or a restored session changes which stored numbers a sample is measured against, never a stored number:
    # the display's view is made again from what is stored, so no check and no scan.
    m.roi_toolbox.links_changed.connect(lambda *_args: results.request_pairing())
    # Deleted or renumbered ROIs: the file keeps the old numbers until Update, so a number that now names another ROI must show nothing
    m.roi_toolbox.roi_ids_renumbered.connect(lambda *_args: results.request_pairing_after_renumbering())
    row.run_requested.connect(run)
    row.stop_requested.connect(m.analysis_scan.cancel)
    m.analysis_scan.running_changed.connect(row.set_running)
    on(m.analysis_scan.task_finished, finished)
    on(m.analysis_scan.failed, lambda message: row.set_status(message, announce=True))
    row.open_folder_requested.connect(open_scan_folder)
    on(results.results_changed, refresh_file_button)  # a scan file came, was reloaded or went
    on(m.dataset.dataset_cleared, refresh_file_button)
    on(m.session_coordinator.active_session_changed, show_saved_scan)
    show_saved_scan()
