"""Applying the user's edits to the measured steps, and the edit operations (pure, no Qt, no files).

``apply_edits(plan, state)`` turns the dataset's measured steps plus the saved edits into the steps the plan bar draws (`EffectiveStep`). The operations
(`move_edge`, `set_label`, `set_color`, `reset_step`, `reset_all`) take the current steps and state and return the new state; ``ExperimentPlanModule`` commits
it (and its undo). Nothing here changes the measured plan.

Rules (design: ``docs/experimental_plan_bar_design_2026-10-26.md``, structure edits ``docs/plan_steps_as_ranges_2026-10-29.md``):

- An edit applies only to the measured step it was made on (number, measured start and measured note must all still match). Otherwise it is reported in
  ``AppliedPlan.warnings`` and left out: an edit is never moved onto another step.
- Structure (2026-10-29): a measured step can be **removed** (hidden; its edit is kept for a restore), the user can **add** steps of their own (stored whole, they have no measured
  counterpart), and **unify** neighbouring steps (the first step's end moves to the last step's end, the others are removed). Every step carries its place in time (``order``, what the
  user sees as its number), a stable reference other panels keep (``ref``), and the labels of the evaluation roles it plays (``roles``: ``"B1"``, ``"S1"``).
- Evaluation pairs: step references for baseline and signal. A role whose step is removed or unified away is cleared by the operation that did it.
- A boundary is a step's start (included) or end (excluded). Dragging an edge changes **only that step**: it stops at its neighbour's nearest edge and never pushes it.
  Where one step's end is another's start (as measured: notes follow each other) the two are a *joined* boundary; with ``together=True`` (the Shift key in the UI)
  they move as one, otherwise the dragged step leaves a gap and the neighbour stays.
- A dragged edge lands on a grid point (the cube start times the plot shows, plus the end of the data): the edge is snapped to the nearest grid point that
  keeps it inside its neighbours. A cube that starts exactly on the boundary belongs to the step that begins there, so an edited boundary never splits a cube.
- Only a difference from the measured value is stored; an edit that ends up equal to the measured step disappears.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

import numpy as np

from lspr_core import ImagingPlan

from .clock import PlanClock, cube_at
from .lbl import lbl_indices
from .state import AddedStep, EvalPair, LblSeries, PlanEdit, PlanEditsState, StepRef, added_ref, measured_ref, normalise_color

Edge = Literal["start", "end"]
Role = Literal["baseline", "signal"]
BULK_CHIP = "Sb"  # the chip of a step in the S_bulk set (after its B / S chips)


def describe_role(role: str) -> str:
    """One hover line for a chip of `EffectiveStep.roles`."""
    if role.isdigit():  # the LbL series: the chip is the cycle number
        return f"Cycle {role} of the LbL series" + (" (the start: before the first layer)." if role == "0" else ".")
    if role == BULK_CHIP:
        return f"In the S_bulk set: its mean is one point of the bulk sensitivity fit ({role})."
    return f"{'Baseline' if role.startswith('B') else 'Signal'} step of evaluation pair {role[1:]} ({role})."
Side = Literal["before", "after"]
Reach = Literal["start", "end"]  # a step added at the cursor goes back towards the start of the data, or on towards its end (`add_step_at`)

MIN_LENGTH_MS = 1  # a step keeps at least this much; the module passes one cube period so a step never shrinks below one cube

_KEEP: Any = object()  # "leave this field of the edit as it is" (None means "clear it")


@dataclass(frozen=True)
class EffectiveStep:
    """A step as drawn: the measured step with the user's edits on top."""

    step: int
    label: str  # the whole note, edited or measured (the label rule shortens it for display)
    start_unix_ms: int  # included
    end_unix_ms: int  # excluded
    color: str | None  # the user's colour, else the plan file's, else None (the display picks an automatic one)
    measured_label: str
    measured_start_unix_ms: int
    measured_end_unix_ms: int
    planned_duration_s: float | None = None
    devices: dict[str, Any] = field(default_factory=dict, compare=False)
    edited: bool = False
    order: int = 0  # 1, 2, 3 ... by start time: the number the user sees (``step`` is the plan file's own number, 0 for an added step)
    added_uid: int | None = None  # set for a step the user made
    roles: tuple[str, ...] = ()  # "B1", "S1", ... the evaluation roles this step plays
    by_cube: bool = False  # the dataset has no timestamps: the ``unix_ms`` fields are positions on the cube clock (`plan/clock.py`), not times

    @property
    def key(self) -> tuple[int, int, str]:
        """The fingerprint of the measured step (an added step has none: it is ``(0, uid, "")``, which no edit matches)."""
        if self.added_uid is not None:
            return (0, self.added_uid, "")
        return (self.step, self.measured_start_unix_ms, self.measured_label)

    @property
    def ref(self) -> StepRef:
        """What other panels keep to name this step: stays the same when steps are added or removed (the number does not)."""
        return added_ref(self.added_uid) if self.added_uid is not None else measured_ref(*self.key)

    @property
    def extent_key(self) -> tuple:
        """``(ref, start, end)``: this step where it lies now. Numbers computed for the cubes of a step (the Sensorgram's step table, the S_bulk and LbL plots) carry the
        extent keys they were computed for, and are looked up by it (`step_stats.LineStepValues.at`), never by the step's position in the list: a step added,
        removed or moved in front of it would otherwise hand it another step's numbers (2026-12-17 audit, B2). Same ref, other start or end: the old numbers of this step."""
        return (self.ref, int(self.start_unix_ms), int(self.end_unix_ms))

    @property
    def is_added(self) -> bool:
        return self.added_uid is not None

    @property
    def duration_s(self) -> float:
        """The length in seconds; NaN for a step counted in cubes (the dataset has no timestamps)."""
        return float("nan") if self.by_cube else max(0.0, (self.end_unix_ms - self.start_unix_ms) / 1000.0)

    @property
    def duration_text(self) -> str:
        """The length as written for the user: seconds, or cubes when the dataset has no timestamps."""
        if not self.by_cube:
            return f"{self.duration_s:.1f} s"
        count = cube_at(self.end_unix_ms) - cube_at(self.start_unix_ms)
        return f"{count} cube" + ("" if count == 1 else "s")


@dataclass(frozen=True)
class AppliedPlan:
    steps: tuple[EffectiveStep, ...]
    warnings: tuple[str, ...] = ()


def _placed(added: AddedStep, clock: PlanClock | None) -> tuple[int, int] | None:
    """Where an added step lies on the dataset's clock (None for `clock`: a timed one whose cubes are not known), or None when it cannot be placed: a step saved in time on a
    dataset without timestamps, or one counted in cubes that the cube times do not place."""
    by_cube = clock is not None and clock.by_cube
    if added.by_cube == by_cube:
        return added.start_unix_ms, added.end_unix_ms
    if not added.by_cube or clock is None:
        return None
    start, end = clock.boundary(cube_at(added.start_unix_ms)), clock.boundary(cube_at(added.end_unix_ms))  # saved in cubes, timestamps since: those cubes' start times
    return None if start is None or end is None or end <= start else (start, end)


def apply_edits(plan: ImagingPlan | None, state: PlanEditsState, clock: PlanClock | None = None) -> AppliedPlan:
    """The measured steps of `plan` (None: the dataset has none) with `state`'s edits applied, in time order. `clock`: the dataset's (`plan/clock.py`); None reads as a dataset
    with timestamps. On the cube clock only added steps can be shown: measured steps are times."""
    warnings: list[str] = []
    by_cube = clock is not None and clock.by_cube
    if by_cube and plan is not None and plan.steps:
        warnings.append("The dataset's measured steps need image timestamps, which it does not have: they are not shown.")
        plan, state_measured = None, False
    else:
        state_measured = not by_cube
    measured = sorted(plan.steps, key=lambda s: s.start_unix_ms) if plan is not None else []
    by_key = {edit.key: edit for edit in state.edits}
    removed_keys = {ref[1:] for ref in state.removed}
    used: set[tuple[int, int, str]] = set()
    steps: list[EffectiveStep] = []
    for source in measured:
        key = (source.step, source.start_unix_ms, source.label)
        edit = by_key.get(key)
        if key in removed_keys:
            used.add(key)  # taken away by the user: nothing is drawn, and its edit (if any) waits for a restore
            continue
        start, end, label, color = source.start_unix_ms, source.end_unix_ms, source.label, normalise_color(source.color)
        if edit is not None:
            used.add(key)
            new_start = start if edit.start_unix_ms is None else edit.start_unix_ms
            new_end = end if edit.end_unix_ms is None else edit.end_unix_ms
            if new_end > new_start:
                start, end = new_start, new_end
            else:
                warnings.append(f"Step {source.step}: the edited start and end are not in order, so the measured times are used.")
            if edit.label is not None:
                label = edit.label
            if edit.color is not None:
                color = edit.color
        steps.append(
            EffectiveStep(
                step=source.step, label=label, start_unix_ms=start, end_unix_ms=end, color=color,
                measured_label=source.label, measured_start_unix_ms=source.start_unix_ms, measured_end_unix_ms=source.end_unix_ms,
                planned_duration_s=source.planned_duration_s, devices=dict(source.devices),
                edited=edit is not None and not edit.is_empty(),
            )
        )
    for edit in state.edits if state_measured else ():
        if edit.key not in used:
            warnings.append(
                f"An edit of step {edit.step} ('{edit.measured_label}') does not match any step of this dataset any more and is not applied."
            )
    measured_keys = {(s.step, s.start_unix_ms, s.label) for s in measured}
    for ref in state.removed if state_measured else ():
        if ref[1:] not in measured_keys:
            warnings.append(f"A removed step {ref[1]} ('{ref[3]}') does not match any step of this dataset any more.")
    for added in state.added:
        if added.end_unix_ms <= added.start_unix_ms:
            warnings.append(f"The step you added (id {added.uid}) ends before it starts and is left out.")
            continue
        found = _placed(added, clock)
        if found is None:
            why = "counts in cubes, and no cube times place it" if added.by_cube else "was placed in time, and the dataset has no image timestamps"
            warnings.append(f"The step you added (id {added.uid}) {why}: it is not shown.")
            continue
        start, end = found
        steps.append(
            EffectiveStep(
                step=0, label=added.label, start_unix_ms=start, end_unix_ms=end, color=added.color,
                measured_label="", measured_start_unix_ms=start, measured_end_unix_ms=end, added_uid=added.uid, by_cube=by_cube,
            )
        )
    steps.sort(key=lambda s: (s.start_unix_ms, s.end_unix_ms))  # stable: measured steps first on a tie
    roles: dict[StepRef, list[str]] = {}
    for pair in state.pairs:
        if pair.baseline is not None:
            roles.setdefault(pair.baseline, []).append(f"B{pair.number}")
        if pair.signal is not None:
            roles.setdefault(pair.signal, []).append(f"S{pair.number}")
    for ref in state.bulk:
        roles.setdefault(ref, []).append(BULK_CHIP)
    for cycle, index in enumerate(lbl_indices([step.ref for step in steps], state.lbl)):
        roles.setdefault(steps[index].ref, []).append(str(cycle))  # the LbL chip is the cycle number: 0 = the start step
    ordered =tuple(replace(step, order=index + 1, roles=tuple(roles.get(step.ref, ()))) for index, step in enumerate(steps))
    return AppliedPlan(ordered, tuple(warnings))


# -- operations -----------------------------------------------------------------------------------------------------------------


def _updated(
    state: PlanEditsState, step: EffectiveStep, *, start: Any = _KEEP, end: Any = _KEEP, label: Any = _KEEP, color: Any = _KEEP
) -> PlanEditsState:
    """`state` with the given fields of `step`'s edit replaced (None clears one). A value equal to the measured one is stored as no edit. A step the user added has no
    measured value to compare with: its record is changed in place (a cleared note is an empty one)."""
    if step.is_added:
        return _updated_added(state, step, start=start, end=end, label=label, color=color)
    current = state.edit_for(step.key) or PlanEdit(step=step.step, measured_start_unix_ms=step.measured_start_unix_ms, measured_label=step.measured_label)
    new_start = current.start_unix_ms if start is _KEEP else start
    new_end = current.end_unix_ms if end is _KEEP else end
    new_label = current.label if label is _KEEP else label
    new_color = current.color if color is _KEEP else color
    if new_start == step.measured_start_unix_ms:
        new_start = None
    if new_end == step.measured_end_unix_ms:
        new_end = None
    if new_label == step.measured_label:
        new_label = None
    updated = replace(current, start_unix_ms=new_start, end_unix_ms=new_end, label=new_label, color=new_color)
    others = [edit for edit in state.edits if edit.key != step.key]
    if not updated.is_empty():
        others.append(updated)
    return replace(state, edits=tuple(sorted(others, key=lambda e: (e.step, e.measured_start_unix_ms))))


def _updated_added(state: PlanEditsState, step: EffectiveStep, *, start: Any, end: Any, label: Any, color: Any) -> PlanEditsState:
    current = next((a for a in state.added if a.uid == step.added_uid), None)
    if current is None:
        return state
    if current.by_cube != step.by_cube:  # saved in cubes on a dataset that has timestamps now: an edit saves it where it stands in time
        current = replace(current, start_unix_ms=step.start_unix_ms, end_unix_ms=step.end_unix_ms, by_cube=step.by_cube)
    changed = replace(
        current,
        start_unix_ms=current.start_unix_ms if start is _KEEP else int(start),
        end_unix_ms=current.end_unix_ms if end is _KEEP else int(end),
        label=current.label if label is _KEEP else (label or ""),
        color=current.color if color is _KEEP else color,
    )
    if changed == current:
        return state
    return replace(state, added=tuple(changed if a.uid == current.uid else a for a in state.added))


def move_edge(
    steps: Sequence[EffectiveStep],
    state: PlanEditsState,
    index: int,
    edge: Edge,
    target_unix_ms: float,
    grid_unix_ms: np.ndarray,
    *,
    together: bool = False,
    min_length_ms: int = MIN_LENGTH_MS,
) -> PlanEditsState:
    """Move the `edge` of `steps[index]` towards `target_unix_ms`, snapped to a grid point. Returns `state` itself when nothing can move.

    `grid_unix_ms`: the allowed positions (cube start times of the plot, and the end of the data). The edge lands on the grid point nearest to the target
    among those that keep every step at least `min_length_ms` long and keep the order of the steps. Only the dragged step changes, unless `together` is set and the edge is
    shared with the neighbouring step (its end is the neighbour's start): then the neighbour's edge moves with it."""
    step = steps[index]
    partner: int | None = None  # the step on the other side of a joined boundary, moved along when `together`
    if together and edge == "end" and index + 1 < len(steps) and steps[index + 1].start_unix_ms == step.end_unix_ms:
        partner = index + 1
    elif together and edge == "start" and index > 0 and steps[index - 1].end_unix_ms == step.start_unix_ms:
        partner = index - 1

    low, high = -np.inf, np.inf
    if edge == "end":
        low = step.start_unix_ms + min_length_ms
        if partner is not None:
            high = steps[partner].end_unix_ms - min_length_ms
        elif index + 1 < len(steps):
            high = steps[index + 1].start_unix_ms
    else:
        high = step.end_unix_ms - min_length_ms
        if partner is not None:
            low = steps[partner].start_unix_ms + min_length_ms
        elif index > 0:
            low = steps[index - 1].end_unix_ms

    grid = np.asarray(grid_unix_ms, dtype=np.float64)
    grid = grid[np.isfinite(grid) & (grid >= low) & (grid <= high)]
    if grid.size == 0:
        return state
    new = int(round(float(grid[int(np.argmin(np.abs(grid - float(target_unix_ms))))])))
    if new == (step.end_unix_ms if edge == "end" else step.start_unix_ms):
        return state

    if edge == "end":
        result = _updated(state, step, end=new)
        if partner is not None:
            result = _updated(result, steps[partner], start=new)
    else:
        result = _updated(state, step, start=new)
        if partner is not None:
            result = _updated(result, steps[partner], end=new)
    return result


def move_steps(
    steps: Sequence[EffectiveStep],
    state: PlanEditsState,
    indices: Iterable[int],
    delta_ms: float,
    grid_unix_ms: np.ndarray,
) -> PlanEditsState:
    """Slide the steps `indices` along time by about `delta_ms`, all by the same amount, each keeping its length. Returns `state` itself when nothing can move.

    The amount is chosen so that the start of the first (earliest) of the steps lands on a grid point (a cube start of the plot, as an edge drag does), the nearest one to where
    the pointer asked. The others move by that same amount: steps that were joined stay joined, and a step's end is never snapped on its own (a measured end is rarely on a cube
    start, and snapping it would change the length). The block stops where a step would touch a step that is not moving, or leave the plotted time."""
    moved = sorted({int(i) for i in indices if 0 <= int(i) < len(steps)})
    grid = np.asarray(grid_unix_ms, dtype=np.float64)
    grid = grid[np.isfinite(grid)]
    if not moved or grid.size == 0:
        return state
    moving = set(moved)
    low, high = -np.inf, np.inf  # the shifts (ms) that keep every moved step clear of the others and inside the plotted time
    for i in moved:
        step = steps[i]
        low = max(low, float(grid.min()) - step.start_unix_ms)
        high = min(high, float(grid.max()) - step.end_unix_ms)
        if i > 0 and (i - 1) not in moving:
            low = max(low, steps[i - 1].end_unix_ms - step.start_unix_ms)
        if i + 1 < len(steps) and (i + 1) not in moving:
            high = min(high, steps[i + 1].start_unix_ms - step.end_unix_ms)
    shifts = grid - steps[moved[0]].start_unix_ms
    shifts = shifts[(shifts >= low) & (shifts <= high)]
    if shifts.size == 0:
        return state
    shift = int(round(float(shifts[int(np.argmin(np.abs(shifts - float(delta_ms))))])))
    if shift == 0:
        return state
    result = state
    for i in moved:
        result = _updated(result, steps[i], start=steps[i].start_unix_ms + shift, end=steps[i].end_unix_ms + shift)
    return result


def set_bounds(state: PlanEditsState, step: EffectiveStep, start_unix_ms: int, end_unix_ms: int) -> PlanEditsState:
    """Both edges of `step` set at once (the batch edits, `batch_edit.py`). No snapping and no neighbour rule here: the caller has chosen the times. A value equal to the measured
    one is stored as no edit."""
    return _updated(state, step, start=int(start_unix_ms), end=int(end_unix_ms))


def set_label(state: PlanEditsState, step: EffectiveStep, text: str) -> PlanEditsState:
    """The user's note for `step`. Empty text, or text equal to the measured note, goes back to the measured note."""
    cleaned = text.strip()
    return _updated(state, step, label=cleaned or None)


def set_color(state: PlanEditsState, step: EffectiveStep, color: str | None) -> PlanEditsState:
    """The user's colour for `step` (``#rgb`` or ``#rrggbb``), or None for the default colour. Raises ``ValueError`` for anything else."""
    if color is None:
        return _updated(state, step, color=None)
    normalised = normalise_color(color)
    if normalised is None:
        raise ValueError(f"{color!r} is not a colour like '#3399ff'")
    return _updated(state, step, color=normalised)


def reset_step(state: PlanEditsState, step: EffectiveStep) -> PlanEditsState:
    """Back to the measured boundaries, note and colour of `step`. A step the user added has nothing measured to go back to: it is left as it is."""
    if step.is_added:
        return state
    return replace(state, edits=tuple(edit for edit in state.edits if edit.key != step.key))


def reset_all(state: PlanEditsState | None = None) -> PlanEditsState:
    """Every measured step as measured: no edits, none removed, none added. The evaluation pairs keep the roles of measured steps (those steps are all back);
    roles on steps the user added go with them. The uid counter stays, so an added step's id is never given twice."""
    if state is None:
        return PlanEditsState()
    gone = {added_ref(a.uid) for a in state.added}
    return PlanEditsState(
        next_uid=state.next_uid, pairs=_cleared(state.pairs, gone), bulk=tuple(ref for ref in state.bulk if ref not in gone), lbl=_lbl_without(state.lbl, gone),
    )


def _lbl_without(lbl: LblSeries | None, gone: set[StepRef]) -> LblSeries | None:
    """The LbL series, or None when its start step is among the steps that are gone."""
    return None if lbl is not None and lbl.start in gone else lbl


# -- structure: remove, restore, unify, add ----------------------------------------------------------------------------------------------


def _cleared(pairs: tuple[EvalPair, ...], gone: set[StepRef]) -> tuple[EvalPair, ...]:
    """The pairs without the roles of the steps in `gone`; a pair left with nothing set is dropped."""
    kept = []
    for pair in pairs:
        pair = replace(pair, baseline=None if pair.baseline in gone else pair.baseline, signal=None if pair.signal in gone else pair.signal)
        if pair.baseline is not None or pair.signal is not None:
            kept.append(pair)
    return tuple(kept)


def roles_lost(before: PlanEditsState, after: PlanEditsState) -> list[str]:
    """Plain-language names of the roles that `before` had and `after` does not, for a message ("baseline of pair 1")."""
    lost = []
    for pair in before.pairs:
        now = after.pair(pair.number)
        for name, ref in (("baseline", pair.baseline), ("signal", pair.signal)):
            if ref is not None and (now is None or getattr(now, name) != ref):
                lost.append(f"{name} of pair {pair.number}")
    dropped = len(set(before.bulk) - set(after.bulk))
    if dropped:
        lost.append("S_bulk step" if dropped == 1 else f"{dropped} S_bulk steps")
    if before.lbl is not None and after.lbl is None:
        lost.append("LbL series")
    return lost


def _valid(steps: Sequence[EffectiveStep], indices: Sequence[int]) -> list[int]:
    return sorted({int(i) for i in indices if 0 <= int(i) < len(steps)})


def remove_steps(steps: Sequence[EffectiveStep], state: PlanEditsState, indices: Sequence[int]) -> PlanEditsState:
    """Take the steps at `indices` away. A measured step is hidden (its edit is kept for `restore_removed`); a step the user added is deleted. Roles they played are cleared.
    Returns `state` itself when `indices` names no step."""
    chosen = _valid(steps, indices)
    if not chosen:
        return state
    removed = list(state.removed)
    added = list(state.added)
    gone: set[StepRef] = set()
    for index in chosen:
        step = steps[index]
        gone.add(step.ref)
        if step.is_added:
            added = [a for a in added if a.uid != step.added_uid]
        elif step.ref not in removed:
            removed.append(step.ref)
    return replace(
        state, removed=tuple(sorted(removed, key=lambda r: r[1:])), added=tuple(added), pairs=_cleared(state.pairs, gone),
        bulk=tuple(ref for ref in state.bulk if ref not in gone), lbl=_lbl_without(state.lbl, gone),
    )


def restore_removed(state: PlanEditsState) -> PlanEditsState:
    """Bring back every measured step the user removed, as it was before (with its edits)."""
    return replace(state, removed=()) if state.removed else state


def unify_runs(steps: Sequence[EffectiveStep], indices: Sequence[int]) -> list[list[int]]:
    """The groups of `indices` that unify: each is two or more steps that follow each other in the plan with no other step between them. Steps 2, 3, 5 and 6 give
    [[2, 3], [5, 6]] (step 4 is not selected, so the two pairs stay apart); a selected step with no selected neighbour (step 8 beside them) belongs to no group."""
    runs: list[list[int]] = []
    for index in _valid(steps, indices):
        if runs and index == runs[-1][-1] + 1:
            runs[-1].append(index)
        else:
            runs.append([index])
    return [run for run in runs if len(run) >= 2]


def unify(steps: Sequence[EffectiveStep], state: PlanEditsState, indices: Sequence[int]) -> PlanEditsState:
    """Each group of selected steps that follow each other (`unify_runs`) becomes one step, from the first start to the end of the last: the first step keeps its note, colour
    and place, its end moves to the last step's end, the others are removed (roles they played are cleared). Selected steps with an unselected step between them are never joined
    across it: 2, 3, 5, 6 give two steps, 2-3 and 5-6. A selected step with no selected neighbour is left alone. Returns `state` itself when no two selected steps follow each
    other. A gap in time between two steps of a group is absorbed."""
    for run in unify_runs(steps, indices):
        first, last = steps[run[0]], steps[run[-1]]  # `steps` stays the list the indices were taken from: a step is found by its key, so earlier groups do not shift it
        state = remove_steps(steps, _updated(state, first, end=max(first.end_unix_ms, last.end_unix_ms)), run[1:])
    return state


def unify_groups(steps: Sequence[EffectiveStep], indices: Sequence[int]) -> list[tuple[StepRef, tuple[StepRef, ...]]]:
    """What `unify` would join, by reference: one ``(the step that stays, the steps it takes in)`` per group of `unify_runs`. For a setting kept outside the plan that names steps
    (the Range baseline's anchor marks): `unify` clears only the roles in the plan, so the owner of such a setting asks here which step took over which."""
    return [(steps[run[0]].ref, tuple(steps[i].ref for i in run[1:])) for run in unify_runs(steps, indices)]


def can_unify(steps: Sequence[EffectiveStep], indices: Sequence[int]) -> bool:
    """At least two selected steps follow each other (`unify_runs`)."""
    return bool(unify_runs(steps, indices))


def add_step(
    steps: Sequence[EffectiveStep], state: PlanEditsState, index: int, side: Side, grid_unix_ms: np.ndarray, *, min_length_ms: int = MIN_LENGTH_MS,
) -> tuple[PlanEditsState, StepRef | None]:
    """A new, empty step in front of (``"before"``) or behind (``"after"``) `steps[index]`. Returns the new state and the new step's reference, or `state` and None when
    there is no room.

    If there is free time on that side (up to the neighbouring step, or to the end of the data), the new step fills all of it. If the steps are joined, the new step is cut off
    the step itself: its half on that side, on a grid point (`grid_unix_ms`, the cube start times and the end of the data), and the step keeps the other half. Either way the
    result is two steps that do not overlap, which the user then drags into place."""
    if not 0 <= index < len(steps):
        return state, None
    step = steps[index]
    grid = np.asarray(grid_unix_ms, dtype=np.float64)
    grid = np.unique(grid[np.isfinite(grid)])
    if grid.size == 0:
        return state, None
    if side == "after":
        free_from = float(step.end_unix_ms)
        free_to = float(steps[index + 1].start_unix_ms) if index + 1 < len(steps) else float(grid[-1])
    else:
        free_to = float(step.start_unix_ms)
        free_from = float(steps[index - 1].end_unix_ms) if index > 0 else float(grid[0])

    base = state
    if free_to - free_from >= min_length_ms:
        start, end = int(round(free_from)), int(round(free_to))
    else:
        inside = grid[(grid >= step.start_unix_ms + min_length_ms) & (grid <= step.end_unix_ms - min_length_ms)]
        if inside.size == 0:
            return state, None
        middle = int(round(float(inside[int(np.argmin(np.abs(inside - 0.5 * (step.start_unix_ms + step.end_unix_ms))))])))
        if side == "after":
            base, start, end = _updated(state, step, end=middle), middle, step.end_unix_ms
        else:
            base, start, end = _updated(state, step, start=middle), step.start_unix_ms, middle
    return _with_new_step(base, state, start, end, by_cube=step.by_cube)


def _with_new_step(
    base: PlanEditsState, state: PlanEditsState, start: float, end: float, *, label: str = "", color: str | None = None, by_cube: bool = False
) -> tuple[PlanEditsState, StepRef]:
    """`base` (`state` with the neighbour already shortened, if it was) plus a new step from `start` to `end` (empty unless a note and a colour are given), and its reference."""
    uid = state.next_uid
    made = AddedStep(uid=uid, start_unix_ms=int(start), end_unix_ms=int(end), label=label, color=color, by_cube=by_cube)
    return replace(base, added=base.added + (made,), next_uid=uid + 1), added_ref(uid)  # `base`, not `state`: a shortened added step is in `base.added`


def add_step_at(
    steps: Sequence[EffectiveStep], state: PlanEditsState, at_unix_ms: float, grid_unix_ms: np.ndarray, *, reach: Reach = "end", min_length_ms: int = MIN_LENGTH_MS,
    by_cube: bool = False,
) -> tuple[PlanEditsState, StepRef | None]:
    """A new, empty step with one edge at `at_unix_ms` (the cursor; moved to the nearest point of `grid_unix_ms`) that needs no other step to be chosen. `reach` says which way it
    goes from there: ``"end"`` (the step starts at the cursor) or ``"start"`` (the step ends there, so the cursor's cube is not part of it). Returns the new state and the new step's
    reference, or `state` and None when there is no room.

    In free time (no step covers that moment) the new step runs to the next step, or to the end of the data when there is none (``"start"``: back to the step before, or to the start
    of the data). Inside a step, that step is cut at the cursor and the new step takes the part on that side, as `add_step` does on joined steps (steps never overlap). Either way the
    user then drags the new step into place. No room: less than `min_length_ms` between the cursor and where the new step would have to stop."""
    grid, at = _snap_to_grid(grid_unix_ms, at_unix_ms)
    if at is None:
        return state, None
    covering = next((step for step in steps if step.start_unix_ms < at < step.end_unix_ms), None)
    if covering is not None:
        if at - covering.start_unix_ms < min_length_ms or covering.end_unix_ms - at < min_length_ms:
            return state, None
        cut = int(round(at))
        if reach == "start":
            return _with_new_step(_updated(state, covering, start=cut), state, covering.start_unix_ms, cut, by_cube=by_cube)
        return _with_new_step(_updated(state, covering, end=cut), state, cut, covering.end_unix_ms, by_cube=by_cube)
    if reach == "start":
        previous_ends = [float(step.end_unix_ms) for step in steps if step.end_unix_ms <= at]
        free_from, free_to = (max(previous_ends) if previous_ends else float(grid[0])), at
    else:
        next_starts = [float(step.start_unix_ms) for step in steps if step.start_unix_ms >= at]
        free_from, free_to = at, (min(next_starts) if next_starts else float(grid[-1]))
    if free_to - free_from < min_length_ms:
        return state, None
    return _with_new_step(state, state, round(free_from), round(free_to), by_cube=by_cube)


def _snap_to_grid(grid_unix_ms: np.ndarray, at_unix_ms: float) -> tuple[np.ndarray, float | None]:
    """(the grid without NaN and duplicates, `at_unix_ms` moved to its nearest point), or (the grid, None) when there is no grid or no finite `at_unix_ms`."""
    grid = np.asarray(grid_unix_ms, dtype=np.float64)
    grid = np.unique(grid[np.isfinite(grid)])
    if grid.size == 0 or not np.isfinite(at_unix_ms):
        return grid, None
    return grid, float(grid[int(np.argmin(np.abs(grid - float(at_unix_ms))))])


def split_step(
    steps: Sequence[EffectiveStep], state: PlanEditsState, at_unix_ms: float, grid_unix_ms: np.ndarray, *, min_length_ms: int = MIN_LENGTH_MS,
) -> tuple[PlanEditsState, StepRef | None]:
    """The step that `at_unix_ms` (the cursor; moved to the nearest point of `grid_unix_ms`) is inside, cut in two there. The step keeps its first part and all it has (its reference,
    note, colour, roles); the second part is a new step with the same note and colour (the same solution goes on, so it is not left empty as `add_step_at` leaves its step). Returns
    the new state and the new step's reference, or `state` and None when there is nothing to split: the cursor is on the start of a step or between steps, or less than `min_length_ms`
    from an edge, so one of the two parts would be shorter than a cube."""
    _grid, at = _snap_to_grid(grid_unix_ms, at_unix_ms)
    if at is None:
        return state, None
    step = next((s for s in steps if s.start_unix_ms < at < s.end_unix_ms), None)
    if step is None or at - step.start_unix_ms < min_length_ms or step.end_unix_ms - at < min_length_ms:
        return state, None
    cut = int(round(at))
    return _with_new_step(_updated(state, step, end=cut), state, cut, step.end_unix_ms, label=step.label, color=step.color, by_cube=step.by_cube)


# -- evaluation pairs ------------------------------------------------------------------------------------------------------------------


def set_role(state: PlanEditsState, pair_number: int, role: Role, ref: StepRef | None) -> PlanEditsState:
    """Make the step `ref` the baseline or the signal of pair `pair_number` (None clears that role). A step cannot be both roles of one pair: naming it for one clears the
    other. A pair with nothing set disappears. Returns `state` itself when nothing changes."""
    if pair_number < 1:
        raise ValueError("an evaluation pair starts at 1")
    pairs = {p.number: p for p in state.pairs}
    pair = pairs.get(pair_number, EvalPair(number=pair_number))
    other = "signal" if role == "baseline" else "baseline"
    changes: dict[str, StepRef | None] = {role: ref}
    if ref is not None and getattr(pair, other) == ref:
        changes[other] = None
    pair = replace(pair, **changes)
    if pair.baseline is None and pair.signal is None:
        pairs.pop(pair_number, None)
    else:
        pairs[pair_number] = pair
    new = tuple(sorted(pairs.values(), key=lambda p: p.number))
    return state if new == state.pairs else replace(state, pairs=new)


def clear_pair(state: PlanEditsState, pair_number: int) -> PlanEditsState:
    """Both roles of pair `pair_number` cleared, so the pair disappears. Returns `state` itself when that pair has nothing set."""
    new = tuple(p for p in state.pairs if p.number != pair_number)
    return state if new == state.pairs else replace(state, pairs=new)


# -- the S_bulk set (2026-11-12) --------------------------------------------------------------------------------------------------------


def add_to_bulk(state: PlanEditsState, refs: Sequence[StepRef]) -> PlanEditsState:
    """The S_bulk set with the steps `refs` added (any number; a step already in it stays where it is). Returns `state` itself when nothing is new."""
    new = tuple(dict.fromkeys((*state.bulk, *refs)))
    return state if new == state.bulk else replace(state, bulk=new)


def remove_from_bulk(state: PlanEditsState, refs: Sequence[StepRef]) -> PlanEditsState:
    gone = set(refs)
    new = tuple(ref for ref in state.bulk if ref not in gone)
    return state if new == state.bulk else replace(state, bulk=new)


def clear_bulk(state: PlanEditsState) -> PlanEditsState:
    return replace(state, bulk=()) if state.bulk else state


# -- the LbL series (2026-11-22) --------------------------------------------------------------------------------------------------------


def set_lbl(state: PlanEditsState, start: StepRef, period: int) -> PlanEditsState:
    """The LbL series starting at step `start` with `period` steps per cycle (at least 1). `state` itself when nothing changes."""
    series = LblSeries(start, max(int(period), 1))
    return state if state.lbl == series else replace(state, lbl=series)


def clear_lbl(state: PlanEditsState) -> PlanEditsState:
    return replace(state, lbl=None) if state.lbl is not None else state
