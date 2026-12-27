"""The session's wiring: what is captured from the modules, how a loaded session is applied, what the autosave listens to, and what
happens when the active session changes.

The modules whose state is the session travel together as one `SessionParts`. Before, each of the four functions here took the same
14 modules as separate arguments, passed by position in five places; a module added to the session meant editing every one of those
lists in the same order. Now a new session module is one field of `SessionParts` plus its lines in `capture_session`,
`apply_parts` (and `MODULE_PARTS`) and `build_session_autosave`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer

from ..analysis import AnalysisSettingsModule
from ..applog import StageTimer
from ..dataset import DatasetModule
from ..frame_naming import FrameNamingScheme
from ..image_tools import BackgroundModule, ChromaticModule, GeometryModule, MaskModule
from ..image_tools.corrections.module import CorrectionsModule
from ..image_tools.mask.mask_pointers import MaskPointersModule
from ..pixel_grid import PixelGrid
from ..roi import RoiToolbox
from ..selection import SelectionModule
from ..selection.experiment_plan_module import ExperimentPlanModule
from ..selection.frame_roles_module import FrameRolesModule
from ..selection.module import keep_on_a_cube
from ..selection.lbl_fit_module import LblFitSettings
from ..selection.plot_axes_module import PlotAxesModule
from ..selection.plot_line_order_module import PlotLineOrderModule
from ..selection.spectral_correction_module import SpectralCorrectionModule
from ..storage import session_lock
from ..storage.session import SESSION_SCHEMA_VERSION, SessionState, is_newer_than_this_build, session_path
from ..storage.session_autosave import SessionAutosave
from ..storage.session_coordinator import SessionCoordinator
from ..storage.session_grid import GridMove
from ..storage.session_load_task import LoadedSession, SessionLoadTask
from ..storage.session_lock import LOCKED_NEW, LOCKED_READ_ONLY, LOCKED_TAKE_OVER, LockHolder
from ..undo import undo_manager

logger = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class SessionParts:
    """The modules whose state makes up a session (`storage/session.py` `SessionState`).

    Keyword-only, so every place that builds one names what it passes. The first seven are always there. Each of the others may be
    None: that part of the session is then not captured, not restored and not watched by the autosave. The app passes all of them;
    a test passes the parts it exercises; the session carry leaves two out on purpose (`carried_parts`)."""

    geometry: GeometryModule
    mask: MaskModule
    chromatic: ChromaticModule
    background: BackgroundModule
    roi_toolbox: RoiToolbox
    selection: SelectionModule
    analysis_settings: AnalysisSettingsModule
    frame_roles: FrameRolesModule | None = None
    mask_pointers: MaskPointersModule | None = None
    experiment_plan: ExperimentPlanModule | None = None  # the plan edits and the refractive-index table
    spectral: SpectralCorrectionModule | None = None  # the spectral correction (its table is a file in the session folder)
    line_order: PlotLineOrderModule | None = None  # the plots' manual stacking order (schema 1.16)
    plot_axes: PlotAxesModule | None = None  # the plots' tick spacing, display range and grid (schema 1.17)
    corrections: CorrectionsModule | None = None  # the applied position correction (schema 1.22)
    lbl_fit: LblFitSettings | None = None  # the LbL fit options behind the ROI table's S0 column (schema 1.27)


def carried_parts(parts: SessionParts) -> SessionParts:
    """What the session carry into an exported OME-Zarr dataset takes (`storage/session_carry.py`): everything but the spectral
    correction and the position correction, both left out on purpose. The spectral table is a file the exported dataset starts without
    (`docs/spectral_correction_2026-11-20.md`). The position correction was measured on the source's pixels and would have to be
    measured again on the exported ones (`docs/corrections_unification_plan_2026-12-06.md`)."""
    return replace(parts, spectral=None, corrections=None)


def capture_session(parts: SessionParts, *, pixel_grid: PixelGrid | None = None) -> SessionState:
    """Read every module's current state into a plain, Qt-free :class:`SessionState`. ``pixel_grid``: the loaded dataset's
    (`DatasetModule.pixel_grid`), the window every position is counted in; the autosave passes it so the file says so (schema 1.26).

    Lives in the wiring because this is the one place that knows about every module, and keeping the knowledge here leaves
    ``storage/session.py`` a pure data layer that a test can drive with dataclasses and no Qt at all.

    **Not every query below returns a copy** (corrected): the `settings()` queries do, but `rois()`, `groups()`,
    `array_groups()` and `landmarks()` return the live, mutable objects (the chromatic models are an immutable `ModelTable`, so they
    are shared as they are). The result is therefore only safe to hand to another thread after `storage.session.prepare_session` has
    copied it, which the autosave does on the GUI thread before its writer runs."""
    p = parts
    return SessionState(
        geometry=p.geometry.settings(),
        background=p.background.settings(),
        mask_settings=p.mask.settings(),
        mask_changes=p.mask.mask_changes(),
        chromatic_settings=p.chromatic.settings(),
        chromatic_models=p.chromatic.model_table(),  # immutable runs (26 on a large dataset): nothing to copy, nothing rebuilt per autosave (was `models()`: 69,030 records, 0.9 s + GC on the GUI thread)
        chromatic_landmarks=p.chromatic.landmarks(),
        detection_settings=p.roi_toolbox.detection_settings(),
        metric_settings=p.analysis_settings.metric_settings(),
        statistics_settings=p.analysis_settings.statistics_settings(),
        rois=p.roi_toolbox.rois(),
        groups=p.roi_toolbox.groups(),
        arrays=p.roi_toolbox.array_groups(),
        selected_cube=p.selection.current_cube(),
        selected_wavelength=p.selection.current_wavelength(),
        selected_roi_ids=tuple(sorted(p.selection.selected_roi_ids())),
        selection_locked=p.selection.roi_selection_locked(),
        hidden_roi_types=tuple(sorted(p.selection.hidden_roi_types())),
        **({} if p.frame_roles is None else {"frame_roles": p.frame_roles.state()}),
        **({} if p.mask_pointers is None else {"mask_pointers": p.mask_pointers.state()}),
        **({} if p.experiment_plan is None else {"plan_edits": p.experiment_plan.state(), "refractive_index": p.experiment_plan.ri_table()}),
        **({} if p.spectral is None else {"spectral_correction": p.spectral.state()}),
        **({} if p.line_order is None else {"plot_line_order": p.line_order.state()}),
        **({} if p.plot_axes is None else {"plot_axes": p.plot_axes.state()}),
        **({} if p.corrections is None else {"position_correction": p.corrections.state()}),
        **({} if p.lbl_fit is None else {"lbl_fit": p.lbl_fit.state()}),
        pixel_grid=pixel_grid,
    )


def apply_session(state: SessionState, parts: SessionParts, stages: StageTimer | None = None) -> None:
    """Push a loaded :class:`SessionState` into every module.

    Uses each module's ``restore_*`` method rather than its command API: those replace state wholesale, push nothing onto the undo
    stack, and still emit, so panels redraw. **The undo stack is then cleared**, which is the point of not tracking the restore -
    Ctrl+Z straight after opening a dataset should do nothing at all, not rewind past the file that was just opened into a
    half-restored state that never existed.

    Selection is applied last, through its ordinary setters: it is not undo-tracked in the first place (see ``selection/module.py``),
    and setting it after the ROIs exist means the selected ids are real.

    ``stages``: each module's restore is marked on it (its name, as in `MODULE_PARTS`), then the selection's steps; each time includes
    what the panels do at once in answer to the module's signals (the caller logs the record)."""
    stages = stages if stages is not None else StageTimer()
    apply_parts(state, parts, MODULE_PARTS, stages)
    p = parts
    p.selection.set_cube(state.selected_cube)
    p.selection.set_wavelength(state.selected_wavelength)
    stages.mark("cube_and_wavelength")
    p.selection.restore_hidden_roi_types(state.hidden_roi_types)  # the table's Show filter (schema 1.25); a blank session shows every ROI
    stages.mark("show_filter")
    p.selection.restore_roi_selection(set(state.selected_roi_ids))  # a session load passes the ROI selection lock (see SelectionModule)
    stages.mark("roi_selection")
    p.selection.set_roi_selection_locked(state.selection_locked)  # and brings its own: a blank session is unlocked
    stages.mark("selection_lock")

    undo_manager.clear()
    stages.mark("undo_clear")


MODULE_PARTS = frozenset({
    "geometry", "background", "mask", "chromatic", "roi_toolbox", "analysis_settings", "frame_roles", "mask_pointers",
    "experiment_plan", "spectral", "line_order", "plot_axes", "corrections", "lbl_fit",
})
"""The `SessionParts` fields whose module `apply_parts` restores from a `SessionState`. ``"selection"`` is not one: `apply_session` sets the
whole selection itself; `apply_parts` with ``"selection"`` sets only the ROI selection (an import that replaced the ROIs)."""


def apply_parts(state: SessionState, parts: SessionParts, which: Collection[str], stages: StageTimer | None = None) -> None:
    """Restore only the modules named in ``which`` (`SessionParts` field names) from ``state``, through their ``restore_*`` methods: they
    replace state wholesale, push nothing onto the undo stack and still emit, so panels redraw. Does **not** clear the undo stack: the
    session-parts import pushes its own step around this (`app_wiring/session_parts_import.py`). Order as a session load: geometry first,
    the ROIs after the image tools they sit on. ``stages``: each restored module is marked on it by its field name."""
    p = parts
    stages = stages if stages is not None else StageTimer()
    if "geometry" in which:
        p.geometry.restore_settings(state.geometry)
        stages.mark("geometry")
    if "background" in which:
        p.background.restore_settings(state.background)
        stages.mark("background")
    if "mask" in which:
        p.mask.restore_state(state.mask_settings, state.mask_changes)
        stages.mark("mask")
    if "chromatic" in which:
        p.chromatic.restore_state(state.chromatic_settings, state.chromatic_models, state.chromatic_landmarks)
        stages.mark("chromatic")
    if "roi_toolbox" in which:
        p.roi_toolbox.restore_state(state.detection_settings, state.rois, state.groups, state.arrays)
        stages.mark("roi_toolbox")
    if "analysis_settings" in which:
        p.analysis_settings.restore_state(state.metric_settings, state.statistics_settings)
        stages.mark("analysis_settings")
    if "frame_roles" in which and p.frame_roles is not None:
        p.frame_roles.restore_state(state.frame_roles)
        stages.mark("frame_roles")
    if "mask_pointers" in which and p.mask_pointers is not None:
        p.mask_pointers.restore_state(state.mask_pointers)
        stages.mark("mask_pointers")
    if "experiment_plan" in which and p.experiment_plan is not None:
        p.experiment_plan.restore_state(state.plan_edits)
        p.experiment_plan.restore_ri_table(state.refractive_index)
        stages.mark("experiment_plan")
    if "spectral" in which and p.spectral is not None:
        p.spectral.restore_state(state.spectral_correction)  # reads its table back on a thread; the display has no correction until it is there
        stages.mark("spectral")
    if "line_order" in which and p.line_order is not None:
        p.line_order.restore_state(state.plot_line_order)  # the plots' manual stacking order; a blank session has none
        stages.mark("line_order")
    if "plot_axes" in which and p.plot_axes is not None:
        p.plot_axes.restore_state(state.plot_axes)  # the plots' tick spacing, display range and grid; a blank session has none
        stages.mark("plot_axes")
    if "corrections" in which and p.corrections is not None:
        p.corrections.restore_block(state.position_correction)  # the applied position correction; a blank session: off, no table
        stages.mark("corrections")
    if "lbl_fit" in which and p.lbl_fit is not None:
        p.lbl_fit.restore_state(state.lbl_fit)  # the LbL fit options; a blank session: the defaults
        stages.mark("lbl_fit")
    if "selection" in which:
        p.selection.restore_roi_selection(set(state.selected_roi_ids))
        stages.mark("selection")


def frame_naming(dataset: DatasetModule) -> FrameNamingScheme:
    """The dataset's own frame-tag scheme, which saving and loading a session must agree on or a mask PNG's filename won't be found
    again (`storage/session.py`'s `save_session`).

    Kept here rather than in ``DatasetModule`` because the dataset does not know about sessions."""
    cube_indices = list(dataset.spectral_cubes())
    wavelengths: list[float] = []
    for cube_index in cube_indices:
        wavelengths.extend(dataset.wavelengths_for_cube(cube_index))
    return FrameNamingScheme.for_dataset(cube_indices, wavelengths)


def cached_frame_naming(dataset: DatasetModule) -> Callable[[], FrameNamingScheme]:
    """`frame_naming`, worked out once per loaded dataset instead of on every save: it walks every cube (16 ms for 314
    cubes), and the autosave asks for it on the GUI thread each time it saves. The scheme depends only on the cubes and wavelengths,
    which cannot change while a dataset stays loaded; loading or clearing one forgets it."""
    cache: list[FrameNamingScheme | None] = [None]

    def forget(*_args: object) -> None:
        cache[0] = None

    dataset.dataset_loaded.connect(forget)
    dataset.dataset_cleared.connect(forget)

    def naming() -> FrameNamingScheme:
        if cache[0] is None:
            cache[0] = frame_naming(dataset)
        return cache[0]

    return naming


def build_session_autosave(dataset: DatasetModule, parts: SessionParts) -> SessionAutosave:
    """Build the debounce, and wire every module's own change signal to ``schedule()`` it.

    This is the one place that knows about every module, so the knowledge of *what counts as a change* lives here rather than inside
    ``storage/session_autosave.py``, which stays a pure debounce.

    Every computational **and** cosmetic signal is connected. The cosmetic/computational split exists to tell the analysis store what
    may be stale (sketch §3); it says nothing about what is worth persisting, and a relabelled or recoloured ROI is exactly as worth
    keeping as a moved one.

    **Does not itself decide *where* to save**: now that a dataset can hold several named sessions
    (`storage/session_index.py`), *which* folder is active is `SessionCoordinator`'s job; `wire_session_coordinator` below is what
    calls `autosave.set_root()`."""
    p = parts
    autosave = SessionAutosave(capture=lambda: capture_session(parts, pixel_grid=dataset.pixel_grid()), naming=cached_frame_naming(dataset))

    signals = [
        p.geometry.geometry_changed, p.geometry.cosmetic_changed,
        p.mask.mask_changed, p.mask.cosmetic_changed,
        p.background.background_model_changed,
        p.chromatic.chromatic_model_changed,
        p.roi_toolbox.geometry_changed, p.roi_toolbox.cosmetic_changed,
        p.roi_toolbox.roi_ids_renumbered,
        # Neither cosmetic nor computational (see AnalysisSettingsChange) - but just as much part of the session: a baseline-corrected
        # trace reads as relative shift rather than absolute value, so losing the setting changes what the plot means on the next open.
        p.analysis_settings.settings_changed,
        p.selection.cube_changed, p.selection.wavelength_changed, p.selection.roi_selection_changed, p.selection.roi_selection_lock_changed,
    ]
    if p.frame_roles is not None:
        signals.append(p.frame_roles.roles_changed)
    if p.mask_pointers is not None:
        signals.append(p.mask_pointers.pointers_changed)  # cosmetic for the analysis, but part of the session
    if p.experiment_plan is not None:
        signals.append(p.experiment_plan.steps_changed)  # a dragged boundary, a retyped note, a colour: part of the session
        signals.append(p.experiment_plan.ri_changed)  # an imported RI table (RIs.txt) is part of the session too
    if p.spectral is not None:
        signals.append(p.spectral.changed)  # the spectral-correction table and the mode are part of the session
    if p.line_order is not None:
        signals.append(p.line_order.changed)  # the plots' manual stacking order is part of the session
    if p.plot_axes is not None:
        signals.append(p.plot_axes.changed)  # so are their axis options
    if p.corrections is not None:
        signals.append(p.corrections.transform_changed)  # the position correction's table and switch (the chromatic part is also in `chromatic_model_changed`)
    if p.lbl_fit is not None:
        signals.append(p.lbl_fit.changed)  # the LbL fit options
    for signal in signals:
        signal.connect(autosave.schedule)

    return autosave


@dataclass
class SessionWiring:
    """What `wire_session_coordinator` leaves for the app to call later."""

    release_lock: Callable[[], None]
    """Give up the lock of the session in use (quit; after the last save)."""


def wire_session_coordinator(
    coordinator: SessionCoordinator,
    autosave: SessionAutosave,
    parts: SessionParts,
    *,
    session_load: SessionLoadTask | None = None,
    dataset_cubes: Callable[[], Sequence[int]] | None = None,
    ask_when_locked: Callable[[LockHolder], str] | None = None,
    on_loading: Callable[[bool], None] | None = None,
    on_load_notes: Callable[[Path, tuple[str, ...], Path | None], None] | None = None,
    dataset_grid: Callable[[], PixelGrid | None] | None = None,
    on_grid_moved: Callable[[Path, GridMove, Path | None], None] | None = None,
) -> SessionWiring:
    """Restore into every module whenever the *active session* changes - on a dataset load, an explicit session switch, or a new
    session's creation. The work is done by `SessionRestore` (below), which lives as long as `coordinator`."""
    restore = SessionRestore(
        coordinator, autosave, parts, session_load=session_load, dataset_cubes=dataset_cubes,
        ask_when_locked=ask_when_locked, on_loading=on_loading, on_load_notes=on_load_notes, dataset_grid=dataset_grid,
        on_grid_moved=on_grid_moved,
    )
    return SessionWiring(release_lock=restore.release_lock)


class SessionRestore(QObject):
    """Applies the active session to the modules and starts or stops autosave for it.

    Keyed off `SessionCoordinator.active_session_changed` rather than `DatasetModule.dataset_loaded`: a session switch has to run the
    exact same restore with no new dataset load involved, so the two triggers share one implementation. `dataset_cubes` gives the
    loaded dataset's cubes, so the selection lands on one of them (an exported part may not start at cube 0).

    A child of `coordinator`, so it lives exactly as long as the coordinator: PyQt keeps only a weak reference to a slot's object, and the
    connections below would be dropped silently if nothing else held this one.

    Rules (`docs/session_save_load_audit_2026-12-17.md`):

    - **No session** (the dataset was cleared, or its index could not be read): the modules are blanked, so nothing of the previous
      dataset's session stays in place (B1).
    - **The session lock** (`storage/session_lock.py`, S2 / D3): a session another copy of the app holds asks ``ask_when_locked(holder)``
      (default: read-only) - `LOCKED_NEW` creates a new session instead, `LOCKED_READ_ONLY` opens it with autosave off,
      `LOCKED_TAKE_OVER` takes the lock.
    - **While a session loads** ``on_loading(True)``, after it ``on_loading(False)``: the app pauses editing, because the modules are blank
      meanwhile and the load replaces whatever was done to them (B4 / D2).
    - **A file of a newer build** opens read-only.
    - **Parts left out by the read** are handed to ``on_load_notes(root, notes, copy_as_read)`` (B3 / D1).
    - **A session made in another pixel grid** than ``dataset_grid()`` (`pixel_grid.py`) is moved onto it by the load
      (`session_grid.move_session`), handed to ``on_grid_moved(root, move, copy_before_move)`` and saved at once, so the file on disk
      matches what is shown (`docs/measured_area_reader_crop_2026-12-25.md`)."""

    def __init__(
        self,
        coordinator: SessionCoordinator,
        autosave: SessionAutosave,
        parts: SessionParts,
        *,
        session_load: SessionLoadTask | None = None,
        dataset_cubes: Callable[[], Sequence[int]] | None = None,
        ask_when_locked: Callable[[LockHolder], str] | None = None,
        on_loading: Callable[[bool], None] | None = None,
        on_load_notes: Callable[[Path, tuple[str, ...], Path | None], None] | None = None,
        dataset_grid: Callable[[], PixelGrid | None] | None = None,
        on_grid_moved: Callable[[Path, GridMove, Path | None], None] | None = None,
    ) -> None:
        super().__init__(coordinator)
        self._coordinator = coordinator
        self._autosave = autosave
        self._parts = parts
        self._session_load = SessionLoadTask() if session_load is None else session_load
        self._dataset_cubes = dataset_cubes
        self._ask_when_locked = ask_when_locked
        self._on_loading = on_loading
        self._on_load_notes = on_load_notes
        self._dataset_grid = dataset_grid
        self._on_grid_moved = on_grid_moved
        self._wanted: Path | None = None  # the session whose load we are waiting for (None: none)
        self._read_only: dict[Path, str] = {}  # session root -> why it is not saved (held by another copy of the app)
        self._locked: Path | None = None  # the session this process holds the lock of

        self._session_load.completed.connect(self._loaded)
        self._session_load.ended.connect(self._ended)
        coordinator.active_session_changed.connect(self._restore)

    def release_lock(self) -> None:
        if self._locked is not None:
            session_lock.release(self._locked)
            self._locked = None

    def _set_loading(self, root: Path | None) -> None:
        was_loading = self._wanted is not None
        self._wanted = root
        if self._on_loading is not None and was_loading != (root is not None):
            self._on_loading(root is not None)

    def _apply(self, state: SessionState | None, root: Path | None, stages: StageTimer | None = None) -> None:
        # `state or SessionState()`, never skipped on `None`: a session with no `session.json` yet is not only the harmless "first ever
        # load" case (modules already start out empty then) - it is also what a brand-new session created via
        # `SessionCoordinator.create_new()` looks like *while switching away from a session that had real in-memory state*. Skipping
        # the apply there would leave the previous session's ROIs/masks/settings sitting in every module, silently bleeding into
        # whatever gets saved to the new session's folder next - caught by `test_a_second_session_is_independent_of_the_first`.
        # Restoring emits from every module it touches; without the `suspended()` guard the restore would schedule a save of what was
        # just loaded/reset.
        parts = self._parts
        stages = stages if stages is not None else StageTimer()
        if parts.spectral is not None:
            parts.spectral.set_root(root)  # before the restore: its table is read from (and an import written into) this session's folder
        stages.mark("spectral_root")
        with self._autosave.suspended():
            apply_session(state or SessionState(), parts, stages)
            cubes = () if self._dataset_cubes is None else self._dataset_cubes()
            keep_on_a_cube(parts.selection, cubes)  # an exported part may not start at cube 0
            stages.mark("keep_on_a_cube")
        stages.mark("autosave_resume")

    def _claim(self, root: Path) -> str | None:
        """Take the session's lock. None: go on and load it. Otherwise what the user chose instead (`LOCKED_NEW`, `LOCKED_READ_ONLY`)."""
        result = session_lock.acquire(root)
        if result.acquired or result.holder is None:
            self._locked = root if result.acquired else None
            return None
        holder = result.holder
        logger.warning("The session %s is held by %s", root, holder.describe())
        choice = LOCKED_READ_ONLY if self._ask_when_locked is None else self._ask_when_locked(holder)
        if choice == LOCKED_TAKE_OVER:
            if session_lock.take_over(root).acquired:
                self._locked = root
            return None
        if choice == LOCKED_READ_ONLY:
            self._read_only[root] = f"Session not saved: it is open in {holder.describe()}. Changes made here are not kept."
        return choice

    def _restore(self, root: Path | None) -> None:
        """The active session changed: leave the previous one, then show the new one blank while it loads (or blank for good). One
        DEBUG record `session.restore_started` with each step's time (``outcome``: what was done), so a slow switch says where it went."""
        stages = StageTimer()
        outcome = self._leave_and_start(root, stages)
        stages.emit(logger, "session.restore_started", outcome=outcome, session=root.name if root is not None else "-")

    def _leave_and_start(self, root: Path | None, stages: StageTimer) -> str:
        # A load still running belongs to the session being left: stop it, and drop its result if it arrives anyway.
        self._session_load.discard()
        if self._parts.experiment_plan is not None:
            self._parts.experiment_plan.stop_ri_file_look()  # the same for the look for RIs.txt (`selection/ri_file_look_task.py`)
        self._set_loading(None)
        stages.mark("stop_previous")
        # Flush whatever the *previous* session still had pending first, while its root is still the current one (a late-arriving
        # write must land in the session it belongs to, not the new one).
        self._autosave.set_root(None)
        if self._locked is not None and self._locked != root:
            self.release_lock()  # after the flush was handed over: a write still running only needs the folder, not the lock
        stages.mark("flush_previous")
        if root is None:
            self._apply(None, None, stages)  # no session: nothing of the previous one may stay in the modules (B1)
            return "no_session"
        # The flush above is written in the background. Reading `root` back before a write *to that same root* has landed (reloading
        # the session just edited) would restore the previous save; for any other root this returns at once.
        self._autosave.wait_until_written(root)
        stages.mark("wait_written")
        self._read_only.pop(root, None)  # opened again: the lock is asked again
        choice = self._claim(root)
        stages.mark("lock")
        if choice == LOCKED_NEW:
            self._apply(None, None, stages)
            # After this signal has been handled: creating the session emits `active_session_changed` again, which restores into it.
            QTimer.singleShot(0, self._coordinator.create_new)
            return "locked_new"
        if not session_path(root).is_file():
            # Nothing to read (a fresh dataset, a brand-new session): blank, and saving may start now.
            stages.mark("look_for_file")
            self._apply(None, root, stages)
            self._start_saving(root, None)
            stages.mark("start_saving")
            return "blank"
        stages.mark("look_for_file")
        # Reading the session takes seconds when it holds hundreds of masks, so it happens off the GUI thread
        # (`storage/session_load_task.py`): the modules are blank for now, autosave stays OFF for this root (a blank state must never be
        # written over the saved one), editing is paused, and `_loaded` fills everything in and switches autosave on.
        self._apply(None, root, stages)
        self._set_loading(root)
        self._session_load.load(root, None if self._dataset_grid is None else self._dataset_grid())
        stages.mark("start_load")
        return "loading"

    def _start_saving(self, root: Path, state: SessionState | None) -> None:
        reason = self._read_only.get(root, "")
        if not reason and state is not None and state.file_version is not None and is_newer_than_this_build(state.file_version):
            reason = (
                f"Session not saved: it was saved by a newer version of the app (session format {state.file_version}; this version "
                f"writes {SESSION_SCHEMA_VERSION}). Changes made here are not kept; update the app to work on this session."
            )
        self._autosave.set_root(root, enabled=not reason, reason=reason)
        self._check_ri_file()

    def _loaded(self, result: LoadedSession) -> None:
        if result.root != self._wanted:  # the session was left meanwhile (the task drops those itself; belt and braces)
            return
        stages = StageTimer()  # one DEBUG record `session.restore_applied`: each module's restore (with what the panels do at once in answer) and the steps after
        self._set_loading(None)
        stages.mark("loading_off")
        self._apply(result.state, result.root, stages)
        self._start_saving(result.root, result.state)
        stages.mark("start_saving")
        # The loaded masks are already on disk, in known file versions: hand those to the writer so the first save does not read every
        # PNG back to find that out.
        if result.state is not None:
            self._autosave.seed_mask_versions(result.root, result.state)
            stages.mark("seed_mask_versions")
            if result.state.load_notes and self._on_load_notes is not None:
                self._on_load_notes(result.root, result.state.load_notes, result.copy_as_read)
                stages.mark("load_notes")
            if result.grid_move is not None:
                self._autosave.schedule()  # the moved session is written (the next start reads it as it is, no second move)
                if self._on_grid_moved is not None:
                    self._on_grid_moved(result.root, result.grid_move, result.copy_before_move)
                stages.mark("grid_move")
        rois = len(result.state.rois) if result.state is not None else 0
        stages.emit(logger, "session.restore_applied", session=result.root.name, rois=rois)

    def _check_ri_file(self) -> None:
        # RIs.txt in the dataset folder: imported when the session has none, reported when changed since its import. Only once autosave
        # is on for the session (an import is saved; the blank state shown while a session loads never imports).
        plan = self._parts.experiment_plan
        if plan is not None and self._autosave.not_saving_reason() == "":
            plan.check_ri_file()

    def _ended(self, root: Path, outcome: str) -> None:
        if outcome == "completed" or root != self._wanted:
            return
        # `load_session` raises on a file it cannot read or does not recognise, deliberately (see its docstring) - starting from
        # defaults silently would look exactly like a session that was never set up. Autosave stays off for this root so the app cannot
        # overwrite a recoverable file with blank state; the status bar shows why (a cancel does the same).
        self._set_loading(None)
        logger.warning("The session in %s was not loaded (%s); autosave is off for it", root, outcome)
        what = "could not be read" if outcome == "failed" else "was not loaded (cancelled)"
        self._autosave.set_root(root, enabled=False, reason=f"Session not saved: its file {what}, so it is not written over. Changes made here are not kept.")
