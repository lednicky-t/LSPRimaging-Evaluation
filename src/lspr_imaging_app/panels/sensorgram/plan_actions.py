"""``PlanBarActions``: turns the plan bar's pointer gestures into commands of ``ExperimentPlanModule`` (2026-10-26).

Screen purpose (none of its own): the gestures are reported by ``plan_bar.PlanBarItem`` through ``SensorgramPlot``; the module holds the edits, the undo and the session state. This object
is the one place that knows both, so the plot stays free of commands and the panel free of gesture code.

- **Drag an edge of the selected step**: the pointer's x is converted to a time (`AxisMap`), the module moves the edge, snapped to a cube point (it knows the grid). Only that step
  changes; with Shift held, a boundary it shares with its neighbour moves both. The whole drag is one undo step (`undo_manager.begin_batch` ... `end_batch`). While it lasts a small
  label shows where the edge is (seconds, or the cube number).
- **Right-click the plot beside the bar** (2026-12-03): the view menu's "Add experimental step: start to here" / "...: here to end" put a step up to or from the pointer's x
  (`add_at_x`), on any control tab; they also work on a dataset without steps, where they start the experimental plan.
- **Double-click a step**: the in-place editor opens over it with the whole note; a changed text becomes `set_label` (empty = back to the measured note).
- **Right-click a step**: a menu with Edit text, Colour, Default colour, Reset step and Reset all; each is one undo step. The colour dialog is the system one.
- **The ribbon's Edit group** (2026-11-10): add / remove / merge the steps selected on the bar and restore the removed ones (`add_at_selection`, `remove_selected`, `merge_selected`,
  `restore_removed`), the menu's Add step, Remove step, Unify and Restore removed steps commands without the pointer; and two commands the menu has not: `add_at_cursor`, a new step
  up to or from the cube cursor with no step chosen, and `split_at_cursor`, the step the cursor is inside cut in two there.

It needs to know the plot's axis, so the panel passes a function that returns it for the traces being drawn (`PlanAxisContext`), or None when nothing is drawn.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass

import numpy as np
from PyQt6.QtCore import QObject, QPoint, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QGuiApplication
from PyQt6.QtWidgets import QColorDialog, QMenu, QToolTip

from ...plan.axis_map import AxisMap
from ...plan.bar_model import boundary_readout, same_label_indices
from ...plan.state import EvalPair
from ...selection.experiment_plan_module import REASON_DATASET, REASON_RESTORED, ExperimentPlanModule
from ...undo import undo_manager
from ..menu_icons import give_icon
from .evaluation_group import MAX_PAIRS
from .plot import SensorgramPlot

logger = logging.getLogger(__name__)

NO_TRACES_SAY = "No step can be added: nothing is drawn on the plot (a new boundary snaps to the plotted cubes). Run a scan and select a ROI first."
NO_CURSOR_SAY = "The cursor is not on the plot: run a scan, select a ROI and pick a cube that is drawn."
BAR_HIDDEN_SAY = "Step added. The bar of steps is hidden: turn it on in the Steps menu (View tab) to see it."


def pairs_offered(pairs: Iterable[EvalPair]) -> int:
    """How many evaluation pairs the "Use as" menu lists: the number of complete pairs (baseline and signal both set) plus one, so there is always one more to start, and with
    nothing set just pair 1. A pair that has anything set is never left out, even when pairs before it are empty (a session or an undo can leave such a gap), so a role that is
    set can always be switched off here. At most `MAX_PAIRS`."""
    pairs = tuple(pairs)
    complete = sum(1 for pair in pairs if pair.baseline is not None and pair.signal is not None)
    highest_set = max((pair.number for pair in pairs if pair.baseline is not None or pair.signal is not None), default=0)
    return min(max(complete + 1, highest_set), MAX_PAIRS)


@dataclass(frozen=True)
class PlanAxisContext:
    """What a gesture needs to know about the plot behind it."""

    axis: AxisMap  # time <-> x
    grid_unix_ms: np.ndarray  # where a dragged boundary may land (the plotted cubes' start times, and the end of the data)
    time_mode: bool  # the x axis is seconds (else the cube number)
    x_zero: float = 0.0  # the drag readout prints x counted from this (the Steps menu's "Times from the x zero"; 0 = the data's own x)


class PlanBarActions(QObject):
    drag_running = pyqtSignal(bool)  # a boundary or a whole step is being dragged (True) / the drag ended (False): the ROI table waits for the end instead of rebuilding on every move

    def __init__(
        self, plan: ExperimentPlanModule, plot: SensorgramPlot, context: Callable[[], PlanAxisContext | None], parent: QObject | None = None,
        *, cursor: Callable[[], float | None] | None = None,
    ) -> None:
        """`cursor`: the time (unix ms) of the plot's cube cursor, None when it is not on the plot; without it "add a step at the cursor" is never possible."""
        super().__init__(parent)
        self._plan = plan
        self._plot = plot
        self._context = context
        self._cursor = cursor
        self._drag_context: PlanAxisContext | None = None
        self._move_x0 = 0.0  # Move mode: the data x of the press
        self._move_indices: tuple[int, ...] = ()  # ... and the steps that were selected then
        self._batch_open = False
        self._editing_ref = None  # the step whose note the in-place editor is open for (by reference: its position can change while the editor is open)
        self._structure_tools = True  # remove / add / unify steps and the baseline / signal roles in the menu: on until the owner ties them to the Experimental plan tab
        # (2026-11-09) set by the Sensorgram panel: adds the Range baseline's anchor-step items at the top of a step's right-click menu and returns True
        # while that edit is on; adds nothing and returns False otherwise
        self.baseline_menu: Callable[[QMenu, list], bool] | None = None
        # (2026-12-19) set by the Sensorgram panel: told which step took in which when steps are unified (``(step that stays, steps taken in)`` per group), so the Range
        # baseline's anchor marks follow. Called inside the unify's undo step.
        self.anchor_handover: Callable[[list], object] | None = None
        plan.notice.connect(self._say)
        plan.steps_changed.connect(self._on_steps_changed)
        plot.plan_edge_drag_started.connect(self._drag_started)
        plot.plan_edge_dragged.connect(self._dragged)
        plot.plan_edge_drag_finished.connect(self._drag_finished)
        plot.plan_move_started.connect(self._move_started)
        plot.plan_move_dragged.connect(self._move_dragged)
        plot.plan_move_finished.connect(self._move_finished)
        plot.plan_text_edit_requested.connect(self._edit_text)
        plot.plan_text_committed.connect(self._text_committed)
        plot.plan_menu_requested.connect(self._show_menu)
        plot.plan_step_add_requested.connect(self.add_at_x)
        plot.step_can_be_added = self.can_add_at_x

    # -- dragging a boundary --------------------------------------------------------------------------------------------------

    def _drag_started(self, index: int, edge: str) -> None:
        self._end_batch()
        self._drag_context = self._context()  # the axis does not change during a drag
        try:
            undo_manager.begin_batch("Move step boundary")
            self._batch_open = True
        except RuntimeError:  # another gesture holds the undo stack: the boundary still moves, as separate undo steps
            logger.warning("A plan boundary is dragged while another undo batch is open; its moves are not merged")
        self.drag_running.emit(True)

    def _dragged(self, index: int, edge: str, x: float, together: bool = False) -> None:
        context = self._drag_context
        if context is None:
            return
        self._plan.move_edge(index, edge, context.axis.unix_ms_at(x), context.grid_unix_ms, together=together)
        steps = self._plan.steps()
        if 0 <= index < len(steps):
            moved = steps[index].end_unix_ms if edge == "end" else steps[index].start_unix_ms
            QToolTip.showText(QCursor.pos(), boundary_readout(context.axis.x_at(moved), context.time_mode, context.x_zero), self._plot)

    def _drag_finished(self) -> None:
        self._end_batch()
        self._drag_context = None
        QToolTip.hideText()
        self.drag_running.emit(False)

    # -- moving whole steps (Move mode, 2026-11-29) ---------------------------------------------------------------------------

    def arm_move(self) -> None:
        """The menu's "Move": the next drag on a selected step slides the selected steps (`PlanBarItem.set_move_armed`). Says so at the pointer, as no cursor has changed yet."""
        bar = self._plot.plan_bar()
        bar.set_move_armed(True)
        if bar.is_move_armed():
            self._say("Move: drag the selected step(s) sideways. Select another step to cancel.")

    def disarm_move(self) -> None:
        self._plot.plan_bar().set_move_armed(False)

    def _move_started(self, x: float) -> None:
        self._end_batch()
        self._drag_context = self._context()  # the axis does not change during a drag
        self._move_x0 = float(x)
        self._move_indices = self._plot.plan_bar().selected_indices()
        self._plan.begin_move()  # every move of this drag is measured from where the steps were now
        try:
            undo_manager.begin_batch("Move steps")
            self._batch_open = True
        except RuntimeError:  # another gesture holds the undo stack: the steps still move, as separate undo steps
            logger.warning("A plan step is moved while another undo batch is open; its moves are not merged")
        self.drag_running.emit(True)

    def _move_dragged(self, x: float) -> None:
        context = self._drag_context
        if context is None or not self._move_indices:
            return
        delta_ms = context.axis.unix_ms_at(x) - context.axis.unix_ms_at(self._move_x0)
        self._plan.move_steps(self._move_indices, delta_ms, context.grid_unix_ms)
        steps = self._plan.steps()
        first = self._move_indices[0]
        if 0 <= first < len(steps):
            QToolTip.showText(QCursor.pos(), f"start {boundary_readout(context.axis.x_at(steps[first].start_unix_ms), context.time_mode, context.x_zero)}", self._plot)

    def _move_finished(self) -> None:
        self._plan.end_move()
        self._end_batch()
        self._drag_context = None
        self._move_indices = ()
        QToolTip.hideText()
        self.drag_running.emit(False)

    def _end_batch(self) -> None:
        if self._batch_open:
            self._batch_open = False
            undo_manager.end_batch()

    # -- the note ---------------------------------------------------------------------------------------------------------------

    def _edit_text(self, index: int) -> None:
        steps = self._plan.steps()
        if 0 <= index < len(steps):
            self._editing_ref = steps[index].ref
            self._plot.open_plan_text_editor(index, steps[index].label)

    def _text_committed(self, _index: int, text: str) -> None:
        """The editor's text goes to the step it was opened for, found by reference: a step added, removed or moved in front of it meanwhile changes its position
        (2026-12-17 audit, B3: the note went to whatever step was at the old position)."""
        ref, self._editing_ref = self._editing_ref, None
        step = self._plan.step_by_ref(ref)
        if step is None:
            self._say("The step whose note you edited is gone: the note was not saved.")
            return
        self._plan.set_label(step.order - 1, text)

    def _on_steps_changed(self, reason: str = "") -> None:
        """The editor closes without saving when its step is gone, or when another dataset or session replaced the steps; it stays open for any other change."""
        if self._editing_ref is None or not self._plot.plan_text_editor_open():
            return
        replaced = reason in (REASON_DATASET, REASON_RESTORED)
        if replaced or self._plan.step_by_ref(self._editing_ref) is None:
            self._editing_ref = None
            self._plot.close_plan_text_editor()
            if not replaced:
                self._say("The step whose note you were editing is gone: the editor was closed without saving.")

    # -- the right-click menu ---------------------------------------------------------------------------------------------------

    def _targets(self, index: int) -> list[int]:
        """The steps a menu action applies to: the whole selection when the clicked step is in it, else the clicked step alone."""
        selected = self._plot.plan_bar().selected_indices()
        return list(selected) if index in selected else [index]

    def set_structure_tools(self, active: bool) -> None:
        """Whether the menu offers the tools that change which steps exist (Remove step, Add step, Unify selected steps, Restore removed steps) and the evaluation roles (Use as
        > pair > Baseline / Signal). The owner turns them on while the Experimental plan tab is the active one, so nothing structural happens by accident while working on the traces."""
        self._structure_tools = bool(active)

    def structure_tools_active(self) -> bool:
        return self._structure_tools

    def _say(self, text: str) -> None:
        QToolTip.showText(QCursor.pos(), text, self._plot)

    def _has_own_colour(self, step) -> bool:
        if step.is_added:
            return step.color is not None
        edit = self._plan.state().edit_for(step.key)
        return edit is not None and edit.color is not None

    def build_menu(self, index: int) -> QMenu | None:
        """The menu for step `index` (None when there is no such step). Colour, Default colour, Reset, Remove and Unify act on all selected steps when the clicked one is
        selected; Edit text, Add step and the roles on the clicked step only. Each action is connected; `_show_menu` pops it up. An entry is in the menu only
        while it can be done (2026-11-19, maintainer): Default colour needs a colour of its own, Reset an edited step, Reset all an edit, Unify steps that touch, Restore
        a removed step, Add step the plotted axis, Use as a single step."""
        steps = self._plan.steps()
        if not 0 <= index < len(steps):
            return None
        targets = [i for i in self._targets(index) if 0 <= i < len(steps)]
        many = len(targets) > 1
        step = steps[index]
        menu = QMenu(self._plot)
        header = menu.addAction(f"{len(targets)} steps selected" if many else (f"Step {step.order}: {step.label}" if step.label else f"Step {step.order}"))
        header.setEnabled(False)
        menu.addSeparator()
        if self.baseline_menu is not None and self.baseline_menu(menu, [steps[i] for i in targets]):
            menu.addSeparator()  # the Range baseline's edit is on: its anchor-step items first, the plan's items below
        give_icon(menu.addAction("Edit text..."), "rename").triggered.connect(lambda _checked=False: self._edit_text(index))
        give_icon(menu.addAction("Colour..."), "colour").triggered.connect(lambda _checked=False: self._choose_colour(index, targets))
        if any(self._has_own_colour(steps[i]) for i in targets):
            give_icon(menu.addAction("Default colour"), "colour_clear").triggered.connect(lambda _checked=False: self._plan.set_colors(targets, None))
        if self._plot.step_guides(targets):  # a reference line at the step's mean (2026-11-27); only while the step table has a number for a step
            guide = give_icon(menu.addAction("Add guides from steps" if many else "Add guide from step"), "guide_from_step")
            guide.triggered.connect(lambda _checked=False: self._plot.request_guides_from_steps(targets))
        same = same_label_indices([s.label for s in steps], index)
        if len(same) > 1:  # 2026-11-29: only while another step carries the clicked step's label (an empty label matches nothing)
            pick = give_icon(menu.addAction(f"Select same label ({len(same)})"), "select_steps")
            pick.setToolTip("Select every step whose label is the same as this step's (spaces at the ends ignored, capitals count). Hold Ctrl to add them to the current selection.")
            pick.triggered.connect(lambda _checked=False: self._select_same_label(same, index))
        if self._context() is not None:  # 2026-11-29: the grid the step lands on comes from the plotted cubes, as for a dragged edge
            if self._plot.plan_bar().is_move_armed():
                cancel = give_icon(menu.addAction("Cancel move"), "step_move")
                cancel.triggered.connect(lambda _checked=False: self.disarm_move())
            else:
                move = give_icon(menu.addAction("Move steps" if many else "Move step"), "step_move")
                move.setToolTip("Then drag the step sideways to slide it along time (its length stays; the start snaps to a cube). Several selected steps move together. One undo step.")
                move.triggered.connect(lambda _checked=False: self.arm_move())
        menu.addSeparator()
        if any(steps[i].edited for i in targets):
            reset = give_icon(menu.addAction("Reset steps to measured" if many else "Reset step to measured"), "reset")
            reset.triggered.connect(lambda _checked=False: self._plan.reset_steps(targets))
        state = self._plan.state()
        if state.edits or state.removed or state.added:
            give_icon(menu.addAction("Reset all steps"), "reset").triggered.connect(lambda _checked=False: self._plan.reset_all())
        if self._structure_tools:
            self._add_structure_items(menu, index, targets, many)
        return menu

    def _add_structure_items(self, menu: QMenu, index: int, targets: list[int], many: bool) -> None:
        """Remove / add / unify steps, restore the removed ones, and "Use as" (the baseline and signal step of each evaluation pair, B1 / S1 ... on the bar)."""
        menu.addSeparator()
        remove = give_icon(menu.addAction("Remove steps" if many else "Remove step"), "step_remove")
        remove.triggered.connect(lambda _checked=False: self._plan.remove_steps(targets))
        if self._context() is not None:  # the grid a new boundary snaps to comes from the plotted cubes
            add = give_icon(menu.addMenu("Add step"), "step_add")
            for text, side, key in (("In front of this step", "before", "step_before"), ("Behind this step", "after", "step_after")):
                give_icon(add.addAction(text), key).triggered.connect(lambda _checked=False, where=side: self._add_step(index, where))
        if self._plan.can_unify(targets):  # two or more selected steps with no other step between them
            give_icon(menu.addAction("Unify selected steps"), "step_merge").triggered.connect(lambda _checked=False: self._unify(targets))
        if self._plan.has_removed():
            give_icon(menu.addAction("Restore removed steps"), "step_restore").triggered.connect(lambda _checked=False: self._plan.restore_removed())
        menu.addSeparator()
        self._add_use_as(menu, index, many)
        self._add_use_for_bulk(menu, targets)

    def _add_use_for_bulk(self, menu: QMenu, targets: list[int]) -> None:
        """"Use for S_bulk": a check mark, on when every step it acts on is in the S_bulk set. Unlike the pair roles it takes several steps at once (the selection);
        clicking it when it is on takes them out again."""
        steps = self._plan.steps()
        in_set = {step.ref for step in self._plan.bulk_steps()}
        all_in = bool(targets) and all(steps[i].ref in in_set for i in targets)
        action = give_icon(menu.addAction("Use for S_bulk (Sb)"), "use_bulk")
        action.setCheckable(True)
        action.setChecked(all_in)
        action.setToolTip("Put the step(s) into the bulk sensitivity fit (their means against the solutions' refractive indices); click again to take them out.")
        if all_in:
            action.triggered.connect(lambda _checked=False: self._plan.remove_from_bulk(targets))
        else:
            action.triggered.connect(lambda _checked=False: self._plan.add_to_bulk(targets))

    def _add_use_as(self, menu: QMenu, index: int, many: bool) -> None:
        """"Use as" > one submenu per evaluation pair that is on offer (`pairs_offered`) > Baseline / Signal, each a check mark that is on when this step plays that role.
        The roles belong to one step, so the whole menu is left out while several steps are selected."""
        if many:
            return
        step = self._plan.steps()[index]
        state = self._plan.state()
        use_as = give_icon(menu.addMenu("Use as"), "use_as")
        for number in range(1, pairs_offered(state.pairs) + 1):
            word = "Pair" if state.pair(number) is not None else "New pair"  # a pair with nothing set yet is the one this menu would start
            pair_menu = use_as.addMenu(f"{word} {number} (B{number} / S{number})")
            for role, name, letter in (("baseline", "Baseline", "B"), ("signal", "Signal", "S")):
                chip = f"{letter}{number}"
                on = chip in step.roles
                action = pair_menu.addAction(f"{name} ({chip})")
                action.setCheckable(True)
                action.setChecked(on)
                action.triggered.connect(lambda _checked=False, which=role, pair=number, was_on=on: self._plan.set_role(which, None if was_on else index, pair))

    def _select_same_label(self, same: tuple[int, ...], index: int) -> None:
        """"Select same label": those steps become the selection; with Ctrl held when the entry is clicked they are added to the current one (as Ctrl+click adds a step)."""
        keep = self.selected_steps() if bool(QGuiApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier) else []
        self._plot.plan_bar().select_many(sorted({*keep, *same}), anchor=index)

    def _add_step(self, index: int, side: str) -> None:
        context = self._context()
        if context is None:
            self._say(NO_TRACES_SAY)
            return
        self._select_new(self._plan.add_step(index, side, context.grid_unix_ms))

    def _select_new(self, ref) -> None:
        """Select the step a command made (`ref`; None: it made none), ready to be dragged into place. Says so when the bar that would show it is hidden."""
        new = self._plan.step_by_ref(ref) if ref is not None else None
        if new is None:
            return
        bar = self._plot.plan_bar()
        bar.select(new.order - 1)
        if not bar.is_shown():
            self._say(BAR_HIDDEN_SAY)

    def _unify(self, targets: list[int]) -> None:
        runs = self._plan.unify_runs(targets)  # before the change: steps 2, 3, 5, 6 give [[2, 3], [5, 6]]
        groups = self._plan.unify_groups(targets)
        with undo_manager.step("Unify steps"):  # the merge and the move of the anchor marks are one undo step
            done = self._plan.unify_steps(targets)
            if done and self.anchor_handover is not None:
                self.anchor_handover(groups)
        if done:
            became, removed_before = [], 0
            for run in runs:  # each group's first step is the one that stays; the steps removed in front of it shift its number down
                became.append(run[0] - removed_before)
                removed_before += len(run) - 1
            self._plot.plan_bar().select_many(became, anchor=became[0])  # the steps they became

    # -- the ribbon's Edit group (2026-11-10): the right-click menu's commands, applied to the steps selected on the bar ------------------

    def selected_steps(self) -> list[int]:
        """The indices of the steps selected on the bar that exist in the plan (the bar's selection can briefly name a step that has just gone)."""
        count = len(self._plan.steps())
        return [i for i in self._plot.plan_bar().selected_indices() if 0 <= i < count]

    def can_merge_selected(self) -> bool:
        return self._plan.can_unify(self.selected_steps())

    def add_at_selection(self, side: str) -> None:
        """A new step in front of (``"before"``) or behind (``"after"``) the selected step; nothing unless exactly one step is selected (as the menu's, it needs the plotted axis)."""
        selected = self.selected_steps()
        if len(selected) == 1:
            self._add_step(selected[0], side)
        else:
            self._say("Add a step next to a step: select exactly one step on the plan bar first." if selected else "Add a step next to a step: select one step on the plan bar first.")

    def cursor_unix_ms(self) -> float | None:
        """The time of the cube cursor on the plot, or None when it is not on the plot (nothing drawn, or the cube is not one of the plotted cubes)."""
        return None if self._cursor is None else self._cursor()

    def add_at_cursor(self, reach: str = "end") -> None:
        """A new step from the cursor on (``reach`` "end") or up to the cursor ("start"), with no step chosen (`ExperimentPlanModule.add_step_at`); it is selected afterwards,
        ready to be dragged into place."""
        context, at = self._context(), self.cursor_unix_ms()
        if context is None or at is None:
            self._say(NO_CURSOR_SAY)
            return
        self._select_new(self._plan.add_step_at(at, context.grid_unix_ms, reach))

    def can_add_at_x(self, x: float, reach: str) -> bool:
        """Whether a step can go from the plot's x towards `reach` (traces drawn, and room there)."""
        context = self._context()
        return context is not None and self._plan.can_add_step_at(context.axis.unix_ms_at(x), context.grid_unix_ms, reach)

    def add_at_x(self, x: float, reach: str) -> None:
        """A new step from the plot's x on, or up to it (the view menu's "Add experimental step" entries), by the rules of `add_at_cursor`."""
        context = self._context()
        if context is None:
            self._say(NO_TRACES_SAY)
            return
        self._select_new(self._plan.add_step_at(context.axis.unix_ms_at(x), context.grid_unix_ms, reach))

    def split_at_cursor(self) -> None:
        """The step the cursor is inside, cut in two at the cursor (`ExperimentPlanModule.split_step_at`); no step has to be selected. The second part, the new step, is selected
        afterwards."""
        context, at = self._context(), self.cursor_unix_ms()
        if context is None or at is None:
            self._say(NO_CURSOR_SAY)
            return
        self._select_new(self._plan.split_step_at(at, context.grid_unix_ms))

    def remove_selected(self) -> None:
        selected = self.selected_steps()
        if selected:
            self._plan.remove_steps(selected)
        else:
            self._say("Remove step: select one or more steps on the plan bar first.")

    def merge_selected(self) -> None:
        selected = self.selected_steps()
        if self._plan.can_unify(selected):
            self._unify(selected)
        else:
            self._say("Merge steps: select two or more steps that lie next to each other. Steps with an unselected step between them are not joined.")

    def restore_removed(self) -> None:
        if self._plan.has_removed():
            self._plan.restore_removed()
        else:
            self._say("Restore removed steps: no step has been removed.")

    def _show_menu(self, index: int, position: QPoint) -> None:
        menu = self.build_menu(index)
        if menu is not None:
            menu.exec(position)
            menu.deleteLater()

    def _choose_colour(self, index: int, targets: list[int]) -> None:
        shown = next((s for s in self._plot.plan_bar().steps() if s.index == index), None)
        current = QColor(shown.color) if shown is not None else QColor("#4e79a7")
        colour = QColorDialog.getColor(current, self._plot, "Choose the colour of the steps" if len(targets) > 1 else "Choose the colour of the step")
        if colour.isValid():
            self._plan.set_colors(targets, colour.name())
