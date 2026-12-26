"""`AppModules`: every module the main window is built from, in one frozen record (made by `app_rewrite._build_modules`), so the
wiring functions take one argument instead of a dozen. Also `analysis_scan_source`, what an analysis scan reads from those modules.

Lives in `app_wiring/` (below `app_rewrite.py`) so the wiring modules here can name the type.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..analysis import AnalysisSettingsModule
from ..analysis.live_state import AnalysisLiveModule
from ..analysis.scan_jobs import FrameTableCache, ScanSource, source_from_modules
from ..analysis.scan_results import ScanResultsModule
from ..analysis.scan_task import ScanTask
from ..analysis.trace_store import TraceStore
from ..dataset import DatasetModule
from ..image_tools import ActiveToolModule, BackgroundModule, ChromaticModule, GeometryModule, MaskModule, MaskScopeModule
from ..image_tools.chromatic_auto_task import ChromaticAutoDetect
from ..image_tools.corrections.module import CorrectionsModule
from ..image_tools.mask.mask_pointers import MaskPointersModule
from ..image_tools.mask_scan_task import TransientScanTask
from ..panels.session_prompts import SessionPrompts
from ..roi import RoiToolbox
from ..roi_geometry_sync import RoiGeometrySync
from ..selection import AreaSelectionModule, CubeDisplayModule, HighlightRangeModule, ReferenceFrameModule, SelectionModule
from ..selection.data_checks_module import DataChecksModule
from ..selection.experiment_plan_module import ExperimentPlanModule
from ..selection.frame_roles_module import FrameRolesModule
from ..selection.lbl_fit_module import LblFitModule
from ..selection.plot_axes_module import PlotAxesModule
from ..selection.plot_line_order_module import PlotLineOrderModule
from ..selection.position_check_module import PositionCheckModule
from ..selection.reference_auto_task import ReferenceAutoFind
from ..selection.sensorgram_axis import SensorgramAxis
from ..selection.signal_map_module import SignalMapModule
from ..selection.spectral_correction_module import SpectralCorrectionModule
from ..selection.step_table_module import StepTableModule
from ..storage.session_autosave import SessionAutosave
from ..storage.session_carry_task import SessionCarry
from ..storage.session_coordinator import SessionCoordinator
from ..storage.session_load_task import SessionLoadTask
from .session import SessionParts, SessionWiring


@dataclass(frozen=True)
class AppModules:
    """Every module `build_main_window` constructs, in one place (the single 630-line function was split by what it wires)."""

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
    lbl_fit: LblFitModule  # the LbL fit of every ROI (the table's S0 column, the Signal map); its options are a session value
    data_checks: DataChecksModule  # the Sensorgram's data-quality checks (report, run, whether it is current)
    position_check: PositionCheckModule  # the Image panel's position check
    signal_map: SignalMapModule  # the Image panel's signal map (ROIs coloured by the step table's numbers)
    session_parts: SessionParts  # the modules a session is made of, as the session wiring takes them (app_wiring/session.py)
    session_wiring: SessionWiring  # what the session wiring leaves for later (the session lock, released at quit)
    session_prompts: SessionPrompts  # the session's questions and messages, the editing pause while it loads, the "not saved" mark
    frame_cache: FrameTableCache | None = None  # the snapshot's per-frame tables, kept between snapshots (analysis/scan_jobs.py)


def analysis_scan_source(m: AppModules) -> ScanSource:
    """What an analysis scan reads from the live modules (``analysis/scan_jobs.py``). Call on the GUI thread and hand the result to
    ``m.analysis_scan.start(...)``, which snapshots it before the task thread starts."""
    return source_from_modules(
        dataset=m.dataset, frame_roles=m.frame_roles, roi_toolbox=m.roi_toolbox, geometry=m.geometry, background=m.background,
        chromatic=m.corrections, mask=m.mask, records=m.dataset.record_map(), frame_cache=m.frame_cache,
    )
