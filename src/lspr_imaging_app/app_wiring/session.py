"""The session's wiring: what is captured from the modules, how a loaded session is applied, what the autosave listens to, and what
happens when the active session changes (moved from `app_rewrite.py` on 2026-12-17, `docs/app_rewrite_audit_2026-12-17.md`).

The modules whose state is the session travel together as one `SessionParts`. Before, each of the four functions here took the same
14 modules as separate arguments, passed by position in five places; a module added to the session meant editing every one of those
lists in the same order. Now a new session module is one field of `SessionParts` plus its lines in `capture_session`,
`apply_session` and `build_session_autosave`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from ..analysis import AnalysisSettingsModule
from ..dataset import DatasetModule
from ..frame_naming import FrameNamingScheme
from ..image_tools import BackgroundModule, ChromaticModule, GeometryModule, MaskModule
from ..image_tools.corrections.module import CorrectionsModule
from ..image_tools.mask.mask_pointers import MaskPointersModule
from ..roi import RoiToolbox
from ..selection import SelectionModule
from ..selection.experiment_plan_module import ExperimentPlanModule
from ..selection.frame_roles_module import FrameRolesModule
from ..selection.module import keep_on_a_cube
from ..selection.plot_axes_module import PlotAxesModule
from ..selection.plot_line_order_module import PlotLineOrderModule
from ..selection.spectral_correction_module import SpectralCorrectionModule
from ..storage.session import SessionState, session_path
from ..storage.session_autosave import SessionAutosave
from ..storage.session_coordinator import SessionCoordinator
from ..storage.session_load_task import LoadedSession, SessionLoadTask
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


def carried_parts(parts: SessionParts) -> SessionParts:
    """What the session carry into an exported OME-Zarr dataset takes (`storage/session_carry.py`): everything but the spectral
    correction and the position correction, both left out on purpose. The spectral table is a file the exported dataset starts without
    (`docs/spectral_correction_2026-11-20.md`). The position correction was measured on the source's pixels and would have to be
    measured again on the exported ones (`docs/corrections_unification_plan_2026-12-06.md`)."""
    return replace(parts, spectral=None, corrections=None)


def capture_session(parts: SessionParts) -> SessionState:
    """Read every module's current state into a plain, Qt-free :class:`SessionState` (2026-09-23).

    Lives in the wiring because this is the one place that knows about every module, and keeping the knowledge here leaves
    ``storage/session.py`` a pure data layer that a test can drive with dataclasses and no Qt at all.

    **Not every query below returns a copy** (corrected 2026-10-17): the `settings()` queries do, but `rois()`, `groups()`,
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
        **({} if p.frame_roles is None else {"frame_roles": p.frame_roles.state()}),
        **({} if p.mask_pointers is None else {"mask_pointers": p.mask_pointers.state()}),
        **({} if p.experiment_plan is None else {"plan_edits": p.experiment_plan.state(), "refractive_index": p.experiment_plan.ri_table()}),
        **({} if p.spectral is None else {"spectral_correction": p.spectral.state()}),
        **({} if p.line_order is None else {"plot_line_order": p.line_order.state()}),
        **({} if p.plot_axes is None else {"plot_axes": p.plot_axes.state()}),
        **({} if p.corrections is None else {"position_correction": p.corrections.state()}),
    )


def apply_session(state: SessionState, parts: SessionParts) -> None:
    """Push a loaded :class:`SessionState` into every module.

    Uses each module's ``restore_*`` method rather than its command API: those replace state wholesale, push nothing onto the undo
    stack, and still emit, so panels redraw. **The undo stack is then cleared**, which is the point of not tracking the restore -
    Ctrl+Z straight after opening a dataset should do nothing at all, not rewind past the file that was just opened into a
    half-restored state that never existed.

    Selection is applied last, through its ordinary setters: it is not undo-tracked in the first place (see ``selection/module.py``),
    and setting it after the ROIs exist means the selected ids are real."""
    p = parts
    p.geometry.restore_settings(state.geometry)
    p.background.restore_settings(state.background)
    p.mask.restore_state(state.mask_settings, state.mask_changes)
    p.chromatic.restore_state(state.chromatic_settings, state.chromatic_models, state.chromatic_landmarks)
    p.roi_toolbox.restore_state(state.detection_settings, state.rois, state.groups, state.arrays)
    p.analysis_settings.restore_state(state.metric_settings, state.statistics_settings)
    if p.frame_roles is not None:
        p.frame_roles.restore_state(state.frame_roles)
    if p.mask_pointers is not None:
        p.mask_pointers.restore_state(state.mask_pointers)
    if p.experiment_plan is not None:
        p.experiment_plan.restore_state(state.plan_edits)
        p.experiment_plan.restore_ri_table(state.refractive_index)
    if p.spectral is not None:
        p.spectral.restore_state(state.spectral_correction)  # reads its table back on a thread; the display has no correction until it is there
    if p.line_order is not None:
        p.line_order.restore_state(state.plot_line_order)  # the plots' manual stacking order (schema 1.16); a blank session has none
    if p.plot_axes is not None:
        p.plot_axes.restore_state(state.plot_axes)  # the plots' tick spacing, display range and grid (schema 1.17); a blank session has none
    if p.corrections is not None:
        p.corrections.restore_block(state.position_correction)  # the applied position correction (schema 1.22); a blank session: off, no table

    p.selection.set_cube(state.selected_cube)
    p.selection.set_wavelength(state.selected_wavelength)
    p.selection.restore_roi_selection(set(state.selected_roi_ids))  # a session load passes the ROI selection lock (see SelectionModule)
    p.selection.set_roi_selection_locked(state.selection_locked)  # and brings its own: a blank session is unlocked

    undo_manager.clear()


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
    """`frame_naming`, worked out once per loaded dataset instead of on every save (2026-10-17): it walks every cube (16 ms for 314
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
    """Build the debounce, and wire every module's own change signal to ``schedule()`` it (2026-09-23).

    This is the one place that knows about every module, so the knowledge of *what counts as a change* lives here rather than inside
    ``storage/session_autosave.py``, which stays a pure debounce.

    Every computational **and** cosmetic signal is connected. The cosmetic/computational split exists to tell the analysis store what
    may be stale (sketch §3); it says nothing about what is worth persisting, and a relabelled or recoloured ROI is exactly as worth
    keeping as a moved one.

    **Does not itself decide *where* to save** (2026-09-26): now that a dataset can hold several named sessions
    (`storage/session_index.py`), *which* folder is active is `SessionCoordinator`'s job; `wire_session_coordinator` below is what
    calls `autosave.set_root()`."""
    p = parts
    autosave = SessionAutosave(capture=lambda: capture_session(parts), naming=cached_frame_naming(dataset))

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
    for signal in signals:
        signal.connect(autosave.schedule)

    return autosave


def wire_session_coordinator(
    coordinator: SessionCoordinator,
    autosave: SessionAutosave,
    parts: SessionParts,
    *,
    session_load: SessionLoadTask | None = None,
    dataset_cubes: Callable[[], Sequence[int]] | None = None,
) -> None:
    """Restore into every module whenever the *active session* changes - on a dataset load, an explicit session switch, or a new
    session's creation (2026-09-26).

    Keyed off `SessionCoordinator.active_session_changed` rather than `DatasetModule.dataset_loaded`: a session switch has to run the
    exact same restore with no new dataset load involved, so the two triggers share one implementation. `dataset_cubes` gives the
    loaded dataset's cubes, so the selection lands on one of them (an exported part may not start at cube 0)."""

    if session_load is None:
        session_load = SessionLoadTask()
    wanted: dict[str, Path | None] = {"root": None}  # the session whose load we are waiting for (None: none)

    def apply(state: SessionState | None, root: Path) -> None:
        # `state or SessionState()`, never skipped on `None`: a session with no `session.json` yet is not only the harmless "first ever
        # load" case (modules already start out empty then) - it is also what a brand-new session created via
        # `SessionCoordinator.create_new()` looks like *while switching away from a session that had real in-memory state*. Skipping
        # the apply there would leave the previous session's ROIs/masks/settings sitting in every module, silently bleeding into
        # whatever gets saved to the new session's folder next - caught by `test_a_second_session_is_independent_of_the_first`
        # (2026-09-26). Restoring emits from every module it touches; without the `suspended()` guard the restore would schedule a
        # save of what was just loaded/reset.
        if parts.spectral is not None:
            parts.spectral.set_root(root)  # before the restore: its table is read from (and an import written into) this session's folder
        with autosave.suspended():
            apply_session(state or SessionState(), parts)
            keep_on_a_cube(parts.selection, () if dataset_cubes is None else dataset_cubes())  # an exported part may not start at cube 0

    def restore(root: Path | None) -> None:
        # A load still running belongs to the session being left: stop it, and drop its result if it arrives anyway.
        session_load.discard()
        wanted["root"] = None
        # Flush whatever the *previous* session still had pending first, while its root is still the current one (a late-arriving
        # write must land in the session it belongs to, not the new one).
        autosave.set_root(None)
        if root is None:
            return
        # The flush above is written in the background (2026-10-17). Reading `root` back before a write *to that same root* has landed
        # (reloading the session just edited) would restore the previous save; for any other root this returns at once.
        autosave.wait_until_written(root)
        if not session_path(root).is_file():
            # Nothing to read (a fresh dataset, a brand-new session): blank, and saving may start now.
            apply(None, root)
            autosave.set_root(root)
            check_ri_file()
            return
        # Reading the session takes seconds when it holds hundreds of masks, so it happens off the GUI thread (2026-10-22,
        # `storage/session_load_task.py`): the modules are blank for now, autosave stays OFF for this root (a blank state must never be
        # written over the saved one), and `loaded` below fills everything in and switches autosave on.
        apply(None, root)
        wanted["root"] = root
        session_load.load(root)

    def loaded(result: LoadedSession) -> None:
        if result.root != wanted["root"]:  # the session was left meanwhile (the task drops those itself; belt and braces)
            return
        wanted["root"] = None
        apply(result.state, result.root)
        autosave.set_root(result.root)
        # The loaded masks are already on disk, in known file versions: hand those to the writer so the first save does not read every
        # PNG back to find that out (2026-10-21).
        if result.state is not None:
            autosave.seed_mask_versions(result.root, result.state)
        check_ri_file()

    def check_ri_file() -> None:
        # RIs.txt in the dataset folder: imported when the session has none, reported when changed since its import. Only once autosave
        # is on for the session (an import is saved; the blank state shown while a session loads never imports).
        if parts.experiment_plan is not None:
            parts.experiment_plan.check_ri_file()

    def ended(root: Path, outcome: str) -> None:
        if outcome == "completed" or root != wanted["root"]:
            return
        # `load_session` raises on a file it cannot read or does not recognise, deliberately (see its docstring) - starting from
        # defaults silently would look exactly like a session that was never set up. Autosave stays off for this root so the app cannot
        # overwrite a recoverable file with blank state; the status bar shows why (a cancel does the same).
        wanted["root"] = None
        logger.warning("The session in %s was not loaded (%s); autosave is off for it", root, outcome)
        autosave.set_root(root, enabled=False)

    session_load.completed.connect(loaded)
    session_load.ended.connect(ended)

    coordinator.active_session_changed.connect(restore)
