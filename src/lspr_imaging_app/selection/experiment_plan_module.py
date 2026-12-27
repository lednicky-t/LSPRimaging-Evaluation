"""``ExperimentPlanModule``: the experiment steps as the user sees them, the dataset's measured steps with the user's edits on top.

Owner of one saved value, ``PlanEditsState`` (the session's ``"plan"`` block). The measured steps stay in the dataset's acquisition metadata and are never
written; this module reads them, applies the edits (`edits.apply_edits`) and hands the result out. Panels draw ``steps()`` and turn gestures into the
commands below; they keep no step state of their own.

- **Commands** each push one undo step (a drag is several `move_edge` calls inside an ``undo_manager`` batch, so it is one step). `steps_changed(reason)`
  tells a view what moved: ``"boundary"`` (a step's time range changed: anything computed from it may be stale), ``"label"`` and ``"color"`` (cosmetic),
  ``"reset"``, ``"restored"`` (a session was loaded), ``"dataset"`` (the dataset or its metadata changed).
- **Session restore** (`restore_state`) replaces the edits without an undo step and without a stored-file decision: edits that no longer match the
  dataset's steps are listed in `warnings()` (and logged) and not applied. The module does not clear itself on `dataset_loaded` for the same reason
  `FrameRolesModule` does not: the session restore runs after the load and must not be undone by a second reset. `dataset_cleared` does reset.
- The steps are computed on demand and cached against the measured plan object and the state, so a dataset replaced or re-imported is picked up without
  any other wiring.
- **A plan can be started by hand**: a dataset without measured steps takes added steps like any other; they are the whole plan then, saved in the same ``"plan"`` block.
- **A dataset without image timestamps counts its steps in cubes** (`plan/clock.py`). Whoever needs to know where a cube lies, to place or fill a step, asks **here**
  (`cube_start`, `cube_spans`, `data_end`, `membership`), not the dataset, whose ``..._unix_ms`` queries are empty then.
- **Structure and evaluation roles.** `remove_steps`, `restore_removed`, `unify_steps` and `add_step` change which steps exist (reason ``"structure"``: the bar's
  selection is by index, so a view clears it, and the smoothing pieces and the step statistics are made from the steps, so they are redrawn like after a moved boundary).
  `set_role` names the baseline or the signal step of an evaluation pair (reason ``"roles"``, cosmetic); `clear_pair` empties both roles of a pair in one undo step. **Other panels read the steps and the roles from here**: `steps()` (each
  has ``order``, the number the user sees, and ``ref``, which stays the same when steps are added or removed), `step_by_ref`, `baseline_step(pair)` / `signal_step(pair)`, and
  `cubes_of(step)`, the whole cubes of a step. A role whose step is removed is cleared and `notice(text)` says so.
- **Batch edits**: `plan_batch` (what a shrink or an offset of many steps would do: the preview) and `apply_batch` (one undo step, reason ``"boundary"``); the rules are in
  `plan/batch_edit.py`. Steps may overlap afterwards.
- **The S_bulk set**: the steps of the bulk sensitivity fit (`bulk_steps()`, any number, chip ``Sb``). `add_to_bulk` / `remove_from_bulk` / `clear_bulk` are
  undoable, reason ``"roles"`` like the pairs (the numbers are derived from the step means already computed).
- **Refractive indices**: the second saved value, `ri_table()` (the session's ``"refractive_index"`` block; `plan/refractive_index.py`),
  one RI per solution, given to every step whose first note name is that solution (`ri_usage`). `import_ri_file` replaces it (not undoable, like a
  metadata import; the table is a copy, so later edits of the file change nothing until it is imported again). `check_ri_file`, called by the session
  wiring once autosave is on for the session, starts the look, and its answer (`_apply_ri_file_look`) imports ``RIs.txt`` from the dataset folder when the session has no table, and only *reports* a file that
  changed since its import (`ri_file_changed`): new values are never taken in silently. `ri_changed` / `ri_notice(text)` tell the views and the status bar.
  The look (list the dataset folder, read the file) runs off the GUI thread (`ri_look`, `ri_file_look_task.py`: a stat per file of a 79,000-file
  folder froze the window for ~30 minutes); only a user's import reads the ~1 KB file on the GUI thread.
- **Editing the refractive indices**: the imported table is never changed; the user's edits are a *working table* on top of it (`RiTable.rows`, same session
  block, schema 1.9). `ri_edit` (one cell), `ri_set_steps` (assign a row to steps by hand, or back to "by its name"), `ri_add_row` / `ri_add_row_for`, `ri_remove_row`,
  `ri_revert_row`, `ri_restore_removed`, `ri_revert_all` each make one undo step and emit `ri_changed`, so everything that reads `ri_table()` / `ri_of_step` (the S_bulk
  columns, the bulk plot, the plan bar) recalculates by the paths that already follow an import; no scan is touched, the RIs never enter it. A value that differs from the
  import comes back flagged (`SolutionRi.edited`). An undo is skipped, with a notice, when the table was replaced by an import since. Importing a file replaces the table and
  drops the edits: the menu asks first (`FileMenuController.import_refractive_indices`). A refused edit raises `ri.RiEditError` (a sentence for the user) and changes nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal

from lspr_core import ImagingPlan

from ..analysis.step_stats import StepMembership, assign_cubes
from ..dataset.module import DatasetModule
from ..diagnostics import instrumented
from ..plan import batch_edit, edits
from ..plan import refractive_index as ri
from ..plan.axis_map import AxisMap
from ..plan.clock import PlanClock
from ..plan.edits import AppliedPlan, Edge, EffectiveStep, Reach, Role, Side
from ..plan.lbl import lbl_indices
from ..plan.state import LblSeries, PlanEditsState, StepRef
from ..undo import FunctionCommand, undo_manager
from .ri_file_look_task import RiFileLookTask

logger = logging.getLogger(__name__)

REASON_STRUCTURE = "structure"
REASON_ROLES = "roles"
REASON_BOUNDARY = "boundary"
REASON_LABEL = "label"
REASON_COLOR = "color"
REASON_RESET = "reset"
REASON_RESTORED = "restored"
REASON_DATASET = "dataset"


@dataclass(frozen=True)
class _StepLookup:
    """The steps of one applied plan indexed by ``ref``, each with its RI, and the S_bulk steps: made once per applied plan and RI table (both are replaced, never changed
    in place, so their identity says when to make it again). The step table asks for a step and its RI once per cell, ~450,000 times for 1,700 ROIs and 240 steps."""

    applied: AppliedPlan
    ri_table: ri.RiTable | None
    by_ref: dict[StepRef, EffectiveStep]
    ri_by_ref: dict[StepRef, ri.SolutionRi | None]
    bulk: tuple[EffectiveStep, ...]


class ExperimentPlanModule(QObject):
    steps_changed = pyqtSignal(str)  # reason, see the module docstring
    notice = pyqtSignal(str)  # a plain sentence for the user: a role was cleared, a step could not be added
    ri_changed = pyqtSignal()  # the RI table was imported, restored or cleared, or the folder's file was found changed
    ri_notice = pyqtSignal(str)  # a sentence for the status bar: RIs.txt imported automatically, or changed since its import

    def __init__(self, dataset: DatasetModule, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._dataset = dataset
        self._state = PlanEditsState()
        self._move_origin: tuple[tuple, PlanEditsState] | None = None  # (steps, edits) when a drag that slides whole steps began (`begin_move`)
        self._cache: tuple[ImagingPlan | None, PlanEditsState, PlanClock | None, AppliedPlan] | None = None
        self._clock: tuple[object, PlanClock] | None = None  # (the metadata it was made from, the clock)
        self._ri_table: ri.RiTable | None = None
        self._lookup: _StepLookup | None = None
        self._lbl_found: tuple[AppliedPlan, LblSeries | None, tuple[EffectiveStep, ...]] | None = None  # `lbl_steps` for an applied plan and series
        self._ri_file_changed = False
        self.ri_wavelength_nm: float | None = None
        """The refractometer's wavelength (Preferences; None: not given), stamped on a table when it is imported."""
        dataset.dataset_loaded.connect(self._on_dataset_loaded)
        dataset.metadata_changed.connect(self._on_dataset_loaded)  # the plan and its clock come from the metadata
        dataset.dataset_cleared.connect(self._on_dataset_cleared)
        self.ri_look = RiFileLookTask(self)  # the look for RIs.txt in the dataset folder (off the GUI thread); the app shows it in the status bar
        self.ri_look.completed.connect(self._apply_ri_file_look)

    # -- queries ------------------------------------------------------------------------------------------------------------

    def measured_plan(self) -> ImagingPlan | None:
        """The dataset's own steps, exactly as measured (None: no dataset, no metadata or no steps recorded)."""
        metadata = self._dataset.acquisition_metadata()
        return None if metadata is None else metadata.plan

    def applied(self) -> AppliedPlan:
        plan, clock = self.measured_plan(), self.clock()
        if self._cache is not None and self._cache[0] is plan and (self._cache[1] is self._state or self._cache[1] == self._state) and self._cache[2] is clock:
            return self._cache[3]
        applied = edits.apply_edits(plan, self._state, clock)
        self._cache = (plan, self._state, clock, applied)
        return applied

    # -- the clock the steps are placed on (`plan/clock.py`) -------------------------------------------------------------------

    def clock(self) -> PlanClock | None:
        """The dataset's clock: its image timestamps, or, when it has none, its cube numbers. None without a dataset. Made once per dataset and metadata."""
        metadata = self._dataset.acquisition_metadata()
        if self._clock is not None and self._clock[0] is metadata:
            return self._clock[1]
        cubes = self._dataset.spectral_cubes()
        if not cubes:
            return None
        end = self._dataset.data_end_unix_ms()
        clock = PlanClock.counting_cubes(cubes) if end is None else PlanClock.timed(cubes, [self._dataset.cube_start_unix_ms(c) for c in cubes], end)
        self._clock = (self._dataset.acquisition_metadata(), clock)  # asked again: reading the timings may have replaced the object
        return clock

    def by_cube(self) -> bool:
        """The dataset has no image timestamps: steps are counted in cubes, and nothing about them is in seconds."""
        clock = self.clock()
        return clock is not None and clock.by_cube

    def cube_start(self, cube: int) -> int | None:
        """Where cube `cube` starts on the steps' clock (None: unknown)."""
        return self.clock().start(cube) if self.by_cube() else self._dataset.cube_start_unix_ms(cube)

    def cube_spans(self, cubes: Sequence[int]) -> tuple[np.ndarray, np.ndarray]:
        """The first and the last position of each cube on the steps' clock, NaN where unknown (`DatasetModule.cube_spans_unix_ms` for a dataset with timestamps)."""
        return self.clock().spans(cubes) if self.by_cube() else self._dataset.cube_spans_unix_ms(cubes)

    def data_end(self) -> int | None:
        """Just after the last cube on the steps' clock."""
        return self.clock().end if self.by_cube() else self._dataset.data_end_unix_ms()

    def data_start(self) -> int | None:
        """Where the first cube of the dataset (the first one with a time) starts on the steps' clock: how far back a step can reach. None without one."""
        clock = self.clock()
        if clock is None:
            return None
        known = clock.starts[np.isfinite(clock.starts)]
        return int(known.min()) if known.size else None

    def membership(self, cubes: Sequence[int], steps: Sequence[EffectiveStep] | None = None) -> StepMembership:
        """Which of `cubes` belong to which step (`step_stats.assign_cubes`; `steps`: default all of them)."""
        return assign_cubes(self.steps() if steps is None else steps, *self.cube_spans(cubes))

    def steps(self) -> tuple[EffectiveStep, ...]:
        """The steps to draw, in time order: measured, with the user's edits applied."""
        return self.applied().steps

    def warnings(self) -> tuple[str, ...]:
        """What was wrong with the saved edits (ones that match no step of this dataset, times out of order)."""
        return self.applied().warnings

    def has_steps(self) -> bool:
        return bool(self.steps())

    def state(self) -> PlanEditsState:
        return self._state

    def step_by_ref(self, ref: StepRef | None) -> EffectiveStep | None:
        """The step a reference names (None: no reference, or that step does not exist any more)."""
        if ref is None:
            return None
        return self._step_lookup().by_ref.get(ref)

    def _step_lookup(self) -> _StepLookup:
        applied, table = self.applied(), self._ri_table
        found = self._lookup
        if found is not None and found.applied is applied and found.ri_table is table:
            return found
        by_ref: dict[StepRef, EffectiveStep] = {}
        for step in applied.steps:
            by_ref.setdefault(step.ref, step)  # (refs are unique; were one not, the first step in time order is the one named, as a search would find)
        ri_by_ref = {ref: None if table is None else table.find_for_step(ref, step.label) for ref, step in by_ref.items()}
        bulk_refs = set(self._state.bulk)
        bulk = tuple(step for step in applied.steps if step.ref in bulk_refs)
        self._lookup = _StepLookup(applied, table, by_ref, ri_by_ref, bulk)
        return self._lookup

    def baseline_step(self, pair: int = 1) -> EffectiveStep | None:
        found = self._state.pair(pair)
        return None if found is None else self.step_by_ref(found.baseline)

    def signal_step(self, pair: int = 1) -> EffectiveStep | None:
        found = self._state.pair(pair)
        return None if found is None else self.step_by_ref(found.signal)

    def bulk_steps(self) -> tuple[EffectiveStep, ...]:
        """The steps of the S_bulk set that exist now, in time order (a reference whose step is gone is skipped)."""
        return self._step_lookup().bulk

    def has_removed(self) -> bool:
        return bool(self._state.removed)

    def cubes_of(self, step: EffectiveStep) -> tuple[int, ...]:
        """The whole cubes of `step` in cube order (a cube that straddles the step's edge belongs to neither step; `analysis.step_stats.assign_cubes`). Empty without a
        dataset or timing."""
        cubes = self._dataset.spectral_cubes()
        if not cubes:
            return ()
        used = self.membership(cubes, (step,)).used[0]
        return tuple(int(c) for c in np.asarray(cubes)[used])

    def axis_map(self, cubes: list[int], x: list[float]) -> AxisMap | None:
        """The time <-> x map of the cubes the Sensorgram plots (`x`: the plot's x of each, same order). None when it cannot be built (no timing)."""
        return AxisMap.build([self.cube_start(cube) for cube in cubes], x)

    def snap_grid_unix_ms(self, cubes: list[int]) -> np.ndarray:
        """Where a dragged edge may land: the start time of each plotted cube, and the start and the end of the data (they differ from the plotted ones while only part of the
        dataset is drawn)."""
        points = [self.cube_start(cube) for cube in cubes]
        points.extend((self.data_start(), self.data_end()))
        return np.unique(np.array([p for p in points if p is not None], dtype=np.float64))

    # -- session restore ----------------------------------------------------------------------------------------------------

    @instrumented("ExperimentPlanModule.restore_state")
    def restore_state(self, state: PlanEditsState) -> None:
        """Replace the edits as a session load does (not undo-tracked, but emits)."""
        self._state = state
        for warning in self.applied().warnings:
            logger.warning("Plan edits: %s", warning)
        self.steps_changed.emit(REASON_RESTORED)

    def _on_dataset_loaded(self, _dataset: object) -> None:
        self._clock = None
        self.steps_changed.emit(REASON_DATASET)

    def _on_dataset_cleared(self) -> None:
        self._clock = None
        self._state = PlanEditsState()
        self.ri_look.discard()
        self.steps_changed.emit(REASON_DATASET)
        self._set_ri_table(None, changed_file=False)

    # -- refractive indices -------------------------------------------------------------------------------------------------

    def ri_table(self) -> ri.RiTable | None:
        return self._ri_table

    def ri_file_changed(self) -> bool:
        """The dataset folder's RIs.txt differs from the imported copy (checked when the session opened)."""
        return self._ri_file_changed

    def ri_usage(self) -> ri.RiUsage:
        """The table seen through the steps: which solutions have an RI (and their steps), which steps' solutions have none, which rows are unused."""
        return ri.usage(self._ri_table, ((step.order, step.label, step.ref) for step in self.steps()))

    def ri_of_step(self, step: EffectiveStep) -> ri.SolutionRi | None:
        """The RI a step uses: the row the user assigned it to by hand, else the row named like its note's first name (None: none, or the row has no value yet)."""
        if self._ri_table is None:
            return None
        ref = step.ref
        lookup = self._step_lookup()
        if lookup.by_ref.get(ref) is step:  # one of the steps of now: its RI is worked out already (a step object from elsewhere, an older plan, is looked up afresh)
            return lookup.ri_by_ref[ref]
        return self._ri_table.find_for_step(ref, step.label)

    def ri_edited_values_used_by(self, steps: Sequence[EffectiveStep]) -> list[tuple[ri.SolutionRi, str]]:
        """The edited values (and what the import had, "" for an added row) that `steps` take their RI from: what a result built from these steps should say it used."""
        table = self._ri_table
        found: list[tuple[ri.SolutionRi, str]] = []
        if table is None:
            return found
        seen: set[int] = set()
        for step in steps:
            index = table.row_index_for_step(step.ref, step.label)
            if index is None or index in seen:
                continue
            seen.add(index)
            row = table.working()[index]
            value = table.solution_for(row)
            if value is not None and value.edited:
                found.append((value, table.imported_text(row)))
        return found

    def experiment_day(self) -> date | None:
        """The local calendar day the first step started (what an RI measurement's age is counted to); None without steps or without image timestamps."""
        steps = self.steps()
        if not steps or self.by_cube():
            return None
        return datetime.fromtimestamp(min(step.start_unix_ms for step in steps) / 1000.0).date()

    def restore_ri_table(self, table: ri.RiTable | None) -> None:
        """As a session load does: not undo-tracked, no file look (that is `check_ri_file`, once saving is on)."""
        self._set_ri_table(table, changed_file=False)

    @instrumented("ExperimentPlanModule.import_ri_file")
    def import_ri_file(self, path: Path) -> ri.RiTable:
        """Read `path` and make it the table (replacing any). Raises `RiFileError` / `OSError`, leaving the old table as it was."""
        return self._import_ri_bytes(Path(path).read_bytes(), Path(path))

    def _import_ri_bytes(self, data: bytes, path: Path) -> ri.RiTable:
        table = ri.table_from_bytes(data, path.name, wavelength_nm=self.ri_wavelength_nm, now_utc=datetime.now(timezone.utc))
        self._set_ri_table(table, changed_file=False)
        logger.info("Refractive indices imported from %s: %d solutions, wavelength %s nm", path, len(table.solutions), self.ri_wavelength_nm)
        return table

    def check_ri_file(self) -> None:
        """Start the look for RIs.txt in the dataset folder (off the GUI thread; the answer comes to `_apply_ri_file_look`): imported when the session
        has no table, reported when it changed since the import. A file that cannot be read is reported, not imported."""
        self.ri_look.look(self._dataset.dataset_home())

    def stop_ri_file_look(self) -> None:
        """The session is being left: a look still running is cancelled and its answer dropped."""
        self.ri_look.discard()

    def _apply_ri_file_look(self, look: ri.RiFileLook) -> None:
        """GUI thread: what the look found (`RiFileLook`). Nothing found is nothing to say."""
        path = look.path
        if path is None:
            return
        if look.data is None:
            self.ri_notice.emit(f"{path.name} could not be read: {look.error}")
            return
        data = look.data
        if self._ri_table is None:
            try:
                self._import_ri_bytes(data, path)
            except (ri.RiFileError, OSError) as exc:
                self.ri_notice.emit(f"{path.name} in the dataset folder was not imported: {exc}")
                return
            self.ri_notice.emit(f"Refractive indices imported from {path.name} in the dataset folder.")
            return
        changed = ri.checksum(data) != self._ri_table.sha256
        if changed != self._ri_file_changed:
            self._ri_file_changed = changed
            self.ri_changed.emit()
        if changed:
            self.ri_notice.emit(
                f"{path.name} has changed since its refractive indices were imported; the imported values are still used "
                "(File -> Import -> Refractive Indices... takes the new ones)."
            )

    def _set_ri_table(self, table: ri.RiTable | None, *, changed_file: bool) -> None:
        if table == self._ri_table and changed_file == self._ri_file_changed:
            return
        self._ri_table = table
        self._ri_file_changed = changed_file
        self.ri_changed.emit()

    # -- editing the refractive indices --------------------------------------------------------------------------

    def _ri_rows(self) -> tuple[ri.RiRow, ...]:
        return () if self._ri_table is None else self._ri_table.working()

    @instrumented("ExperimentPlanModule.ri_edit")
    def ri_edit(self, index: int, field: str, text: str) -> bool:
        """Change one cell of row `index` of the working table: `field` is ``name``, ``ri``, ``std``, ``temp_c``, ``n`` or ``measured_on`` (`ri.edit_row`). Raises
        `ri.RiEditError` (and changes nothing) when the text is refused. False when the value is the one it was."""
        return self._commit_ri_rows("Edit refractive index", ri.edit_row(self._ri_rows(), index, field, text))

    @instrumented("ExperimentPlanModule.ri_set_steps")
    def ri_set_steps(self, index: int, text: str) -> bool:
        """Assign row `index` to the steps written in `text` (``1, 3-5, 9``: the numbers the user sees), by hand; empty text gives the row back to its name. Raises `ri.RiEditError`."""
        numbers = ri.parse_step_numbers(text)
        by_number = {step.order: step for step in self.steps()}
        unknown = [number for number in numbers if number not in by_number]
        if unknown:
            raise ri.RiEditError(
                f"there is no step {unknown[0]} (this experiment has {len(by_number)} steps)" if by_number else "this experiment has no steps to assign"
            )
        number_of = {step.ref: number for number, step in by_number.items()}
        rows = ri.set_row_steps(
            self._ri_rows(), index, tuple(by_number[number].ref for number in numbers) or None, describe=lambda ref: f"step {number_of.get(ref, '?')}"
        )
        return self._commit_ri_rows("Assign refractive index to steps", rows)

    @instrumented("ExperimentPlanModule.ri_add_row")
    def ri_add_row(self) -> int:
        """A blank row at the end, to be filled in (one waiting already is reused). Returns its index in the working table."""
        rows, index = ri.add_row(self._ri_rows())
        self._commit_ri_rows("Add refractive index row", rows)
        return index

    @instrumented("ExperimentPlanModule.ri_add_row_for")
    def ri_add_row_for(self, name: str, ri_text: str) -> bool:
        """A new row for a solution of the steps that has none, with the RI typed for it. Raises `ri.RiEditError`."""
        return self._commit_ri_rows("Add refractive index", ri.add_row_with(self._ri_rows(), name, ri_text))

    @instrumented("ExperimentPlanModule.ri_remove_row")
    def ri_remove_row(self, index: int) -> bool:
        """Take row `index` out of the working table (an imported row can be put back: `ri_restore_removed`)."""
        return self._commit_ri_rows("Remove refractive index row", ri.remove_row(self._ri_rows(), index))

    @instrumented("ExperimentPlanModule.ri_revert_row")
    def ri_revert_row(self, index: int) -> bool:
        """Row `index` back as imported (an added row is removed)."""
        table = self._ri_table
        return False if table is None else self._commit_ri_rows("Revert refractive index row", ri.revert_row(table.working(), index, table.imported_rows()))

    @instrumented("ExperimentPlanModule.ri_restore_removed")
    def ri_restore_removed(self, base: str) -> bool:
        """Put the imported row `base` (``RiRow.base``) back, as imported. Raises `ri.RiEditError` when a name taken since is in the way."""
        table = self._ri_table
        return False if table is None else self._commit_ri_rows("Restore refractive index row", ri.restore_row(table.working(), base, table.imported_rows()))

    @instrumented("ExperimentPlanModule.ri_revert_all")
    def ri_revert_all(self) -> bool:
        """Every edit undone at once: the table as imported (a table started by hand has no import: it ends up empty)."""
        table = self._ri_table
        return False if table is None or not table.has_edits() else self._commit_ri_rows("Revert refractive index edits", table.imported_rows())

    def _commit_ri_rows(self, label: str, rows: tuple[ri.RiRow, ...]) -> bool:
        """`rows` become the working table, as one undo step. A table started by hand (no file) is made for the first row; one left with nothing is dropped again."""
        old = self._ri_table
        base = old if old is not None else ri.RiTable(
            source_name=ri.HAND_SOURCE_NAME, sha256="", imported_at_utc=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            wavelength_nm=self.ri_wavelength_nm, solutions=(),
        )
        new = base.with_rows(rows)
        if not new.solutions and new.rows is None:
            new = None
        if new == old:
            return False
        self._set_ri_table(new, changed_file=self._ri_file_changed)
        undo_manager.push(FunctionCommand(label, undo_fn=lambda: self._swap_ri(new, old), redo_fn=lambda: self._swap_ri(old, new)))
        return True

    def _swap_ri(self, expected: ri.RiTable | None, target: ri.RiTable | None) -> None:
        """Undo / redo of an edit: only while the table is still the one the edit made (an import since would be overwritten by an old copy)."""
        if self._ri_table != expected:
            self.ri_notice.emit("The refractive index table was replaced since that edit (a new import), so the edit was not undone or redone.")
            return
        self._set_ri_table(target, changed_file=self._ri_file_changed)

    # -- commands (undoable) ------------------------------------------------------------------------------------------------

    def _set_state(self, state: PlanEditsState, reason: str) -> None:
        self._state = state
        self.steps_changed.emit(reason)

    def _commit(self, label: str, reason: str, new: PlanEditsState) -> bool:
        old = self._state
        if old == new:
            return False
        self._set_state(new, reason)
        # `merge_key=self`: the two closures are whole-state snapshots, so the many commits of one drag (one per mouse move) become one command: undoing a drag of 50 moves
        # used to run 50 `_set_state` calls, each redrawing the table (3 - 6 s, app log 2026-11-30)
        undo_manager.push(FunctionCommand(label, undo_fn=lambda: self._set_state(old, reason), redo_fn=lambda: self._set_state(new, reason), merge_key=self))
        return True

    def _step(self, index: int) -> EffectiveStep | None:
        steps = self.steps()
        return steps[index] if 0 <= index < len(steps) else None

    @instrumented("ExperimentPlanModule.move_edge")
    def move_edge(self, index: int, edge: Edge, target_unix_ms: float, grid_unix_ms: np.ndarray, *, together: bool = False) -> bool:
        """Move the start or end of step `index` towards a time, snapped to `grid_unix_ms` (`snap_grid_unix_ms`). Only that step changes and it stops at its
        neighbour's edge; with `together`, a boundary shared with the neighbouring step moves both. Call it inside ``undo_manager.begin_batch`` /
        ``end_batch`` for a drag. True when something moved."""
        if self._step(index) is None:
            return False
        grid = np.asarray(grid_unix_ms, dtype=np.float64)
        spacing = np.diff(grid) if grid.size > 1 else np.empty(0)
        min_length = max(edits.MIN_LENGTH_MS, int(np.median(spacing))) if spacing.size else edits.MIN_LENGTH_MS  # a step keeps at least one cube
        new = edits.move_edge(self.steps(), self._state, index, edge, target_unix_ms, grid, together=together, min_length_ms=min_length)
        return self._commit("Move step boundary", REASON_BOUNDARY, new)

    def begin_move(self) -> None:
        """A drag that slides whole steps starts: remember the steps as they are, so every `move_steps` of the drag is measured from where it began (the pointer's distance from the
        press, not from the last move: snapping to a cube would otherwise drift). `end_move` ends it."""
        self._move_origin = (self.steps(), self._state)

    def end_move(self) -> None:
        self._move_origin = None

    @instrumented("ExperimentPlanModule.move_steps")
    def move_steps(self, indices: list[int] | tuple[int, ...], delta_ms: float, grid_unix_ms: np.ndarray) -> bool:
        """Slide the steps `indices` along time by about `delta_ms` (all by the same amount, lengths kept, the earliest one's start snapped to a cube start of `grid_unix_ms`; see
        `edits.move_steps`). Inside `begin_move` / `end_move` the amount is measured from the steps as they were at `begin_move`. Call it inside an ``undo_manager`` batch for a drag.
        True when something moved."""
        steps, state = self._move_origin if self._move_origin is not None else (self.steps(), self._state)
        return self._commit("Move steps", REASON_BOUNDARY, edits.move_steps(steps, state, indices, delta_ms, grid_unix_ms))

    @instrumented("ExperimentPlanModule.set_label")
    def set_label(self, index: int, text: str) -> bool:
        """The user's note for step `index` (empty: back to the measured note)."""
        step = self._step(index)
        return step is not None and self._commit("Edit step text", REASON_LABEL, edits.set_label(self._state, step, text))

    @instrumented("ExperimentPlanModule.set_color")
    def set_color(self, index: int, color: str | None) -> bool:
        """The user's colour for step `index` (``#rrggbb``), or None for the default colour."""
        step = self._step(index)
        if step is None:
            return False
        return self._commit("Colour step" if color else "Default step colour", REASON_COLOR, edits.set_color(self._state, step, color))

    @instrumented("ExperimentPlanModule.set_colors")
    def set_colors(self, indices: list[int] | tuple[int, ...], color: str | None) -> bool:
        """The same colour for several steps (None: the default colours), as one undo step."""
        steps = self.steps()
        state = self._state
        for index in indices:
            if 0 <= index < len(steps):
                state = edits.set_color(state, steps[index], color)
        return self._commit("Colour steps" if color else "Default step colours", REASON_COLOR, state)

    @instrumented("ExperimentPlanModule.reset_steps")
    def reset_steps(self, indices: list[int] | tuple[int, ...]) -> bool:
        """Several steps back to the measured boundaries, note and colour, as one undo step."""
        steps = self.steps()
        state = self._state
        for index in indices:
            if 0 <= index < len(steps):
                state = edits.reset_step(state, steps[index])
        return self._commit("Reset steps", REASON_RESET, state)

    @instrumented("ExperimentPlanModule.reset_step")
    def reset_step(self, index: int) -> bool:
        step = self._step(index)
        return step is not None and self._commit("Reset step", REASON_RESET, edits.reset_step(self._state, step))

    @instrumented("ExperimentPlanModule.reset_all")
    def reset_all(self) -> bool:
        """Every measured step as measured: no edits, none removed, none added."""
        new = edits.reset_all(self._state)
        changes_structure = bool(self._state.removed or self._state.added)  # then the steps are numbered differently afterwards: a view clears its selection
        return self._commit("Reset all steps", REASON_STRUCTURE if changes_structure else REASON_RESET, new)

    # -- structure: remove, restore, unify, add -------------------------------------------------------------------------------

    def _commit_structure(self, label: str, new: PlanEditsState) -> bool:
        """Commit a change of which steps exist, and say which roles it cleared."""
        lost = edits.roles_lost(self._state, new)
        changed = self._commit(label, REASON_STRUCTURE, new)
        if changed and lost:
            self.notice.emit(f"Cleared the {' and the '.join(lost)}: that step is gone.")
        return changed

    @instrumented("ExperimentPlanModule.remove_steps")
    def remove_steps(self, indices: list[int] | tuple[int, ...]) -> bool:
        """Take these steps away (by index into `steps()`): a measured step is hidden and can be restored, a step the user added is deleted."""
        new = edits.remove_steps(self.steps(), self._state, indices)
        return self._commit_structure("Remove steps" if len(indices) > 1 else "Remove step", new)

    @instrumented("ExperimentPlanModule.restore_removed")
    def restore_removed(self) -> bool:
        return self._commit("Restore removed steps", REASON_STRUCTURE, edits.restore_removed(self._state))

    def can_unify(self, indices: list[int] | tuple[int, ...]) -> bool:
        return edits.can_unify(self.steps(), indices)

    @instrumented("ExperimentPlanModule.unify_steps")
    def unify_steps(self, indices: list[int] | tuple[int, ...]) -> bool:
        """Each group of these steps that follow each other becomes one step (`edits.unify`); steps with an unselected step between them stay apart. False when no two follow
        each other. One undo step."""
        return self._commit_structure("Unify steps", edits.unify(self.steps(), self._state, indices))

    def unify_groups(self, indices: list[int] | tuple[int, ...]) -> list[tuple[tuple, tuple[tuple, ...]]]:
        """The groups `unify_steps` would join, by step reference: ``(the step that stays, the steps it takes in)``. Ask before the change."""
        return edits.unify_groups(self.steps(), indices)

    def unify_runs(self, indices: list[int] | tuple[int, ...]) -> list[list[int]]:
        """The groups `unify_steps` would join, as indices into `steps()` before the change (for a view that wants to select the results)."""
        return edits.unify_runs(self.steps(), indices)

    @instrumented("ExperimentPlanModule.add_step")
    def add_step(self, index: int, side: Side, grid_unix_ms: np.ndarray) -> StepRef | None:
        """A new empty step in front of or behind step `index`, snapped to `grid_unix_ms` (`snap_grid_unix_ms`). Returns its reference, or None when there is no room."""
        grid = np.asarray(grid_unix_ms, dtype=np.float64)
        new, ref = edits.add_step(self.steps(), self._state, index, side, grid, min_length_ms=self._min_step_length(grid))
        if ref is None:
            self.notice.emit("There is no room for a new step there: the step is too short to share.")
            return None
        self._commit("Add step", REASON_STRUCTURE, new)
        return ref

    def _step_at(self, at_unix_ms: float, grid_unix_ms: np.ndarray, reach: Reach) -> tuple[PlanEditsState, StepRef | None]:
        grid = np.asarray(grid_unix_ms, dtype=np.float64)
        return edits.add_step_at(self.steps(), self._state, at_unix_ms, grid, reach=reach, min_length_ms=self._min_step_length(grid), by_cube=self.by_cube())

    def can_add_step_at(self, at_unix_ms: float, grid_unix_ms: np.ndarray, reach: Reach = "end") -> bool:
        """Whether `add_step_at` would find room there, without changing anything (a menu offers the command only then). Cheap (a few steps)."""
        return self._step_at(at_unix_ms, grid_unix_ms, reach)[1] is not None

    @instrumented("ExperimentPlanModule.add_step_at")
    def add_step_at(self, at_unix_ms: float, grid_unix_ms: np.ndarray, reach: Reach = "end") -> StepRef | None:
        """A new empty step with one edge at `at_unix_ms` (the cursor, moved to the nearest point of `grid_unix_ms`), with no other step chosen. `reach` ``"end"``: it starts there
        and runs to the next step or the end of the data; ``"start"``: it ends there and begins at the step before or the start of the data. Inside a step, that step is cut at the
        cursor and the new step takes the part on that side. Returns its reference, or None when there is no room."""
        new, ref = self._step_at(at_unix_ms, grid_unix_ms, reach)
        if ref is None:
            side = "before" if reach == "start" else "after"
            self.notice.emit(f"There is no room for a new step {side} the cursor: it is on an edge of a step or of the data, or too close to one. Move the cursor to another cube.")
            return None
        self._commit("Add step", REASON_STRUCTURE, new)
        return ref

    @instrumented("ExperimentPlanModule.split_step_at")
    def split_step_at(self, at_unix_ms: float, grid_unix_ms: np.ndarray) -> StepRef | None:
        """The step the cursor is inside, cut in two at `at_unix_ms` (moved to the nearest point of `grid_unix_ms`): the step keeps its first part and everything it has, the second
        part is a new step with the same note and colour. Returns the new step's reference, or None when there is nothing to split there."""
        grid = np.asarray(grid_unix_ms, dtype=np.float64)
        new, ref = edits.split_step(self.steps(), self._state, at_unix_ms, grid, min_length_ms=self._min_step_length(grid))
        if ref is None:
            self.notice.emit("There is no step to split at the cursor: it has to be inside a step, not on its first cube and not between steps. Move the cursor to another cube.")
            return None
        self._commit("Split step", REASON_STRUCTURE, new)
        return ref

    def plan_batch(self, spec: batch_edit.BatchSpec, indices: Sequence[int], grid_unix_ms: np.ndarray) -> batch_edit.BatchPlan:
        """What a batch edit (`batch_edit.BatchSpec`: shrink or offset) would do to the steps at `indices`, without changing anything: the live preview. Cheap (a few steps)."""
        grid = np.asarray(grid_unix_ms, dtype=np.float64)
        return batch_edit.plan_batch(self.steps(), indices, spec, grid, self._min_step_length(grid))

    @instrumented("ExperimentPlanModule.apply_batch")
    def apply_batch(self, spec: batch_edit.BatchSpec, indices: Sequence[int], grid_unix_ms: np.ndarray) -> batch_edit.BatchPlan:
        """Shrink or offset the steps at `indices` (positions in `steps()`) as one undo step. A step that cannot take it stays as it is; the notice says how many. Returns the plan
        that was applied (its `changes` are empty when nothing moved)."""
        plan = self.plan_batch(spec, indices, grid_unix_ms)
        if plan.changes:
            label = "Shrink steps" if spec.kind == batch_edit.KIND_SHRINK else "Offset steps"
            self._commit(label, REASON_BOUNDARY, batch_edit.apply_batch(self.steps(), self._state, plan))
        self.notice.emit(batch_edit.status_text(plan, spec, done=True))
        return plan

    @staticmethod
    def _min_step_length(grid: np.ndarray) -> int:
        """A step keeps at least one cube: the median spacing of the grid (`snap_grid_unix_ms`)."""
        spacing = np.diff(grid) if grid.size > 1 else np.empty(0)
        return max(edits.MIN_LENGTH_MS, int(np.median(spacing))) if spacing.size else edits.MIN_LENGTH_MS

    # -- evaluation roles ---------------------------------------------------------------------------------------------------

    @instrumented("ExperimentPlanModule.set_role")
    def set_role(self, role: Role, index: int | None, pair: int = 1) -> bool:
        """Make step `index` the baseline or the signal of evaluation pair `pair`; None clears that role. Naming the pair's other step moves it (a step is not both)."""
        step = self._step(index) if index is not None else None
        if index is not None and step is None:
            return False
        label = f"{'Baseline' if role == 'baseline' else 'Signal'} step"
        return self._commit(label, REASON_ROLES, edits.set_role(self._state, pair, role, None if step is None else step.ref))

    @instrumented("ExperimentPlanModule.clear_pair")
    def clear_pair(self, pair: int) -> bool:
        """Clear both the baseline and the signal of evaluation pair `pair` as one undo step. False when that pair had nothing set."""
        return self._commit(f"Remove evaluation pair {pair}", REASON_ROLES, edits.clear_pair(self._state, pair))

    # -- the S_bulk set ---------------------------------------------------------------------------------------------------------

    def _refs(self, indices: list[int] | tuple[int, ...]) -> list:
        steps = self.steps()
        return [steps[i].ref for i in sorted({int(i) for i in indices}) if 0 <= i < len(steps)]

    @instrumented("ExperimentPlanModule.add_to_bulk")
    def add_to_bulk(self, indices: list[int] | tuple[int, ...]) -> bool:
        """Put the steps at `indices` into the S_bulk set (one undo step for all of them). False when they all were in it already."""
        refs = self._refs(indices)
        return self._commit("Use for S_bulk", REASON_ROLES, edits.add_to_bulk(self._state, refs))

    @instrumented("ExperimentPlanModule.remove_from_bulk")
    def remove_from_bulk(self, indices: list[int] | tuple[int, ...]) -> bool:
        return self._commit("Remove from S_bulk", REASON_ROLES, edits.remove_from_bulk(self._state, self._refs(indices)))

    @instrumented("ExperimentPlanModule.clear_bulk")
    def clear_bulk(self) -> bool:
        return self._commit("Clear the S_bulk set", REASON_ROLES, edits.clear_bulk(self._state))

    # -- the LbL series -----------------------------------------------------------------------------------------------

    def lbl_series(self) -> LblSeries | None:
        return self._state.lbl

    def lbl_steps(self) -> tuple[EffectiveStep, ...]:
        """The steps of the LbL series in cycle order (cycle 0 first); empty when none is set or its start step is gone. Kept per applied plan and series (the
        LbL fits ask once per ROI: finding them anew took ~0.5 ms with 240 steps, 1.6 s for the fit summary of 3,374 ROIs)."""
        applied, series = self.applied(), self._state.lbl
        found = self._lbl_found
        if found is not None and found[0] is applied and found[1] == series:
            return found[2]
        steps = applied.steps
        chosen = tuple(steps[i] for i in lbl_indices([step.ref for step in steps], series))
        self._lbl_found = (applied, series, chosen)
        return chosen

    @instrumented("ExperimentPlanModule.set_lbl")
    def set_lbl(self, start_index: int, period: int) -> bool:
        """Start the LbL series at step `start_index` with `period` steps per cycle (one undo step). False when nothing changed or there is no such step."""
        step = self._step(start_index)
        return step is not None and self._commit("LbL series", REASON_ROLES, edits.set_lbl(self._state, step.ref, period))

    @instrumented("ExperimentPlanModule.set_lbl_period")
    def set_lbl_period(self, period: int) -> bool:
        """Change the steps per cycle of the series that is set (False when none is)."""
        series = self._state.lbl
        return series is not None and self._commit("LbL steps per cycle", REASON_ROLES, edits.set_lbl(self._state, series.start, period))

    @instrumented("ExperimentPlanModule.clear_lbl")
    def clear_lbl(self) -> bool:
        return self._commit("Clear the LbL series", REASON_ROLES, edits.clear_lbl(self._state))
