"""``PlanBarItem``: the experiment steps drawn as a coloured bar along the top or bottom of the Sensorgram plot.

Screen purpose: show which solution ran when, on the same x axis as the traces (time or cube number), in the way the singleLSPR Acquisition sensorgram shows its
pump-plan steps, and let the user change them with the pointer. Design: ``docs/experimental_plan_bar_design_2026-10-26.md``; what is drawn and where the text goes is computed
by ``plan/bar_model.py`` (pure); this file paints it and turns pointer gestures into signals.

One item for all steps, added to the plot's ViewBox. Its x is in data coordinates (it follows pan and zoom); its y is glued to the edge of the plot, so everything is
drawn in device pixels: ``paint`` reads the item-to-device transform, resets the painter and draws in pixels (a text drawn through the data transform would be scaled with
the axes). It is drawn **behind** the traces and behind the baseline selector (z -20): where they overlap the baseline band is on top and gets the pointer first.

**Gestures** (the item only reports them; ``plan_actions.py`` turns them into commands of ``ExperimentPlanModule``):
- left click on a step **selects** it; Ctrl+click adds it to the selection (or takes it out), Shift+click adds it and every step between it and the last one clicked. Selected steps are
  marked by a solid bar on each of their left and right edges. A click elsewhere in the plot, or `clear_selection`, deselects. A single click on a step is taken by the bar, so it does
  not move the cube slider.
- left-drag on an edge of a **selected** step (5 px either side): ``edge_drag_started`` / ``edge_dragged`` (the data x under the pointer, and whether the boundary is moved with its
  neighbour: Shift is held, or both steps that meet there are selected) / ``edge_drag_finished``. Only selected steps' edges can be grabbed, so two steps that meet at one boundary
  never compete for it. A left-drag anywhere else is not accepted, so the plot behaves as before.
- **Move mode** (the step menu's "Move", `set_move_armed`): the next left-drag that starts on a selected step slides every selected step along time, lengths kept
  (``move_started`` / ``move_dragged`` / ``move_finished``; the data x of the press, then of the pointer). The pointer over a selected step is the four-way arrow. The mode ends
  after that one drag, or when the selection changes. Armed, edges are not resized: the whole step is the handle.
- left double-click on a step (its bar, or its label in the Data mode): ``text_edit_requested``.
- right-click on a step: selects it (Ctrl: adds it to the selection) and asks for ``menu_requested(index, screen position)``. pyqtgraph's ViewBox takes a right-click before any item, so the plot lets it ask ``claims_scene_pos`` first.
- hover: the step's tooltip, and a resize cursor over a boundary (``hover_at``, driven by the plot's mouse-move).

The hit area (`shape`) is the strip of the bar, widened by the boundary tolerance, plus the labels of the Data mode: elsewhere in the plot nothing changes.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QIcon, QPainter, QPainterPath, QPen, QTransform
from PyQt6.QtWidgets import QApplication

from lspr_ui import get_active_theme, load_tabler_icon

from ...plan.bar_model import (
    ALIGN_DATA,
    MIN_TEXT_WIDTH_PX,
    POSITION_BOTTOM,
    POSITION_TOP,
    ROLES_AUTO,
    SIDE_RIGHT,
    PlanBarSettings,
    PlanBarStep,
    click_selection,
    contrast_text_color,
    grab_edge,
    text_top_y,
)
from ...plan.edits import BULK_CHIP
from ...plan.role_colors import GRAY_MIDDLE, KIND_BULK, bulk_grays, parse_role, role_fill
from .device_item import DeviceSpaceItem

Z_VALUE = -20  # below the filled bands of an average (-10), the baseline selector (-5) and every trace (0)
EDGE_TOLERANCE_PX = 5.0  # how close to a boundary the pointer must be to take hold of it
_EDGE_ALPHA = 90
_TEXT_SIDE_MARGIN_PX = 4.0
_ANCHOR_MARK_PX = 12.0  # the anchor drawn in a Range baseline anchor step's lower left corner
_CHIP_GAP_PX = 3.0  # between the evaluation chips of one step
_CHIP_MARGIN_PX = 2.0  # from the step's end and from the edge the chips are measured from


@dataclass(frozen=True)
class DrawnChip:
    """One evaluation chip (``B1``, ``S1``, ``Sb``) as it is placed, in device pixels."""

    step_index: int
    role: str
    rect: QRectF
    fill: str  # '#rrggbb'
    alpha: float
    outlined: bool  # the S_bulk greys: a white or a black chip needs an edge on a plot of either colour


@dataclass(frozen=True)
class DrawnStep:
    """One step as it is painted, in device pixels."""

    step: PlanBarStep
    rect: QRectF  # the bar segment, clipped to the plot area
    left_edge: float | None  # device x of the step's start / end when inside the plot area (a boundary line is drawn there while `edge_lines` is on)
    right_edge: float | None
    text: str  # elided to fit; empty when no text is drawn
    text_rect: QRectF | None
    text_color: str


def _whole_pixel_columns(rect: QRectF) -> QRectF:
    """`rect` with its left and right on whole device pixels. Two steps that meet share one boundary x, which rounds to the same pixel for both, so their fills meet
    exactly. Drawn with antialiasing, two fills at a fractional x would each cover part of the shared pixel column, and two translucent part-covers there show as a faint
    seam once no edge line is drawn over it (measured: 125 against 138 in the red channel of a 50 % red fill). Without antialiasing (the plot's default) Qt rounds them the same
    way already."""
    left, right = round(rect.left()), round(rect.right())
    return QRectF(float(left), rect.top(), float(right - left), rect.height())


class PlanBarItem(DeviceSpaceItem):
    edge_drag_started = pyqtSignal(int, str)  # (step index, "start" | "end")
    edge_dragged = pyqtSignal(int, str, float, bool)  # ... the data x under the pointer, and whether to move the shared boundary with the neighbour (Shift, or both selected)
    edge_drag_finished = pyqtSignal()
    move_started = pyqtSignal(float)  # Move mode: a drag on a selected step began; the data x of the press
    move_dragged = pyqtSignal(float)  # ... the data x under the pointer now
    move_finished = pyqtSignal()
    text_edit_requested = pyqtSignal(int)  # step index
    menu_requested = pyqtSignal(int, QPoint)  # step index, where on the screen
    selection_changed = pyqtSignal(object)  # the selected steps' indices, a sorted tuple (empty: none)

    _x_map = None  # the plot's `BreakMap` while its x axis has breaks (`set_x_map`); a class default because pyqtgraph's constructor reaches into the item first

    def __init__(self) -> None:
        super().__init__()
        self._steps: tuple[PlanBarStep, ...] = ()  # as drawn: x in the plot's drawn units (`set_x_map`)
        self._data_steps: tuple[PlanBarStep, ...] = ()  # as given: x in data units
        self._data_preview: tuple[tuple[float, float], ...] = ()
        self._settings = PlanBarSettings()
        self._text_color = "#e6edf3"  # text drawn on the plot background (the Data mode), and the colour of the boundary lines
        self._background = "#1b1f24"  # the plot background, for the text colour on a transparent fill
        self._accent = "#4e8cff"  # the bars on the edges of the selected steps
        self._selected: tuple[int, ...] = ()  # indices of the selected steps (sorted); only their edges can be dragged
        self._anchor: int | None = None  # the step a Shift-click measures its range from
        self._dragging: tuple[int, str] | None = None  # (step index, edge) while a boundary is held
        self._locked = False  # no pointer gestures (the Sensorgram's anchor-point edit mode): `set_locked`
        self._move_armed = False  # Move mode (the step menu's "Move"): the next drag on a selected step slides the selected steps; `set_move_armed`
        self._moving = False  # a Move drag is running
        self._drag_together = False  # the boundary being held is shared by two selected steps: both move
        self._baseline_anchors: frozenset[int] = frozenset()  # steps marked as Range baseline anchors: a small anchor in their lower left corner
        self._anchor_icons: dict[tuple[str, int], QIcon] = {}  # (colour, size in px) -> the anchor mark, made once (a handful: one per step colour)
        self._bulk_grays: dict[int, str] = {}  # step index -> the grey of its Sb chip, made from ALL the steps of the plan (so it does not change while panning or zooming)
        self._preview: tuple[tuple[float, float], ...] = ()  # the batch edit's proposed extents (data x), drawn over the bar while a Batch edit pop-up is open
        self._keep_out = (0.0, 0.0)  # pixels at the top / bottom edge of the plot that the stats table takes: the names of a Full bar stay out of them (`set_keep_out`)
        self.setZValue(Z_VALUE)

    # -- what to draw ---------------------------------------------------------------------------------------------------

    def set_x_map(self, x_map) -> None:
        """The plot's axis has breaks (`domain/axis_breaks.BreakMap`; None or an inactive map: none): the steps and the preview are given in data x and drawn at their drawn x,
        and a dragged edge is reported in data x again. The bar keeps both, so a changed map re-draws them without being asked for the steps again."""
        self._x_map = x_map
        self.set_plan(self._data_steps, self._settings)
        self.set_preview(self._data_preview, force=True)

    def _drawn_x(self, x: float) -> float:
        return x if self._x_map is None else float(self._x_map.forward(x))

    def _data_x(self, v: float) -> float:
        return v if self._x_map is None else float(self._x_map.inverse(v))

    def set_plan(self, steps: tuple[PlanBarStep, ...] | list[PlanBarStep], settings: PlanBarSettings) -> None:
        self.prepareGeometryChange()
        self._data_steps = tuple(steps)
        self._steps = tuple(replace(step, x_start=self._drawn_x(step.x_start), x_end=self._drawn_x(step.x_end)) for step in self._data_steps) if self._x_map is not None and self._x_map.active else self._data_steps
        self._settings = settings
        # the S_bulk steps' greys, from dark (lowest level) to white (highest), judged over every step of the plan, not only those in view
        self._bulk_grays = bulk_grays({s.index: None if s.levels is None else s.levels.median for s in self._steps if BULK_CHIP in s.roles})
        present = {step.index for step in self._steps}
        if any(index not in present for index in self._selected):
            self._set_selection(tuple(i for i in self._selected if i in present), self._anchor if self._anchor in present else None)  # a step is gone (another dataset, no traces)
        self.update()

    def set_preview(self, extents: tuple[tuple[float, float], ...] | list[tuple[float, float]], *, force: bool = False) -> None:
        """The batch edit's preview: `(x start, x end)` in data x of each step as it would be after the edit; empty clears it. Drawing only (`_paint_preview`)."""
        extents = tuple((float(a), float(b)) for a, b in extents)
        if extents != self._data_preview or force:
            self._data_preview = extents
            self._preview = tuple((self._drawn_x(a), self._drawn_x(b)) for a, b in extents)
            self.update()

    def preview(self) -> tuple[tuple[float, float], ...]:
        return self._data_preview

    def set_keep_out(self, top_px: float, bottom_px: float) -> None:
        """The band at the top / bottom edge of the plot that the step stats table (with the legend) takes, in pixels: the names of a Full bar, whose strip is the whole plot, are
        placed outside it, so they never overlap the rows. (0, 0): nothing to keep out of. Display only: it moves text, nothing else."""
        keep = (max(float(top_px), 0.0), max(float(bottom_px), 0.0))
        if keep != self._keep_out:
            self._keep_out = keep
            self.update()

    def set_baseline_anchors(self, indices: frozenset[int] | set[int]) -> None:
        """The steps (by index) marked as anchors of the Range baseline: each gets a small anchor in its lower left corner."""
        indices = frozenset(int(i) for i in indices)
        if indices != self._baseline_anchors:
            self._baseline_anchors = indices
            self.update()

    def baseline_anchors(self) -> frozenset[int]:
        return self._baseline_anchors

    def set_theme(self, text_color: str, background: str, accent: str | None = None) -> None:
        self._text_color, self._background = text_color, background
        if accent is not None:
            self._accent = accent
        self.update()

    # -- selection ------------------------------------------------------------------------------------------------------------

    def selected_indices(self) -> tuple[int, ...]:
        return self._selected

    def is_selected(self, index: int) -> bool:
        return index in self._selected

    def select(self, index: int | None) -> None:
        """Select only the step with this index (None: none). Never a step that is not on the bar."""
        self.select_many(() if index is None else (index,), anchor=index)

    def select_many(self, indices: tuple[int, ...] | list[int], anchor: int | None = None) -> None:
        self._set_selection(tuple(indices), anchor)

    def click_select(self, index: int, *, ctrl: bool = False, shift: bool = False) -> None:
        """What a left click on step `index` does to the selection (see `bar_model.click_selection`)."""
        selection, anchor = click_selection(self._selected, self._anchor, index, [step.index for step in self._steps], ctrl=ctrl, shift=shift)
        self._set_selection(selection, anchor)

    def clear_selection(self) -> None:
        self._set_selection((), None)

    def _set_selection(self, indices: tuple[int, ...], anchor: int | None) -> None:
        present = {step.index for step in self._steps}
        indices = tuple(sorted({i for i in indices if i in present}))
        self._anchor = anchor if anchor in present and indices else None
        if indices == self._selected:
            return
        self._selected = indices
        self.set_move_armed(False)  # the steps the move was meant for are not the selection any more
        self.update()
        self.selection_changed.emit(indices)

    def steps(self) -> tuple[PlanBarStep, ...]:
        return self._steps

    def settings(self) -> PlanBarSettings:
        return self._settings

    def is_shown(self) -> bool:
        return bool(self._steps) and self._settings.visible

    def is_dragging(self) -> bool:
        return self._dragging is not None

    # -- geometry in data coordinates ---------------------------------------------------------------------------------------

    def boundingRect(self) -> QRectF:
        return self.view_rect() if self.is_shown() else QRectF()

    def _pixel_width(self) -> float:
        """Data units per pixel along x (0 without a view)."""
        transform = self._device_transform()
        if transform is None:
            return 0.0
        inverse, ok = transform.inverted()
        return abs(inverse.map(QPointF(1.0, 0.0)).x() - inverse.map(QPointF(0.0, 0.0)).x()) if ok else 0.0

    def _strip_data(self, view: QRectF) -> tuple[float, float]:
        """(y0, y1) of the bar in data coordinates, y0 < y1. The data y axis grows upwards, so the top of the plot is the view rect's `bottom()`."""
        settings = self._settings
        if settings.is_full:
            return view.top(), view.bottom()
        transform = self._device_transform()
        plot_px = 0.0 if transform is None else abs(transform.mapRect(view).height())
        # the bar is never lower than one line of its text (`PlanBarSettings.strip_height_px`): as a share of the plot height, so it can be laid out in data coordinates
        share = settings.height_fraction if plot_px <= 0.0 else min(settings.strip_height_px(plot_px, QFontMetricsF(self.font()).height()) / plot_px, 1.0)
        height = share * view.height()
        if settings.position == POSITION_TOP:
            return view.bottom() - height, view.bottom()
        return view.top(), view.top() + height

    def _text_rects_data(self) -> list[tuple[PlanBarStep, QRectF]]:
        """The labels that sit outside the bar (the Data mode), in data coordinates, so that they answer the pointer too."""
        transform = self._device_transform()
        if transform is None or self._settings.text_align != ALIGN_DATA:
            return []
        inverse, ok = transform.inverted()
        if not ok:
            return []
        return [(d.step, inverse.mapRect(d.text_rect)) for d in self.layout(transform, self.view_rect()) if d.text_rect is not None]

    def shape(self) -> QPainterPath:
        """Only the bar's strip (a few pixels wider at each boundary) and the labels answer hover and clicks, not the whole plot that the bounding
        rectangle covers, so a drag elsewhere still pans."""
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.WindingFill)  # the default odd-even rule makes the overlap of two neighbouring rectangles (exactly the boundary between two steps) a hole
        view = self.view_rect()
        if not self.is_shown() or view.isEmpty():
            return path
        y0, y1 = self._strip_data(view)
        tolerance = EDGE_TOLERANCE_PX * self._pixel_width()
        for step in self._steps:
            path.addRect(QRectF(step.x_start - tolerance, y0, step.x_end - step.x_start + 2.0 * tolerance, y1 - y0).normalized())
        for _step, rect in self._text_rects_data():
            path.addRect(rect)
        return path

    def step_at_x(self, x: float) -> PlanBarStep | None:
        return next((step for step in self._steps if step.x_start <= x < step.x_end), None)

    def tooltip_at(self, x: float) -> str:
        step = self.step_at_x(x)
        return "" if step is None else step.tooltip

    def step_at_local(self, local: QPointF) -> PlanBarStep | None:
        """The step under a point (item coordinates): the one whose bar is there, else the one whose label is."""
        view = self.view_rect()
        if self.is_shown() and not view.isEmpty():
            y0, y1 = self._strip_data(view)
            if y0 <= local.y() <= y1:
                step = self.step_at_x(local.x())
                if step is not None:
                    return step
        for step, rect in self._text_rects_data():
            if rect.contains(local):
                return step
        return None

    def edge_at_local(self, local: QPointF) -> tuple[int, str, bool] | None:
        """(step index, edge, together) of the selected step's edge under a point on the bar, or None. With nothing selected no edge can be taken; a label outside the bar has no
        edges. `together`: the edge is a boundary two selected steps share, so both move (`bar_model.grab_edge`)."""
        view = self.view_rect()
        if not self._selected or not self.is_shown() or view.isEmpty():
            return None
        y0, y1 = self._strip_data(view)
        if not y0 <= local.y() <= y1:
            return None
        return grab_edge(self._steps, self._selected, local.x(), EDGE_TOLERANCE_PX * self._pixel_width())

    def set_locked(self, locked: bool) -> None:
        """Locked (the Sensorgram's anchor-point edit mode): the bar is still drawn but takes no pointer gesture at all (no select, no boundary
        drag, no text edit, no menu, no resize cursor), so every click goes to the plot underneath."""
        self._locked = bool(locked)
        if self._locked:
            self.setToolTip("")
            self.unsetCursor()

    def is_locked(self) -> bool:
        return self._locked

    def set_move_armed(self, armed: bool) -> None:
        """Move mode on or off: armed, the next left-drag on a selected step slides every selected step along time (`move_started` / `move_dragged` / `move_finished`)
        instead of resizing; the mode ends after that one drag, when the selection changes, or when the menu's "Cancel move" is chosen. Only a selected step can be armed."""
        armed = bool(armed) and bool(self._selected) and not self._moving
        if armed == self._move_armed:
            return
        self._move_armed = armed
        if not armed:
            self.unsetCursor()
        self.update()

    def is_move_armed(self) -> bool:
        return self._move_armed

    def claims_scene_pos(self, scene_pos: QPointF) -> bool:
        """Whether a click at this scene position is on a step (the plot asks before the ViewBox raises its own menu)."""
        return not self.is_locked() and self.is_shown() and self.step_at_local(self.mapFromScene(scene_pos)) is not None

    def device_rect_of(self, index: int) -> QRectF | None:
        """Where the bar of step `index` is in viewport pixels (None when it is not in view): the in-place editor goes there."""
        transform = self._device_transform()
        if transform is None or not self.is_shown():
            return None
        return next((d.rect for d in self.layout(transform, self.view_rect()) if d.step.index == index), None)

    def hover_at(self, local: QPointF) -> None:
        """The pointer is over the plot at this point (item coordinates): show the step's tooltip, and a resize cursor over a boundary."""
        if self.is_locked():
            return
        step = self.step_at_local(local)
        if step is None:
            self.setToolTip("")
        else:
            hint = (
                "Drag its edges to resize it. Shift moves a shared boundary with the neighbouring step (so does selecting both). Ctrl+click adds a step, Shift+click a range."
                if step.index in self._selected else "Click to select it (Ctrl+click adds, Shift+click adds a range), then drag its edges."
            )
            if self._move_armed and step.index in self._selected:
                hint = "Move: drag sideways to slide the selected step(s); the length is kept. Select another step to cancel."
            self.setToolTip(f"{step.tooltip}\n{hint}")
        if self._move_armed and step is not None and step.index in self._selected:
            self.setCursor(Qt.CursorShape.SizeAllCursor)  # the whole step moves (its edges too), so the four-way arrow, not the edge's left-right one
        elif self.edge_at_local(local) is not None and not self._move_armed:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        else:
            self.unsetCursor()

    # -- pointer gestures -----------------------------------------------------------------------------------------------------

    def mouseDragEvent(self, ev) -> None:
        """Left-drag on a boundary moves it. Anything else is declined, so the plot's own drags (the baseline selector, the cube handle) are untouched."""
        if ev.button() != Qt.MouseButton.LeftButton or not self.is_shown() or (self.is_locked() and self._dragging is None and not self._moving):
            ev.ignore()
            return
        if self._move_armed or self._moving:
            self._move_drag_event(ev)
            return
        if ev.isStart():
            hit = self.edge_at_local(ev.buttonDownPos())
            if hit is None:
                ev.ignore()
                return
            self._dragging, self._drag_together = (hit[0], hit[1]), hit[2]
            self.edge_drag_started.emit(hit[0], hit[1])
        if self._dragging is None:
            ev.ignore()
            return
        ev.accept()
        index, edge = self._dragging
        self.edge_dragged.emit(index, edge, self._data_x(float(ev.pos().x())), self._drag_together or bool(ev.modifiers() & Qt.KeyboardModifier.ShiftModifier))
        if ev.isFinish():
            self._dragging = None
            self._drag_together = False
            self.edge_drag_finished.emit()

    def _move_drag_event(self, ev) -> None:
        """Move mode: a drag that starts on a selected step slides the selected steps; one that starts anywhere else is declined (the plot pans or moves the cube as before)."""
        if ev.isStart():
            step = self.step_at_local(ev.buttonDownPos())
            if step is None or step.index not in self._selected:
                ev.ignore()
                return
            self._moving = True
            self.move_started.emit(self._data_x(float(ev.buttonDownPos().x())))
        if not self._moving:
            ev.ignore()
            return
        ev.accept()
        self.move_dragged.emit(self._data_x(float(ev.pos().x())))
        if ev.isFinish():
            self._moving = False
            self.set_move_armed(False)  # one move per arming
            self.move_finished.emit()

    def mouseClickEvent(self, ev) -> None:
        step = self.step_at_local(ev.pos()) if self.is_shown() and not self.is_locked() else None
        if step is None:
            ev.ignore()
            return
        if ev.button() == Qt.MouseButton.LeftButton:
            ev.accept()  # taken: a click on the bar must not move the cube slider
            if ev.double():
                if step.index not in self._selected:
                    self.select(step.index)  # the click before it already did, unless this one came alone
                self.text_edit_requested.emit(step.index)
            else:
                modifiers = ev.modifiers()
                self.click_select(
                    step.index, ctrl=bool(modifiers & Qt.KeyboardModifier.ControlModifier), shift=bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
                )
        elif ev.button() == Qt.MouseButton.RightButton:
            ev.accept()
            if step.index not in self._selected:
                if ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    self.click_select(step.index, ctrl=True)  # Ctrl+right-click adds the step, as Ctrl+click does: "Select same label" can then add to this selection
                else:
                    self.select(step.index)  # the menu acts on the selection; on a step outside it, on that step alone
            screen = ev.screenPos()
            self.menu_requested.emit(step.index, QPoint(int(screen.x()), int(screen.y())))
        else:
            ev.ignore()

    # -- layout and painting (device pixels) ---------------------------------------------------------------------------------

    def font(self) -> QFont:
        font = QFont(QApplication.font())
        font.setPointSizeF(float(self._settings.text_pt))
        return font

    def layout(self, to_device: QTransform, view: QRectF) -> list[DrawnStep]:
        """Where each step and its text go, given the data -> device transform and the visible data rectangle. No painting."""
        settings = self._settings
        area = to_device.mapRect(view)
        if area.isEmpty():
            return []
        metrics = QFontMetricsF(self.font())
        text_height = metrics.height()
        strip = min(settings.strip_height_px(area.height(), text_height), area.height())  # never lower than one line of text: the names stay
        if settings.is_full:
            bar_top, bar_bottom = area.top(), area.bottom()
        elif settings.position == POSITION_TOP:
            bar_top, bar_bottom = area.top(), area.top() + strip
        else:
            bar_top, bar_bottom = area.bottom() - strip, area.bottom()
        chip_metrics = QFontMetricsF(self._chip_font())
        drawn: list[DrawnStep] = []
        for step in self._steps:
            x0 = to_device.map(QPointF(step.x_start, 0.0)).x()
            x1 = to_device.map(QPointF(step.x_end, 0.0)).x()
            left, right = max(x0, area.left()), min(x1, area.right())
            if right <= left:
                continue
            rect = QRectF(left, bar_top, right - left, bar_bottom - bar_top)
            text, text_rect, text_color = "", None, self._text_color
            available = rect.width() - 2.0 * _TEXT_SIDE_MARGIN_PX
            if step.text and available >= MIN_TEXT_WIDTH_PX:
                levels_y = None
                if step.levels is not None and settings.text_align == ALIGN_DATA:
                    levels_y = tuple(to_device.map(QPointF(0.0, v)).y() for v in (step.levels.high, step.levels.median, step.levels.low))
                top = text_top_y(
                    settings, text_height=text_height, area_top=area.top(), area_bottom=area.bottom(), bar_top=bar_top, bar_bottom=bar_bottom, levels_y=levels_y,
                    keep_top=self._keep_out[0], keep_bottom=self._keep_out[1],
                )
                if top is not None:
                    # the evaluation chips sit in the bar too: a name on the same line as them gives way sideways
                    chips = self._chip_block(step, rect, area, chip_metrics)
                    name_left, available = self._clear_of_chips(step.text, rect, chips, top, text_height, metrics)
                    if available >= MIN_TEXT_WIDTH_PX:
                        text = metrics.elidedText(step.text, Qt.TextElideMode.ElideRight, int(available))
                        text_rect = QRectF(name_left, top, available, text_height)
                        on_fill = settings.text_align != ALIGN_DATA or settings.is_full or levels_y is None
                        if on_fill:
                            text_color = contrast_text_color(step.color, settings.alpha, self._background)
            drawn.append(
                DrawnStep(
                    step=step, rect=rect, left_edge=x0 if area.left() <= x0 <= area.right() else None,
                    right_edge=x1 if area.left() <= x1 <= area.right() else None, text=text, text_rect=text_rect, text_color=text_color,
                )
            )
        return drawn

    def paint(self, painter: QPainter, option, widget=None) -> None:
        if not self.is_shown():
            return
        view = self.view_rect()
        if view.isEmpty():
            return
        to_device = painter.worldTransform()
        drawn = self.layout(to_device, view)
        if not drawn:
            return
        area = to_device.mapRect(view)
        painter.save()
        painter.resetTransform()  # from here on x and y are device pixels
        painter.setClipRect(area)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setFont(self.font())
        edge = QColor(self._text_color)
        edge.setAlpha(_EDGE_ALPHA)
        painter.setPen(QPen(edge, 1.0))
        for item in drawn:
            fill = QColor(item.step.color)
            fill.setAlphaF(min(max(self._settings.alpha, 0.0), 1.0))
            painter.fillRect(_whole_pixel_columns(item.rect), fill)
            if self._settings.edge_lines:
                for x in (item.left_edge, item.right_edge):
                    if x is not None:
                        painter.drawLine(QPointF(x, item.rect.top()), QPointF(x, item.rect.bottom()))
        accent = QColor(self._accent)
        for item in drawn:
            if item.step.index not in self._selected:
                continue
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            for x in (item.left_edge, item.right_edge):  # solid bars on the left and right edge of every selected step; no frame along the top and bottom
                if x is not None:
                    painter.drawRect(QRectF(x - 1.2, item.rect.top(), 2.4, item.rect.height()))  # 2.4 px wide (was 6, 60 % thinner, maintainer)
        self._paint_preview(painter, to_device, drawn[0].rect)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for item in drawn:
            if item.text_rect is not None:
                painter.setPen(QColor(item.text_color))
                painter.drawText(item.text_rect, int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter), item.text)
        self._paint_role_chips(painter, drawn, area)
        self._paint_baseline_anchors(painter, drawn)
        painter.restore()

    def _paint_preview(self, painter: QPainter, to_device: QTransform, strip: QRectF) -> None:
        """The batch edit's preview (`set_preview`): each step's proposed extent as a gold, dashed-outlined box over the bar (the bar underneath keeps the step as it is now). `strip`:
        any drawn step's segment, for the bar's top and bottom."""
        if not self._preview:
            return
        gold = QColor(get_active_theme().accent_gold)
        fill = QColor(gold)
        fill.setAlpha(80)
        pen = QPen(gold, 1.6)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(fill)
        for x_start, x_end in self._preview:
            x0, x1 = to_device.map(QPointF(x_start, 0.0)).x(), to_device.map(QPointF(x_end, 0.0)).x()
            if x1 > x0:
                painter.drawRect(QRectF(x0, strip.top() + 1.0, x1 - x0, max(strip.height() - 2.0, 1.0)))

    def _paint_baseline_anchors(self, painter: QPainter, drawn: list[DrawnStep]) -> None:
        """A small anchor (Tabler's) in the lower left corner of every step marked as a Range baseline anchor, in the colour that reads on the step's fill."""
        if not self._baseline_anchors:
            return
        for item in drawn:
            spot = self._anchor_spot(item.step, item.rect)
            if spot is None:
                continue
            color = QColor(contrast_text_color(item.step.color, self._settings.alpha, self._background)).name()
            key = (color, int(round(spot.width())))
            icon = self._anchor_icons.get(key)
            if icon is None:  # kept: the bar is repainted on every pan, zoom and hover, and making the icon parses its SVG each time
                icon = self._anchor_icons[key] = load_tabler_icon("anchor", color=color, size=key[1])
            icon.paint(painter, spot.toRect())

    def _chip_font(self) -> QFont:
        font = self.font()
        font.setPointSizeF(max(6.0, font.pointSizeF() * 0.85))
        font.setBold(True)
        return font

    def _chip_fill(self, role: str, step_index: int) -> tuple[str, float, bool]:
        """(colour, opacity, outlined) of one chip. A pair is one colour: its signal chip (``S1``) in the pair's colour, its baseline chip (``B1``) the same colour darker and a little
        more transparent (`plan/role_colors.py`). ``Sb``: a grey from dark to white by the step's level among the S_bulk steps. Anything else: neutral, as the baseline chip once was."""
        fill = role_fill(role)
        if fill is not None:
            return fill[0], fill[1], False
        if parse_role(role)[0] == KIND_BULK:
            return self._bulk_grays.get(step_index, f"#{GRAY_MIDDLE:02x}{GRAY_MIDDLE:02x}{GRAY_MIDDLE:02x}"), 1.0, True
        return self._text_color, 0.43, False

    def _anchor_spot(self, step: PlanBarStep, rect: QRectF) -> QRectF | None:
        """Where the anchor mark of a Range baseline anchor step is drawn (its lower left corner); None for any other step, or when the step is too small to hold it."""
        if step.index not in self._baseline_anchors:
            return None
        size = min(_ANCHOR_MARK_PX, rect.height() - 2.0, rect.width() - 2.0)
        if size < 6.0:
            return None  # no room in a very thin or narrow step
        return QRectF(rect.left() + 2.0, rect.bottom() - 2.0 - size, size, size)

    def _chip_top(self, rect: QRectF, height: float) -> float:
        """Device y of the top of the chips of the step whose bar segment is `rect`. The chips are always inside the step's own segment of the bar, so they follow its height
        (they used to hang below / above a bar that is not full height, among the traces and the stats rows, which the maintainer did not want). ``roles_edge``
        top: at the segment's top; bottom: at its bottom; auto: in the middle of a bar of a few percent, at the top of a full-height bar (where the middle of the plot is the data).
        A segment barely higher than a chip keeps the chip inside it: the margin shrinks before the chip leaves."""
        settings = self._settings
        free = max(rect.height() - height, 0.0)  # what the segment has left over
        margin = min(_CHIP_MARGIN_PX, free / 2.0)
        if settings.roles_edge == POSITION_BOTTOM:
            return rect.bottom() - margin - height
        if settings.roles_edge == ROLES_AUTO and not settings.is_full:
            return rect.top() + free / 2.0
        return rect.top() + margin

    def _chip_block(self, step: PlanBarStep, rect: QRectF, area: QRectF, metrics: QFontMetricsF) -> tuple[QRectF, list[float]] | None:
        """The row of this step's chips as one rectangle, with the width of each chip (None: no chips for this step, or they are switched off). It starts at the left or the right
        end of the step's segment (``roles_side``); on the left it starts after the step's anchor mark when the two are on the same line."""
        if not self._settings.show_roles or not step.roles:
            return None
        height = metrics.height() + 2.0
        widths = [metrics.horizontalAdvance(role) + 8.0 for role in step.roles]
        total = sum(widths) + _CHIP_GAP_PX * (len(widths) - 1)
        y = self._chip_top(rect, height)
        if self._settings.roles_side == SIDE_RIGHT:
            x = min(rect.right(), area.right()) - _CHIP_MARGIN_PX - total
        else:
            x = max(rect.left(), area.left()) + _CHIP_MARGIN_PX
            spot = self._anchor_spot(step, rect)
            if spot is not None and spot.top() < y + height and y < spot.bottom():
                x = max(x, spot.right() + _CHIP_GAP_PX)  # a thin bar: the anchor is on the chips' line, they start after it
        return QRectF(x, y, total, height), widths

    def _clear_of_chips(
        self, text: str, rect: QRectF, chips: tuple[QRectF, list[float]] | None, top: float, text_height: float, metrics: QFontMetricsF,
    ) -> tuple[float, float]:
        """(left, width) of the room a step's name has, so it does not run into the step's chips. Chips on another line (a bar higher than two lines, the names at its other end,
        or the names over the data) take nothing. On the same line, a name that still clears them stays centred on the step as it was; one that would touch them uses what is
        left beside them (centred there), and is shortened to fit."""
        left, right = rect.left() + _TEXT_SIDE_MARGIN_PX, rect.right() - _TEXT_SIDE_MARGIN_PX
        if chips is None:
            return left, right - left
        block = chips[0]
        if not (block.top() < top + text_height and top < block.bottom()):
            return left, right - left
        half = min(metrics.horizontalAdvance(text), right - left) / 2.0
        centre = (left + right) / 2.0
        if self._settings.roles_side == SIDE_RIGHT:
            limit = block.left() - _CHIP_GAP_PX
            if centre + half <= limit:
                return left, right - left
            right = min(right, limit)
        else:
            limit = block.right() + _CHIP_GAP_PX
            if centre - half >= limit:
                return left, right - left
            left = max(left, limit)
        return left, max(right - left, 0.0)

    def role_chips(self, drawn: list[DrawnStep], area: QRectF) -> list[DrawnChip]:
        """Where every evaluation chip goes (no painting): a row of chips per step, at the left or the right end of its bar segment (``roles_side``), in the order of the step's roles
        read left to right either way, at the height `_chip_top` says. Empty when the chips are switched off (``show_roles``)."""
        if not self._settings.show_roles:
            return []
        metrics = QFontMetricsF(self._chip_font())
        chips: list[DrawnChip] = []
        for item in drawn:
            block = self._chip_block(item.step, item.rect, area, metrics)
            if block is None:
                continue
            row, widths = block
            x = row.left()
            for role, width in zip(item.step.roles, widths):
                fill, alpha, outlined = self._chip_fill(role, item.step.index)
                chips.append(DrawnChip(item.step.index, role, QRectF(x, row.top(), width, row.height()), fill, alpha, outlined))
                x += width + _CHIP_GAP_PX
        return chips

    def _paint_role_chips(self, painter: QPainter, drawn: list[DrawnStep], area: QRectF) -> None:
        """The evaluation roles of each step (``B1`` baseline of pair 1, ``S1`` signal ..., ``Sb`` S_bulk step) as small chips placed by `role_chips`; a name on their line gives way."""
        chips = self.role_chips(drawn, area)
        if not chips:
            return
        painter.setFont(self._chip_font())
        edge = QColor(self._text_color)
        edge.setAlpha(170)
        for chip in chips:
            fill = QColor(chip.fill)
            fill.setAlphaF(chip.alpha)
            painter.setPen(QPen(edge, 1.0) if chip.outlined else Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(chip.rect, 3.0, 3.0)
            painter.setPen(QColor(contrast_text_color(chip.fill, chip.alpha, self._background)))
            painter.drawText(chip.rect, int(Qt.AlignmentFlag.AlignCenter), chip.role)
        painter.setBrush(Qt.BrushStyle.NoBrush)
