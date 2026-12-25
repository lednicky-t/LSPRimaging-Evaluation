"""The session-parts import, from reading the source to Keep or Revert. Design and decisions:
`docs/session_parts_import_design_2026-12-22.md`.

How a run goes (every slow step on `SessionPartsTask`'s thread, every module touched on the GUI thread):

1. ``read_source(folder)``: the source session and what is known about its dataset (`dataset/session_parts_source.read_source`);
   ``source_read`` hands it to the dialog.
2. ``start(source, choices, new_session_label)``: the modules' current state is captured (the live objects, kept for Revert and undo;
   the merge works on a copy), merged with the chosen parts on the thread (`storage/session_parts.merge_parts`), and applied with
   `apply_parts`. With a mask to add, the warp of each frame is taken from the correction module now in place and the OR runs on the
   thread, then the mask is applied too.
3. **Preview**: the result is on screen in the whole app. Nothing reaches disk (autosave is held for the session with a reason, which the
   status bar's "Session not saved" mark shows), editing and undo are paused; viewing (sliders, zoom, tables, plots) is free.
4. ``keep()``: into the open session: a copy of `session.json` as it was (`session_before_import_<time>.json`), the record
   (`imported_parts.json`), autosave on again, one undo step "Import session parts". Into a new session: the new session is written (with
   its record) and opened; the open session's file was never touched. ``revert()``: the captured state goes back; nothing was written.

Opening another dataset or session during a preview ends it as a revert: the session file was never written, and the restore that
follows replaces the modules anyway.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ..dataset import DatasetModule
from ..dataset.model import ImageDataset
from ..dataset.packages import dataset_identity
from ..dataset.session_parts_source import SourceRead, append_record, read_source, write_new_session
from ..image_tools.chromatic.warp import warp_boolean_mask_affine
from ..storage.session import BEFORE_IMPORT_PREFIX, SessionState, keep_session_copy
from ..storage.session_carry import snapshot_state
from ..storage.session_coordinator import SessionCoordinator
from ..storage.session_autosave import SessionAutosave
from ..image_tools.geometry.model import GeometrySettings
from ..storage.session_parts import (
    ADD,
    DatasetFacts,
    ImportChoices,
    MergedSession,
    Part,
    add_mask,
    geometries_differ,
    mask_source_cube,
    merge_parts,
    placement_map,
    source_raw_shape,
)
from ..storage.session_mapping import is_identity
from ..storage.session_parts_task import SessionPartsTask
from ..undo import FunctionCommand, undo_manager
from .session import MODULE_PARTS, SessionParts, apply_parts, capture_session, frame_naming

logger = logging.getLogger(__name__)

PREVIEW_REASON = "Previewing an imported session part: press Keep to save it or Revert to go back. Nothing is saved until then."
PREVIEW_MESSAGE = "Previewing the import: look around, then Keep or Revert (editing is paused until then)."
UNDO_HELD = "an import is being previewed"
UNDO_LABEL = "Import session parts"


@dataclass
class _Preview:
    source: SourceRead
    choices: ImportChoices
    before: SessionState  # the live objects that were in the modules (Revert / undo puts these back)
    merged: MergedSession
    state: SessionState  # what is on screen now (the merged state, with an added mask ORed in)
    touched: frozenset[str]
    root: Path | None  # the open session's folder
    saving_reason: str  # why the open session was not saved before the preview ("" = it was)
    new_session_label: str | None


class SessionPartsImport(QObject):
    source_read = pyqtSignal(object)  # SourceRead
    preview_changed = pyqtSignal(str)  # what the preview shows (summary), or "" when it ended
    finished = pyqtSignal(str)  # what happened (kept, reverted, failed), for the status bar

    def __init__(
        self,
        parts: SessionParts,
        autosave: SessionAutosave,
        coordinator: SessionCoordinator,
        dataset: DatasetModule,
        *,
        pause_editing: Callable[[str], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._parts = parts
        self._autosave = autosave
        self._coordinator = coordinator
        self._dataset = dataset
        self._pause_editing = pause_editing or (lambda _message: None)
        self.task = SessionPartsTask(self)
        self._preview: _Preview | None = None
        self._starting = False  # between `start` and the preview (the merge or the mask OR is running)
        self._keep_when_ready = False  # `start(keep_when_ready=True)`
        self._loaded: ImageDataset | None = None  # the open dataset, as `dataset_loaded` gave it (for its identity)
        coordinator.active_session_changed.connect(lambda _root: self._abandon("another session was opened"))
        dataset.dataset_loaded.connect(self._on_loaded)
        dataset.dataset_cleared.connect(self._on_cleared)

    def _on_loaded(self, loaded: ImageDataset) -> None:
        self._abandon("another dataset was opened")
        self._loaded = loaded

    def _on_cleared(self) -> None:
        self._abandon("the dataset was closed")
        self._loaded = None

    # -- the open dataset ---------------------------------------------------------------------------------------------------

    def target_facts(self) -> DatasetFacts:
        """The open dataset's raw size and its cubes' wavelengths (GUI thread: one image header, an indexed walk over the cubes)."""
        return DatasetFacts(self._dataset.raw_plane_shape(),
                            {int(cube): tuple(self._dataset.wavelengths_for_cube(cube)) for cube in self._dataset.spectral_cubes()})

    def target_identity(self) -> dict:
        loaded = self._loaded
        if loaded is None:
            return {}
        return dataset_identity(loaded, self._dataset.raw_plane_shape(), self._dataset.rehydrated_acquisition_metadata())

    def why_not_into_open_session(self) -> str:
        """"" when the import may go into the open session, else why not (it is not being saved: read-only, a newer build's file ...)."""
        if self._autosave.root() is None:
            return "No session is open."
        reason = self._autosave.not_saving_reason()
        return f"The open session is not being saved ({reason}). Import into a new session instead." if reason else ""

    def why_not_now(self) -> str:
        """"" when an import may start now, else why not."""
        if self._loaded is None or self._coordinator.home() is None:
            return "Open a dataset first."
        if self._preview is not None or self._starting:
            return "An import is being previewed: Keep or Revert it first."
        if self.task.is_running():
            return "An import job is still running (see the status bar)."
        return ""

    def is_previewing(self) -> bool:
        return self._preview is not None

    def placement_questions(self, source: SourceRead, choices: ImportChoices, *, into_new: bool) -> tuple[bool, bool]:
        """The two questions the dialog asks before it starts (D3): ``(imported, existing)``. ``imported``: the imported ROIs land elsewhere
        by number than by camera pixel (the geometries differ), so the user chooses how to place them. ``existing``: the import brings a new
        rotation / flip / crop and this session keeps ROIs, so the user chooses whether they move with it."""
        target_raw = self._dataset.raw_plane_shape()
        if target_raw is None:
            return False, False
        current = self._parts.geometry.settings() if not into_new else GeometrySettings()
        source_raw = source_raw_shape(source.state, source.facts)
        imported = Part.ROIS in choices.parts and geometries_differ(source.state, SessionState(geometry=current), choices, source_raw, target_raw)
        keeps_rois = not into_new and bool(self._parts.roi_toolbox.rois()) and (Part.ROIS not in choices.parts or choices.rois_mode == ADD)
        existing = (Part.GEOMETRY in choices.parts and keeps_rois
                    and not is_identity(placement_map(current, target_raw, source.state.geometry, target_raw)))
        return imported, existing

    # -- 1. the source ------------------------------------------------------------------------------------------------------

    def read_source(self, folder: Path) -> None:
        if self._preview is not None or self._starting:
            raise RuntimeError("An import is being previewed: Keep or Revert it first.")
        home, identity, facts = self._coordinator.home(), self.target_identity(), self.target_facts()
        grid = self._dataset.pixel_grid()

        def job(progress, cancelled) -> SourceRead:
            return read_source(Path(folder), target_home=home, target_identity=identity, target_facts=facts, target_grid=grid,
                               progress=progress, cancelled=cancelled)

        def done(result: object) -> str:
            self.source_read.emit(result)
            return f"Read {result.label}"  # type: ignore[attr-defined]

        self.task.run("Reading the source session", job, done, replace_running=True)  # a newer pick in the dialog replaces the older read

    # -- 2. merge and apply -------------------------------------------------------------------------------------------------

    def start(self, source: SourceRead, choices: ImportChoices, *, new_session_label: str | None = None, keep_when_ready: bool = False) -> None:
        """Merge and show the preview. ``new_session_label`` None: into the open session; else into a new session of that name, which starts
        blank and holds only the imported parts (maintainer, 2026-12-22). ``keep_when_ready``: the dialog's Import (no preview): Keep as
        soon as the result is in place."""
        why = self.why_not_now() or ("" if new_session_label is not None else self.why_not_into_open_session())
        if why:
            raise RuntimeError(why)
        before = capture_session(self._parts)
        current = snapshot_state(before) if new_session_label is None else SessionState(
            selected_cube=before.selected_cube, selected_wavelength=before.selected_wavelength
        )
        target = self.target_facts()
        self._starting = True
        self._keep_when_ready = keep_when_ready

        def job(_progress, _cancelled) -> MergedSession:
            return merge_parts(current, source.state, choices, same_dataset=source.same_dataset, source_facts=source.facts, target=target)

        def done(result: object) -> str:
            self._apply(source, choices, before, result, new_session_label)  # type: ignore[arg-type]
            return "Import ready to preview"

        self.task.failed.connect(self._start_failed)
        self.task.cancelled.connect(self._start_failed)
        self.task.run("Preparing the import", job, done)

    def _start_failed(self, *_args: object) -> None:
        self._disconnect_start()
        if self._preview is not None:
            self._revert_now("the mask could not be added")
        self._starting = False

    def _disconnect_start(self) -> None:
        for signal in (self.task.failed, self.task.cancelled):
            try:
                signal.disconnect(self._start_failed)
            except TypeError:
                pass

    def _apply(self, source: SourceRead, choices: ImportChoices, before: SessionState, merged: MergedSession, new_label: str | None) -> None:
        touched = (MODULE_PARTS - {"spectral", "mask_pointers"}) | {"selection"} if new_label is not None else merged.touched
        root = self._autosave.root()
        preview = _Preview(source, choices, before, merged, merged.state, frozenset(touched), root, self._autosave.not_saving_reason(), new_label)
        self._preview = preview
        if root is not None:
            self._autosave.set_root(root, enabled=False, reason=PREVIEW_REASON)  # writes anything still pending first, then holds
        undo_manager.hold(UNDO_HELD)
        self._pause_editing(PREVIEW_MESSAGE)
        apply_parts(merged.state, self._parts, touched)
        if merged.mask_add is None:
            self._show_preview()
            return
        # The imported mask is ORed into every mask from the first cube on, each warped into its own frame by the corrections now in place.
        corrections = self._parts.corrections
        plan = merged.mask_add
        from_cube = plan.mask.frame[0]
        changes = merged.state.mask_changes
        matrices = {
            change.frame: (np.eye(2, 3) if corrections is None else corrections.affine_between(plan.mask.frame, change.frame))
            for change in changes if change.frame[0] >= from_cube
        }

        def job(_progress, _cancelled):
            return add_mask(changes, plan, from_cube, lambda plane, _a, b: warp_boolean_mask_affine(plane, matrices[b], extend_edges=True))

        def done(result: object) -> str:
            state = replace(preview.state, mask_changes=result)  # type: ignore[arg-type]
            preview.state = state
            apply_parts(state, self._parts, {"mask"})
            self._show_preview()
            return "Mask added"

        self.task.run("Adding the mask", job, done)

    def _show_preview(self) -> None:
        self._disconnect_start()
        self._starting = False
        preview = self._preview
        assert preview is not None
        logger.info("session_parts.preview source=%s parts=%s into=%s", preview.source.label,
                    sorted(p.value for p in preview.choices.parts), "new" if preview.new_session_label else "open")
        self.preview_changed.emit(self.summary())
        if self._keep_when_ready:
            self._keep_when_ready = False
            QTimer.singleShot(0, self.keep)  # after this run of the task has ended (`keep` starts the next one)

    def summary(self) -> str:
        """What the preview shows, in one line, plus the report's notes (for the bar's tooltip)."""
        preview = self._preview
        if preview is None:
            return ""
        report = preview.merged.report
        parts = ", ".join(sorted(p.value.replace("_", " ") for p in preview.choices.parts))
        where = f"a new session \"{preview.new_session_label}\"" if preview.new_session_label else "this session"
        text = f"Previewing {parts} from {preview.source.label} in {where}."
        if report.rois_imported:
            text += f" {report.rois_imported} ROIs."
        if report.masks_imported:
            text += f" {report.masks_imported} masks."
        return text

    def notes(self) -> tuple[str, ...]:
        return () if self._preview is None else tuple(self._preview.merged.report.notes)

    # -- 4. keep or revert --------------------------------------------------------------------------------------------------

    def keep(self) -> None:
        preview = self._preview
        if preview is None or self.task.is_running():
            return
        entry = self._record_entry(preview)
        if preview.new_session_label is not None:
            self._keep_as_new_session(preview, entry)
            return
        root = preview.root
        assert root is not None

        def job(_progress, _cancelled) -> Path | None:
            backup = keep_session_copy(root, BEFORE_IMPORT_PREFIX)  # the file is still the state before the import: autosave was held
            append_record(root, {**entry, "backup": None if backup is None else backup.name})
            return backup

        def done(backup: object) -> str:
            self._end_preview()
            self._autosave.set_root(root, enabled=True)
            self._autosave.schedule()
            before, after, touched = preview.before, preview.state, preview.touched
            undo_manager.push(FunctionCommand(
                UNDO_LABEL, undo_fn=lambda: apply_parts(before, self._parts, touched), redo_fn=lambda: apply_parts(after, self._parts, touched)
            ))
            where = f" The session as it was is kept as {backup.name}." if isinstance(backup, Path) else ""  # type: ignore[union-attr]
            message = f"Imported from {preview.source.label}.{where}"
            logger.info("session_parts.kept source=%s backup=%s", preview.source.label, backup)
            self.finished.emit(message)
            return message

        self.task.run("Keeping the import", job, done)

    def _keep_as_new_session(self, preview: _Preview, entry: dict) -> None:
        home = self._coordinator.home()
        assert home is not None
        label = str(preview.new_session_label)
        # Stamped with the open dataset's pixel grid, the one its positions are in (a session without one would be moved when it opens).
        state, naming = replace(preview.state, pixel_grid=self._dataset.pixel_grid()), frame_naming(self._dataset)

        def job(_progress, cancelled) -> str:
            return write_new_session(home, label, state, naming, entry, cancelled)

        def done(session_id: object) -> str:
            self._revert_now("")  # the open session goes back as it was (its file was never written), then the new one opens
            self._coordinator.switch_to(str(session_id))
            message = f"New session \"{label}\" made from {preview.source.label} and opened."
            logger.info("session_parts.kept_as_new source=%s session=%s", preview.source.label, session_id)
            self.finished.emit(message)
            return message

        self.task.run("Writing the new session", job, done)

    def revert(self) -> None:
        if self._preview is None or self.task.is_running():
            return
        self._revert_now("Import reverted: nothing was changed.")

    def _revert_now(self, message: str) -> None:
        preview = self._preview
        if preview is None:
            return
        self._end_preview()
        apply_parts(preview.before, self._parts, preview.touched)
        if preview.root is not None and self._autosave.root() == preview.root:
            reason = preview.saving_reason
            self._autosave.set_root(preview.root, enabled=not reason, reason=reason)
        if message:
            logger.info("session_parts.reverted source=%s", preview.source.label)
            self.finished.emit(message)

    def _end_preview(self) -> None:
        self._preview = None
        self._starting = False
        undo_manager.release()
        self._pause_editing("")
        self.preview_changed.emit("")

    def _abandon(self, why: str) -> None:
        """The session or dataset changed under a preview (or a start): nothing was written, the restore that follows replaces the modules."""
        if self._preview is None and not self._starting:
            return
        self.task.invalidate()
        self._disconnect_start()
        if self._preview is not None:
            logger.info("session_parts.abandoned: %s", why)
            self._end_preview()
            self.finished.emit(f"The import preview was dropped: {why}. Nothing was saved.")
        self._starting = False

    def _record_entry(self, preview: _Preview) -> dict:
        source, choices = preview.source, preview.choices
        return {
            "at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": {
                "label": source.label,
                "dataset_folder": None if source.dataset_folder is None else str(source.dataset_folder),
                "session_id": source.session_id,
                "same_dataset": source.same_dataset,
                "dataset_differences": list(source.differences),
                "dataset_note": source.dataset_note,
            },
            "into": "new_session" if preview.new_session_label else "open_session",
            "parts": sorted(p.value for p in choices.parts),
            "rois_mode": choices.rois_mode,
            "mask_mode": choices.mask_mode,
            "mask_source": choices.mask_source,
            "mask_source_cube": mask_source_cube(source.state),
            "one_mask_key": None if choices.one_mask_key is None else list(choices.one_mask_key),
            "include_individual_masks": choices.include_individual_masks,
            "roi_placement": choices.placement,
            "existing_rois_follow": choices.existing_rois_follow,
            "placement_affine_source_to_target": [[float(v) for v in row] for row in preview.merged.placement],
            "report": preview.merged.report.to_json(),
        }
