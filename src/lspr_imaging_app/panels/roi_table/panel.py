"""``RoiTablePanel`` (sketch §7 "ROI Toolbox" front doors, §10).

The ROI/Group table: every ROI with its number, name, position and diameters,
organised under collapsible group headers. It is a thin
renderer over `RoiToolbox` (it holds no ROI or group state; every edit is a
toolbox command, so Ctrl+Z undoes it like any other) and it drives the shared
`SelectionModule`, so selecting rows here selects the same ROIs on the image.

**What the table does**
- Rows: ``#`` (the ROI's place in the list; reordering changes these) with a colour dot. The
  view mode (right-click the column headers) picks what else is shown. **Simple**: the group label. **Geometry**: x, y, the Type pictogram, the area, the shape's size
  (a circle: D_s; a rectangle: W, H, θ) and the rim: **Offset** (from the shape's edge; negative = inside it) and **Thickness**, the same two numbers for a circle, a
  rectangle and a pixel map (a number the ROI does not have is left blank: a reference has no rim). Lengths show in px or µm following the Geometry display unit; the px/µm toggle in the
  toolbar changes that unit (the same setting as the Image ribbon's View tab). A rim the
  ROI takes from the shared default is dimmed.
- Click a header to sort ascending/descending. Sorting only changes the view;
  to *reorder* ROIs (change their numbers) sort by ``#`` ascending first.
- Edit a cell with a double-click or F2. With several ROIs selected, editing
  a position or diameter of one of them sets it on all of them (one undo step).
  Excel-style on the current cell: Ctrl+C copies its value, Ctrl+V pastes it into
  that column of every selected ROI, Ctrl+D copies the topmost selected row's value
  down the selection. In a diameter editor Up/Down step the value by 0.5 px (Shift:
  5 px); the wheel over a number of a selected row (Ctrl+wheel: of any row) steps and applies it.
- A group header selects its members; double-click renames, the chevron
  collapses. Double-click a colour chip to change a ROI's colour (or recolour
  the group).
- Drag ROIs by their rows: between rows of a list to reorder them (the same
  rule as the buttons: sorted by ``#`` ascending), onto a group header to put
  them in that group, onto "Ungrouped" to take them out of their groups.
- Right-click for group / ungroup / colour / shift / reset diameters / move /
  delete. Delete removes the selected ROIs; a selected group header counts as
  all its ROIs. Ungroup dissolves a group and keeps its ROIs.

**Step columns (2026-11-05).** The toolbar's columns button adds one column per experiment step, titled as the Sensorgram's plan bar titles it, with the mean and / or
SD (the pick-up next to it) of every ROI and group in that step: the same numbers as the Sensorgram's lines (``analysis/step_table.py``, kept by
``selection/step_table_module.py``). A group header shows its own numbers (the average line of all its ROIs) in the same columns. Click a step header to sort by it: the
groups by their value, the ROIs inside each group by theirs (display only). Nothing is calculated until the refresh button is pressed (it calculates the rows on screen,
and the fits are kept for the Sensorgram too); when a step, a setting or the scan changes, the numbers stay but are dimmed and the button lights up. The Subtract switch is
the Sensorgram's (one setting). The add button next to it makes comparison columns (S1 - B1, or divided by the noise of B1: the signal step of an evaluation pair against its
baseline step, worked out from the step numbers; the arrow in their header changes or removes them). The export button writes the table as CSV. Design record: ``docs/step_table_2026-11-05.md``.

Bad input (a size below the minimum, a ring with inner >= outer, an empty
group name) is refused by the toolbox before anything changes, and shown here
in the dock's title bar (where the counts normally are, for a few seconds) and the status bar; it is never silently corrected.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from PyQt6.QtCore import QItemSelection, QItemSelectionModel, QMimeData, QModelIndex, QPersistentModelIndex, QPoint, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QColor, QCursor, QIcon, QKeySequence
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QColorDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QStackedWidget,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from lspr_ui import get_active_theme, load_tabler_icon

from ...applog import StageTimer
from ...shortcuts import sequences
from ...selection.step_table_module import StepTableModule
from ...image_tools import GeometryModule
from ...roi import RoiToolbox
from ...roi.display_style import RoiDisplayStyle
from ...roi.scope import RoiEditTarget
from ...selection import SelectionModule
from ...storage.ui_state_keys import (
    ROI_TABLE_COLLAPSED,
    ROI_TABLE_COLUMN_WIDTHS,
    ROI_TABLE_GROUP_ONLY,
    ROI_TABLE_LABEL_ONLY_HIGHLIGHT,
    ROI_TABLE_LINKED,
    ROI_TABLE_SORT,
    ROI_TABLE_VIEW_MODE,
)
from .. import roi_selection_lock
from ..icon_button_style import style_general_icon_button
from ..menu_icons import give_icon, give_persistent_icon
from ..panel_task import PanelTask
from ..ribbon_icon_size import ICON_SIZE
from ..subtitle_column import SubtitleColumn
from ..ui_state import UiStateStore
from ..visibility_gate import HiddenPanelGate
from ..unit_toggle import UnitToggle
from .cell_clipboard import MIME_TYPE, CellBlock, block_from_payload, block_to_payload, block_to_text, names_of, plan_paste
from .delegate import RoiTableDelegate
from .dialogs import ShiftDialog
from .group_color_dialog import open_group_coloring, restore_reference_coloring
from .column_display import ColumnDisplayMenu
from .column_plot_source import ColumnPlotSource
from .freeze import FreezeColumns
from .geometry_icon import dimensions_picture
from .hide_columns import HideColumns
from .ignore_menu import add_ignore_entries
from .view_filter_menu import RoiViewFilterControl
from .model import DropTarget, RoiTreeModel
from .rows import (
    COLUMN_ANGLE,
    COLUMN_COUNT,
    COLUMN_HEIGHT,
    COLUMN_ID,
    COLUMN_NAME,
    COLUMN_RIM_OFFSET,
    COLUMN_SAMPLE,
    COLUMN_WIDTH,
    COLUMN_X,
    COLUMN_Y,
    NUMERIC_COLUMNS,
    PIXELS,
    RIM_COLUMNS,
    SHAPE_FIELDS,
    VIEW_GEOMETRY,
    VIEW_MODE_COLUMNS,
    VIEW_MODES,
    VIEW_SIMPLE,
    LengthUnit,
    RoiRow,
    angle_step_text,
    build_roi_rows,
    cell_number,
    from_display,
    has_cell,
    micrometers,
    movement_scope,
    parse_angle,
    parse_length,
    step_amount_px,
    step_target_index,
    step_text,
)
from . import toolbar_toggles
from .step_controls import StepColumnControls, StepHost
from .step_link import StepLink
from .view import RoiTreeView, suggested_column_widths

logger = logging.getLogger(__name__)

TASK_ID = "roi_table_steps"

_LEGACY_COLUMN_COUNTS = (7, 8, 11)  # saved width lists from before the Position / Shape / Shape vector columns (7), before the rectangle's width / height / angle (8) and before the Area (11)
_REDRAW_COALESCE_MS = 100  # sketch §8
_NOTICE_MS = 8000
_ERROR_NOTICE_MS = 15000
_PASTE_TIP_MS = 4000  # how long the tip at the pointer stays when a paste cannot be done
_UNGROUPED_KEY = "__ungrouped__"
_RENDER_SIZE = ICON_SIZE * 2  # icons are drawn at twice the size and scaled down, as the ribbon does
_STROKE_WIDTH = 2.1


def _group_key(group_id: str | None) -> str:
    return _UNGROUPED_KEY if group_id is None else group_id


def _message(exc: Exception) -> str:
    return str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc)


class RoiTablePanel(QWidget):
    status_message = pyqtSignal(str)
    """A one-line result for the app's status bar (also shown in the dock's title bar for a few seconds)."""
    title_columns_changed = pyqtSignal(object)
    """The status fields of the dock's title bar changed: a tuple of `SubtitleColumn` (ROI count, group count, selected count; or one
    field with a notice). `app_rewrite.py` wires it to `PanelContainer.set_subtitle_columns`, as for the Image panel."""
    group_only_changed = pyqtSignal(bool)
    """The Groups-only view was switched on / off (the dock's title highlights ``Groups`` or ``ROI`` to match)."""

    def __init__(
        self,
        roi_toolbox: RoiToolbox,
        selection: SelectionModule,
        geometry: GeometryModule,
        parent: QWidget | None = None,
        edit_target: RoiEditTarget | None = None,
        display_style: RoiDisplayStyle | None = None,
        step_table: StepTableModule | None = None,
    ) -> None:
        """`step_table`: the owner of the step columns' numbers; without it the table has no step columns and no controls for them."""
        super().__init__(parent)
        self._steps = step_table
        self.task = PanelTask(TASK_ID, "ROI / Groups", self)  # the status bar's task indicator shows a long calculation of the step columns
        # The shared ROI display style: its Sample colour is the colour of a ROI with none of its own, the same
        # object the Image overlay draws with (None: the palette default).
        self._display_style = display_style
        self._toolbox = roi_toolbox
        # Where a geometry edit lands (scope + cube; None = the base geometry, as before the timeline).
        self._edit_target = edit_target
        self._selection = selection
        self._geometry = geometry
        self._collapsed: set[str] = set()
        self._group_only = False  # every group stays collapsed; `_collapsed` (what the user left open) is kept for the way back
        self._syncing = False  # the view and SelectionModule are being brought into line
        self._restoring_view = False
        self._store: UiStateStore | None = None

        self._redraw_timer = QTimer(self)
        self._redraw_timer.setSingleShot(True)
        self._redraw_timer.setInterval(_REDRAW_COALESCE_MS)
        self._redraw_timer.timeout.connect(self._on_refresh_timer)
        self._gate = HiddenPanelGate(on_shown=self._schedule_refresh)  # no rebuilding while the dock is hidden
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(self._show_counts)
        self._columns: tuple[SubtitleColumn, ...] = ()  # what the dock's title bar shows (`title_columns`)

        self._build_ui()
        self._connect()
        self._apply_theme()
        self.refresh_now()

    # -- remembered state ---------------------------------------------------------

    def restore_ui_state(self, store: UiStateStore) -> None:
        """Put the view mode, sort, collapsed groups and column widths back as
        last left, and keep saving them (see `panels/ui_state.py`). Called once
        by the app shell."""
        self._store = store
        restore_reference_coloring(store, self._display_style)
        saved_mode = store.get(ROI_TABLE_VIEW_MODE)
        if saved_mode in VIEW_MODES:
            self._apply_view_mode(str(saved_mode))
        saved_sort = store.get(ROI_TABLE_SORT)
        if (
            isinstance(saved_sort, list) and len(saved_sort) == 2
            and isinstance(saved_sort[0], int) and not isinstance(saved_sort[0], bool)
            and saved_sort[0] in VIEW_MODE_COLUMNS[self._view_mode] and isinstance(saved_sort[1], bool)
        ):
            self._rebuild(lambda: self._model.set_sort(saved_sort[0], saved_sort[1]))
        if store.get(ROI_TABLE_GROUP_ONLY) is True:
            self.set_group_only(True)
        if store.get(ROI_TABLE_LABEL_ONLY_HIGHLIGHT) is True:
            self._tree.set_label_only_highlight(True)
        if store.get(ROI_TABLE_LINKED) is True:
            self._linked_action.setChecked(True)  # (its handler rebuilds the table)
        collapsed = store.get(ROI_TABLE_COLLAPSED)
        if isinstance(collapsed, list) and all(isinstance(item, str) for item in collapsed):
            self._collapsed = set(collapsed)
            self._rebuild(lambda: None, restore_view=True)  # (the open / closed groups are what changed)
        widths = store.get(ROI_TABLE_COLUMN_WIDTHS)
        if (
            isinstance(widths, list) and len(widths) in (*_LEGACY_COLUMN_COUNTS, COLUMN_COUNT)
            and all(isinstance(w, int) and not isinstance(w, bool) and w > 0 for w in widths)
        ):
            suggested = suggested_column_widths(self._tree.fontMetrics())
            floor = suggested[COLUMN_ID]  # a narrower saved ID column clips 3-digit ids
            for column, width in enumerate(widths):  # a list of an older, shorter table leaves the columns it did not have at their default
                if column == COLUMN_NAME and width > 3 * suggested[column]:
                    continue  # a width saved while this column stretched: keep the default
                self._widths[column] = max(width, floor) if column == COLUMN_ID else width
            self._apply_widths()
        self._hide.restore_ui_state(store)
        self._freeze.restore_ui_state(store)
        self._column_display.restore_ui_state(store)
        self._step_controls.restore_ui_state(store)

    # -- construction -----------------------------------------------------------------

    def _build_ui(self) -> None:
        self._model = RoiTreeModel(self)
        self._tree = RoiTreeView(self)
        self._tree.setModel(self._model)
        self._tree.setItemDelegate(RoiTableDelegate(self._tree))
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree.apply_default_column_widths()
        self._widths = suggested_column_widths(self._tree.fontMetrics())  # what each column is set to, also while hidden
        self._view_mode = VIEW_GEOMETRY
        self._tree.set_view_mode(self._view_mode)  # the unit toggle (made below) follows in `_apply_view_mode`

        self._hint = QLabel("No ROIs yet.\nAdd them on the Image panel, or run detection.", self)
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setWordWrap(True)
        self._stack = QStackedWidget(self)
        self._stack.addWidget(self._tree)
        self._stack.addWidget(self._hint)

        self._filter_toggle: QToolButton | None = None  # the Show button (made below, after the buttons `_style_tool_button` also styles)
        self._up_button = self._tool_button("arrow-up", lambda: self._move_selected(-1))
        self._down_button = self._tool_button("arrow-down", lambda: self._move_selected(1))
        self._lock_toggle = self._tool_button("lock-open", lambda: self._selection.set_roi_selection_locked(self._lock_toggle.isChecked()), checkable=True)  # the ROIs tab's lock button: one switch (`SelectionModule`)
        self._lock_toggle.setToolTip(roi_selection_lock.TIP)
        self._view_toggle = self._tool_button("dimensions", self._toggle_view_mode, checkable=True)  # Geometry (on, accent) <-> Simple; the header menu's choice, same setting (painted icon)
        self._sync_view_toggle()
        self._selection.roi_selection_lock_changed.connect(lambda locked: toolbar_toggles.show_lock(self._lock_toggle, self._tree, locked, self._style_tool_button))
        toolbar_toggles.show_lock(self._lock_toggle, self._tree, self._selection.roi_selection_locked(), self._style_tool_button)
        self._filter_toggle = self._tool_button("eye", None, checkable=True)  # Show: which ROI types the table lists and select-all selects (`view_filter_menu.py`)
        self._view_filter = RoiViewFilterControl(self._filter_toggle, self._selection, self._toolbox, self._style_tool_button, self._show_notice)
        self._selection.roi_view_filter_changed.connect(self._schedule_refresh)
        self._group_only_toggle = self._tool_button("list", lambda: self.set_group_only(not self._group_only), checkable=True)  # the right-click menu's "Groups-only view" (same icon, accent while on)
        self.group_only_changed.connect(lambda on: toolbar_toggles.show_group_only(self._group_only_toggle, on, self._style_tool_button))
        self.group_only_changed.connect(lambda on: toolbar_toggles.enable_geometry_controls(self._view_toggle, self._view_actions.values(), on))
        toolbar_toggles.show_group_only(self._group_only_toggle, self._group_only, self._style_tool_button)
        self._view_menu = QMenu(self)  # opened by a right-click on the column headers (`_show_header_menu`)
        self._view_actions: dict[str, QAction] = {}
        action_group = QActionGroup(self)
        action_group.setExclusive(True)
        for mode, text, icon_key in (
            (VIEW_SIMPLE, "Simple view (ID and group label)", "view_simple"),
            (VIEW_GEOMETRY, "Geometry view (label, position, shape, diameters)", "view_geometry"),
        ):
            action = give_persistent_icon(self._view_menu.addAction(text), icon_key)
            action.setCheckable(True)
            action.setChecked(mode == self._view_mode)
            action.triggered.connect(lambda _checked=False, m=mode: self._on_view_mode_chosen(m))
            action_group.addAction(action)
            self._view_actions[mode] = action
        self._view_menu.addSeparator()
        self._linked_action = give_persistent_icon(self._view_menu.addAction("Linked view (each sample with its references)"), "linked_view")
        self._linked_action.setCheckable(True)
        self._linked_action.setToolTip(
            "Arrange the table by links instead of groups: each sample that has linked references heads a section holding its own row and its references' rows; "
            "samples without links and unused references are under \"Not linked\". Read-only (nothing is dragged or reordered here); groups come back when it is off."
        )
        self._linked_action.toggled.connect(self._on_linked_toggled)
        self._view_menu.setToolTipsVisible(True)
        self._view_actions[VIEW_GEOMETRY].setToolTip("x, y, shape and the diameters. D = outer, d = inner diameter; s = sample, r = reference.")
        self._view_actions[VIEW_SIMPLE].setToolTip("Only the ID and the group labels.")
        self._hide = HideColumns(self, self._tree, self._view_menu, self._show_notice, lambda: self._store, self._on_column_hidden)  # after the view choice: Hide / Show hidden columns
        self._freeze = FreezeColumns(self, self._tree, self._view_menu, self._show_notice, lambda: self._store)  # then: Freeze / Unfreeze columns
        self._column_display = ColumnDisplayMenu(self, self._tree, self._model, self._view_menu, lambda: self._store, self._on_column_display_changed)  # then: Display (decimals, notation)
        self._tree.header().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._unit_toggle = UnitToggle(self._geometry, self)  # px <-> µm for x, y and the diameters
        toolbar_toggles.enable_geometry_controls(self._view_toggle, self._view_actions.values(), self._group_only)

        # The step columns' controls (after a separator in the toolbar): `step_controls.py`.
        self._step_controls = StepColumnControls(
            self, self._steps, self._model, self._tree,
            StepHost(
                rebuild=self._rebuild, group_only=lambda: self._group_only, deferred=self._gate.defer, notice=self._show_notice, store=lambda: self._store,
                sort_by=self._on_header_clicked,
            ),
        )
        self.export_button = self._step_controls.export_button  # the app gives it the folder to save in, like the plots' buttons
        self.column_plot_source = ColumnPlotSource(self, self._model, self._tree, self._gate, self._step_controls, self.refresh_now)  # what the column plot reads, and its button
        self._step_controls.add_menu_entries(self._view_menu)  # after the freeze entries: "Fit step columns to content"


        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(6, 4, 6, 4)
        toolbar.setSpacing(2)
        # (2026-11-26, maintainer: no Group / Ungroup, colour or Delete buttons here: they are in the right-click menu and on their keys)
        for button in (self._up_button, self._down_button, self._lock_toggle, self._filter_toggle):
            toolbar.addWidget(button)
        toolbar.addSpacing(8)
        toolbar.addWidget(self._view_toggle)
        toolbar.addWidget(self._group_only_toggle)
        self._step_controls.add_to_toolbar(toolbar)
        toolbar.addWidget(self.column_plot_source.button)
        toolbar.addStretch(1)
        toolbar.addWidget(self._unit_toggle)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(toolbar)
        layout.addWidget(self._stack, 1)  # no row under the table: the counts and notices are in the dock's title bar (`title_columns`)

    def _tool_button(self, icon_name: str, handler: Callable[[], None] | None, *, checkable: bool = False) -> QToolButton:
        button = QToolButton(self)
        button.setProperty("icon_name", icon_name)
        button.setCheckable(checkable)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        style_general_icon_button(button)
        if handler is not None:
            button.clicked.connect(lambda _checked=False: handler())
        return button

    def _connect(self) -> None:
        self._toolbox.geometry_changed.connect(self._schedule_refresh)
        self._toolbox.links_changed.connect(self._schedule_refresh)  # "R7", the link tooltips and the Linked view follow a link or an unlink
        self._toolbox.cosmetic_changed.connect(self._schedule_refresh)
        self._geometry.display_changed.connect(self._schedule_refresh)  # display unit, calibration
        if self._display_style is not None:
            self._display_style.changed.connect(self._schedule_refresh)  # the dots' colours (`RoiDisplayStyle.color_rule`)
        self._selection.cube_changed.connect(self._on_cube_changed)  # the geometry shown is the one valid on this cube
        self._selection.roi_selection_changed.connect(self._on_selection_changed_elsewhere)
        self._model.cell_edited.connect(self._on_cell_edited)
        self._model.roi_dropped.connect(self._on_roi_dropped)
        self._tree.selectionModel().selectionChanged.connect(self._on_view_selection_changed)
        self._tree.expanded.connect(lambda index: self._on_expansion_changed(index, True))
        self._tree.collapsed.connect(lambda index: self._on_expansion_changed(index, False))
        self._tree.header().sort_requested.connect(self._on_header_clicked)  # (the left end of a header sorts; the rest selects the column: `view.py`)
        self.step_link = StepLink(self, self._tree, lambda: self._gate.visible)  # the step columns' selection and the Sensorgram's plan bar's are one (`step_link.py`)
        self._tree.header().sectionResized.connect(self._on_section_resized)
        self._tree.header().customContextMenuRequested.connect(self._show_header_menu)
        self._tree.delete_requested.connect(self._delete_selected)
        self._tree.move_requested.connect(self._move_selected)
        self._tree.copy_requested.connect(self._copy_cell)
        self._tree.paste_requested.connect(self._paste_cells)
        self._tree.fill_down_requested.connect(self._fill_down)
        QApplication.clipboard().dataChanged.connect(self._on_clipboard_changed)  # the ants end when something else is copied
        self._tree.step_requested.connect(self._step_cell)
        self._tree.chip_double_clicked.connect(self._on_chip_double_clicked)
        self._tree.customContextMenuRequested.connect(self._show_context_menu)
        if self._steps is not None:  # a long calculation of the step columns shows in the status bar (the controls watch the rest)
            self._steps.started.connect(self.task.begin)
            self._steps.progress.connect(self.task.update)
            self._steps.finished.connect(self.task.end)

    def set_step_tint_alpha(self, alpha: float) -> None:
        """How strongly the step columns are coloured: the opacity of the Sensorgram plan bar's fill (0 - 1; 0 = not coloured), told by the app whenever the bar's opacity changes.
        Only a repaint: the colours are read from the model when painting."""
        self._model.set_step_tint_alpha(alpha)
        self._tree.viewport().update()
        self._tree.header().viewport().update()

    # -- theme ----------------------------------------------------------------------------

    def refresh_theme(self) -> None:
        """Called when the user switches theme (the app shell's theme menu)."""
        self._apply_theme()

    def _apply_theme(self) -> None:
        theme = get_active_theme()
        self._tree.setStyleSheet(
            f"QTreeView {{ background: {theme.toolbar_bg}; border: none; outline: none; }}"  # toolbar_bg = the panels' darker interior (window_bg is the lighter gap shade in LSPRi)
            f"QHeaderView::section {{ background: {theme.toolbar_bg}; color: {theme.text_muted}; border: none; "
            f"border-bottom: 1px solid {theme.toolbar_border}; padding: 4px 6px; font-weight: 600; }}"
            # Slim, round scroll bars for this table only (the app theme's are 14 px with a 10 px handle): an 8 px bar with a 6 px handle whose ends are fully round (radius 3).
            f"QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 1px 2px 1px; }}"
            f"QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 1px 2px 1px 2px; }}"
            f"QScrollBar::handle:vertical {{ background: {theme.control_border}; min-height: 24px; border-radius: 3px; }}"
            f"QScrollBar::handle:horizontal {{ background: {theme.control_border}; min-width: 24px; border-radius: 3px; }}"
            f"QScrollBar::handle:hover {{ background: {theme.control_border_hover}; }}"
            f"QScrollBar::handle:pressed {{ background: {theme.control_border_pressed}; }}"
            "QScrollBar::add-line, QScrollBar::sub-line { width: 0px; height: 0px; background: transparent; border: none; }"  # no arrow buttons
            "QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }"
        )
        self._hint.setStyleSheet(f"color: {theme.text_dim}; background: {theme.toolbar_bg}; padding: 24px;")
        for button in self.findChildren(QToolButton):
            name = button.property("icon_name")
            if name:  # the unit toggle is not one of these: it styles itself (`UnitToggle.refresh_theme`)
                self._style_tool_button(button, str(name))
        self._unit_toggle.refresh_theme()
        self._step_controls.refresh_theme()
        self._show_counts()
        self._tree.viewport().update()

    def _style_tool_button(self, button: QToolButton, icon_name: str) -> None:
        """The Image ribbon's icon-button look: its stylesheet (`padding: 0`
        matters: without it the app-wide style shrinks the icon to a few
        pixels), its sizes, its icon rendering. A toggle that is on is drawn in
        the accent colour, as the ribbon's toggles are."""
        theme = get_active_theme()
        style_general_icon_button(button)
        on = button.isCheckable() and button.isChecked()
        if button is self._lock_toggle:  # an open padlock while the selection is free, a closed one in the accent colour while locked (as on the ROIs tab)
            icon_name = "lock" if on else "lock-open"
        if button is self._filter_toggle:  # an open eye while every ROI is shown, a crossed one in the accent colour while some type is hidden
            icon_name = "eye-off" if on else "eye"
        if button is self._view_toggle:  # the dimension lines of a technical drawing (a painted picture, `geometry_icon.py`), in the accent colour while the Geometry view is on
            button.setIcon(QIcon(dimensions_picture()(theme.accent_blue if on else theme.text_secondary)))
            return
        button.setIcon(
            load_tabler_icon(
                icon_name, color=theme.accent_blue if on else theme.text_secondary, size=_RENDER_SIZE, stroke_width=_STROKE_WIDTH
            )
        )

    # -- refresh --------------------------------------------------------------------------

    def _schedule_refresh(self, *_args: object, follow: bool = False) -> None:
        """Rebuild ~100 ms later. Edits restart the timer, so a burst (arrow-key nudges) ends in one rebuild. A cube step
        (`follow=True`) never restarts a running timer (2026-12-17): Play steps faster than 100 ms, and a restarted timer
        never ran out, so a table with per-cube ROI positions stood still until Play stopped."""
        self.column_plot_source.mark_stale()
        if self._gate.defer():
            return
        if follow and self._redraw_timer.isActive():
            return
        self._redraw_timer.start()

    def _on_refresh_timer(self) -> None:
        if self._gate.defer():  # the timer was already running when the dock was hidden
            return
        self.refresh_now()

    def set_panel_visible(self, visible: bool) -> None:
        """Connected to the dock's `visibilityChanged`: hidden = no table rebuilds; one catch-up when shown again."""
        self._gate.set_visible(visible)

    def set_edit_running(self, running: bool) -> None:
        """Connected to the Image panel's `roi_edit_running`: while a ROI is being dragged there is no table rebuild (it ran when the mouse paused, ~0.5 s of the GUI
        thread on a large dataset, and the next move waited behind it); one catch-up when the drag ends."""
        self._gate.set_held(running)

    def _on_cube_changed(self, *_args: object) -> None:
        # Only a ROI with a per-cube timeline looks different on another cube. Without one the rows are the
        # same for every cube, and rebuilding all of them on each cube change cost ~12 % of the GUI thread
        # while the slideshow stepped through cubes (measured 2026-10-14, 160 ROIs).
        if self._toolbox.has_timeline():
            self._schedule_refresh(follow=True)

    def refresh_now(self) -> None:
        """Rebuild the table from the toolbox now (normally done ~100 ms after
        the last change, so a burst of edits rebuilds once)."""
        self._redraw_timer.stop()
        self._step_controls.apply_pending_columns()  # steps that changed while the table waited (before the rows, which then reuse the decimals it worked out)
        self._selection.trim_hidden_from_selection()  # an edit may have given a selected ROI a hidden type (a rim added while "without rim" is off): it must not stay selected unseen
        hidden_ids = self._view_filter.hidden_ids()
        self._rebuild(
            lambda: self._model.set_content(
                self._toolbox.rois_at(self._selection.current_cube()),
                self._toolbox.groups(),
                self._toolbox.detection_settings(),
                self._unit(),
                None if self._display_style is None else self._display_style.color_rule(),
                hidden_ids,
            )
        )
        self._view_filter.refresh_button()  # the count of hidden ROIs in its tool tip follows the ROIs
        self.column_plot_source.mark_fresh()

    def _edit_kwargs(self) -> dict:
        return {} if self._edit_target is None else self._edit_target.kwargs()

    def _unit(self) -> LengthUnit:
        if self._geometry.settings().display_units == "um" and self._geometry.can_display_micrometers():
            return micrometers(self._geometry.microns_per_pixel_scalar())
        return PIXELS

    def _expand_all(self) -> None:
        """Open every group and lay the rows out. Qt asks the columns from the first one on screen to the last for each row's height (44 000 asks with 241 step columns at the left
        edge, ~1 s), so the model answers for one of them only (`RoiTreeModel.layout_pass`). Safety net: should the row heights still come out 0 (the one column named was not one
        Qt asks) the table would be blank, so it is laid out again with every column answering, slow but right, and a WARNING says so."""
        header = self._tree.header()
        first_shown = header.logicalIndex(max(header.visualIndexAt(0), 0))
        with self._model.layout_pass(first_shown):
            self._tree.expandAll()
        rows = self._model.rowCount()
        if rows and self._tree.visualRect(self._model.index(0, 0)).height() <= 0:
            logger.warning("roi_table.layout_pass_failed first_shown_column=%d: laying the rows out again with every column", first_shown)
            self._tree.expandAll()

    def _rebuild(self, change: Callable[[], None], *, reveal: bool = True, restore_view: bool = False) -> None:
        """Apply ``change`` to the model, then put back what a model reset
        throws away: group expansion, scroll position, selection. With
        ``reveal`` the selected ROIs' groups are expanded so they show; without
        it (a re-sort) a collapsed group stays collapsed. When the model reports that it only updated its cells in place (`RoiTreeModel.take_reset_flag`: the same rows in the
        same groups) the view kept all of that and none of it is put back, unless ``restore_view`` says the thing that changed *is* the view state (which groups are open)."""
        stages = StageTimer()  # one `roi_table.rebuild` record at the end says where a slow rebuild spent its time (DEBUG; the file log has it whatever the console shows)
        bar = self._tree.verticalScrollBar()
        scroll = bar.value()
        change()
        stages.mark("model")  # (the model's own stages are in the record too: `RoiTreeModel.last_rebuild_ms`)
        reset = self._model.take_reset_flag() or restore_view  # False: the same rows in the same groups, only their cells changed: the view kept everything (open groups, selection, scroll, an open editor)
        if reset:
            self._restoring_view = True
            try:
                self._expand_all()
                for header in self._model.group_headers():
                    self._tree.setFirstColumnSpanned(header.row(), QModelIndex(), True)
                    if self._group_only or self._group_key_of(header) in self._collapsed:
                        self._tree.collapse(header)
            finally:
                self._restoring_view = False
        stages.mark("view")
        self._stack.setCurrentIndex(0 if self._model.rows() else 1)
        column, descending = self._model.sort_state()
        self._tree.header().setSortIndicator(
            column, Qt.SortOrder.DescendingOrder if descending else Qt.SortOrder.AscendingOrder
        )
        if reset:
            bar.setValue(scroll)
        ids = self._selection.selected_roi_ids()
        self._model.set_selected_ids(ids)
        keep_groups, self._reselect_groups = self._reselect_groups, None
        if keep_groups:
            self._select_group_headers(keep_groups)  # after moving groups: keep the headers selected, nothing expands
        elif reset:
            self._apply_selection_to_view(ids, reveal=reveal)
        elif self._view_selected_ids() != set(ids):
            self._apply_selection_to_view(ids, reveal=False)  # (no scrolling after a value changed: nothing moved)
        stages.mark("select")
        self._update_toolbar_state()
        self._show_counts()
        stages.mark("toolbar")
        self._tree.refresh_column_visibility()  # new step columns come visible: the ones the user hid are hidden again
        stages.mark("columns")
        self._step_controls.fit_if_auto()  # the content may have changed (rows, numbers that came while the panel was hidden): the step columns follow it
        stages.mark("fit")
        # The rows on screen may be other rows now (at launch the ROIs and groups arrive after the saved "step columns on" was restored, ~100 ms after the step module
        # last spoke): does every one of them have numbers? Without this the refresh button kept the answer it gave for the blank table ("up to date").
        self._step_controls.schedule_state()
        stages.emit(
            logger, "roi_table.rebuild", rows=len(self._model.rows()), step_columns=len(self._model.step_columns()), reset=reset, extra={f"model_{k}": v for k, v in self._model.last_rebuild_ms().items()}
        )

    # -- selection ------------------------------------------------------------------------

    def _view_selection(self) -> tuple[list[int], list[QModelIndex]]:
        """``(ROI ids selected as rows, group headers selected)``.

        Read from the selection's ranges, not from `QItemSelectionModel.selectedRows`: that asks the model for the flags of every cell of every selected row (1,900 Python calls
        to select 160 ROIs, 70 ms; this is 1 ms). The view selects whole rows, so a row is selected when a range holds its first column."""
        rois: list[int] = []
        headers: list[QModelIndex] = []
        model = self._model
        for selected in self._tree.selectionModel().selection():
            if selected.left() > 0 or selected.right() < 0:
                continue  # the first column is not in this range
            parent = selected.parent()
            for row in range(selected.top(), selected.bottom() + 1):
                index = model.index(row, 0, parent)
                if model.is_group(index):
                    headers.append(index)
                else:
                    roi_id = model.roi_id(index)
                    if roi_id is not None:
                        rois.append(roi_id)
        return rois, headers

    def _view_selected_ids(self) -> set[int]:
        """The ROIs the view shows as selected: the selected rows and every member of a selected group header."""
        rois, headers = self._view_selection()
        ids = set(rois)
        for header in headers:
            ids.update(self._model.member_ids(header))
        return ids

    _reselect_groups: list[str] | None = None
    """Set by a group move: the next rebuild re-selects these headers instead of their members."""

    def _select_group_headers(self, group_ids: list[str]) -> None:
        selection = QItemSelection()
        for group_id in group_ids:
            index = self._model.group_index(group_id)
            if index.isValid():
                selection.select(index, index)
        self._syncing = True
        try:
            self._tree.selectionModel().select(
                selection, QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
            )
        finally:
            self._syncing = False

    def _selected_group_ids(self) -> list[str]:
        """Real groups whose header is selected ("Ungrouped" is no group), in the groups' display order."""
        return self._group_ids_of(self._view_selection()[1])

    def _group_ids_of(self, headers: list[QModelIndex]) -> list[str]:
        """The real groups among the selected group ``headers``, in the groups' display order."""
        picked = {self._model.group_id(header) for header in headers}
        return [group.group_id for group in self._toolbox.groups() if group.group_id in picked]

    def _on_view_selection_changed(self, *_args: object) -> None:
        if self._syncing:
            return
        rois, headers = self._view_selection()
        ids = set(rois)
        for header in headers:
            ids.update(self._model.member_ids(header))
        self._syncing = True
        try:
            self._selection.set_roi_selection(ids)
        finally:
            self._syncing = False
        shown = self._selection.selected_roi_ids()
        self._model.set_selected_ids(shown)
        self._tree.restrict_cell_range(shown)  # picked cells stay only on rows that are still selected
        if self._selection.roi_selection_locked() and set(shown) != ids:
            # A locked selection does not follow a click: the module refused (and said so); put the view back on the locked rows.
            self._apply_selection_to_view(shown, reveal=False)
            self._update_toolbar_state()
        else:
            self._update_toolbar_state((rois, headers))  # the view's selection is what it was a moment ago: not read again
        self._show_counts()

    def _on_selection_changed_elsewhere(self, ids: object) -> None:
        """The shared selection changed (a click on the image, a delete that
        renumbered...). When the change came from this table the view already
        shows it."""
        self._model.set_selected_ids(ids)  # type: ignore[arg-type]
        self._tree.restrict_cell_range(ids)  # type: ignore[arg-type]
        if not self._syncing:
            self._apply_selection_to_view(ids, reveal=True)  # type: ignore[arg-type]
        self._update_toolbar_state()
        self._show_counts()

    def _apply_selection_to_view(self, roi_ids: object, *, reveal: bool) -> None:
        indexes = self._model.roi_indexes(roi_ids)  # type: ignore[arg-type]
        selection = QItemSelection()
        for first, last in self._model.roi_index_runs(roi_ids):  # type: ignore[arg-type]
            selection.select(first, last)  # (a run of rows is one range for Qt: see `roi_index_runs`)
        self._syncing = True
        try:
            self._tree.selectionModel().select(
                selection,
                QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
            )
        finally:
            self._syncing = False
        if reveal and indexes:
            first = min(indexes, key=lambda index: self._model.roi_id(index) or 0)
            if self._group_only:  # scrolling to a row inside a collapsed group would open it: show its header instead
                parent = self._model.parent(first)
                self._tree.scrollTo(parent if parent.isValid() else first, QAbstractItemView.ScrollHint.EnsureVisible)
                return
            if self._model.parent(first).isValid() and not self._tree.isExpanded(self._model.parent(first)):
                self._tree.expand(self._model.parent(first))
            self._tree.scrollTo(first, QAbstractItemView.ScrollHint.EnsureVisible)

    def _selected_ids(self) -> list[int]:
        return sorted(self._selection.selected_roi_ids())

    # -- expansion, sorting, widths, flat/grouped ------------------------------------------

    def _on_expansion_changed(self, index: QModelIndex, expanded: bool) -> None:
        if not self._restoring_view:
            self._step_controls.schedule_state()  # the rows on screen changed: do they all have numbers?
        if self._restoring_view or not self._model.is_group(index):
            return
        if self._group_only:  # the lock: a group that gets opened (chevron, arrow key, double click) is closed again
            if expanded:
                header = QPersistentModelIndex(index)
                QTimer.singleShot(0, lambda: self._tree.collapse(QModelIndex(header)) if header.isValid() else None)
            return
        key = self._group_key_of(index)
        (self._collapsed.discard if expanded else self._collapsed.add)(key)
        if self._store is not None:
            self._store.set(ROI_TABLE_COLLAPSED, sorted(self._collapsed))

    def group_only(self) -> bool:
        return self._group_only

    def set_group_only(self, on: bool) -> None:
        """Switch the Groups-only view: on, every group collapses (the ones the user had open are remembered); off, they open as they were."""
        if on == self._group_only:
            return
        self._group_only = on
        self._show_view_columns()
        self._tree.setAutoExpandDelay(-1 if on else 500)  # no opening a group by hovering a drag over it
        self._rebuild(lambda: None, reveal=not on, restore_view=True)  # (the open / closed groups are what changed)
        if self._store is not None:
            self._store.set(ROI_TABLE_GROUP_ONLY, on)
        self.group_only_changed.emit(on)

    def _on_header_clicked(self, column: int) -> None:
        current, descending = self._model.sort_state()
        new = (column, not descending) if column == current else (column, False)
        self._rebuild(lambda: self._model.set_sort(*new), reveal=False)  # sorting must not expand collapsed groups
        if self._store is not None and new[0] < COLUMN_COUNT:  # a step column is not remembered: its numbers are not either (they are calculated on request)
            self._store.set(ROI_TABLE_SORT, [new[0], new[1]])

    def _on_section_resized(self, column: int, _old: int, new: int) -> None:
        if column >= COLUMN_COUNT:  # the step columns share one width, or each fits its content
            if not self._tree.header().in_double_click():  # (a double-click on an edge makes Qt fit that one column; the controls then fit them all: not a drag)
                self._step_controls.section_resized(new)
            return
        if new > 0 and not self._tree.isColumnHidden(column):
            self._widths[column] = new
        if self._store is not None:
            self._store.set(ROI_TABLE_COLUMN_WIDTHS, list(self._widths))

    def _apply_widths(self) -> None:
        for column, width in enumerate(self._widths):
            self._tree.set_fixed_column_width(column, width)

    def _show_header_menu(self, pos: QPoint) -> None:
        """Right-click on the column headers: choose the table view, hide or show columns, freeze or unfreeze columns, fit the step columns."""
        header = self._tree.header()
        section = header.section_at(pos.x())
        self._hide.prepare(section)
        self._freeze.prepare(section)
        self._column_display.prepare(section)
        self._step_controls.prepare_menu()
        self._view_menu.exec(header.mapToGlobal(pos))

    def _on_column_display_changed(self, column: int) -> None:
        """A column's decimals or notation changed: the step columns that fit their content follow the new text."""
        if column >= COLUMN_COUNT:
            self._step_controls.fit_if_auto()

    def _on_column_hidden(self, column: int) -> None:
        """A column was hidden: a table sorted by it goes back to the ``#`` order (a sort the user can no longer see is a puzzle), as when a view mode hides it."""
        if column != COLUMN_ID and self._model.sort_state()[0] == column:  # (the # order is the default one: hiding #/ROIs leaves it as it is)
            self._rebuild(lambda: self._model.set_sort(COLUMN_ID, False), reveal=False)
            if self._store is not None:
                self._store.set(ROI_TABLE_SORT, [COLUMN_ID, False])

    def _group_key_of(self, header: QModelIndex) -> str:
        """What the remembered collapsed set holds for a header: a group's id, "Ungrouped"'s key, or a Linked header's own key."""
        return self._model.collapse_key(header) or _group_key(self._model.group_id(header))

    def _on_linked_toggled(self, on: bool) -> None:
        self._rebuild(lambda: self._model.set_linked_view(bool(on)), reveal=False)
        if self._store is not None:
            self._store.set(ROI_TABLE_LINKED, bool(on))

    def _on_view_mode_chosen(self, mode: str) -> None:
        self._apply_view_mode(mode)
        if self._store is not None:
            self._store.set(ROI_TABLE_VIEW_MODE, mode)

    def _sync_view_toggle(self) -> None:
        """Make the toolbar button show the current view mode: checked and in the accent colour = Geometry. `setChecked` does not click it."""
        geometry = self._view_mode == VIEW_GEOMETRY
        self._view_toggle.setChecked(geometry)
        self._view_toggle.setToolTip(
            "Geometry view: x, y, shape and sizes are shown. Click for the simple view (ID and label only)."
            if geometry else "Simple view: ID and label only. Click for the geometry view (x, y, shape, sizes)."
        )
        self._style_tool_button(self._view_toggle, "dimensions")

    def _toggle_view_mode(self) -> None:
        """The toolbar's Geometry / Simple button (checked = Geometry): the same choice as the header menu's."""
        mode = VIEW_GEOMETRY if self._view_toggle.isChecked() else VIEW_SIMPLE
        self._on_view_mode_chosen(mode)

    def _show_view_columns(self) -> None:
        """Put the columns on screen: the chosen view mode's, but the Simple ones while the Groups-only view is on (no ROI rows, so geometry columns would be empty and, with the
        Geometry / Simple switch greyed, could not be turned off). `_view_mode` keeps the user's choice; leaving Groups-only brings its columns back."""
        shown = VIEW_SIMPLE if self._group_only else self._view_mode
        self._tree.set_view_mode(shown)
        self._apply_widths()  # a column hidden at start-up never got its saved width
        self._unit_toggle.setVisible(shown == VIEW_GEOMETRY)  # the unit only matters for the geometry columns

    def _apply_view_mode(self, mode: str) -> None:
        """Show the columns of ``mode``. A sort by a column the new mode hides goes back to the ``#`` order."""
        self._view_mode = mode
        self._show_view_columns()
        self._view_actions[mode].setChecked(True)
        self._sync_view_toggle()  # (the button follows a choice made in the menu or restored at start-up)
        if self._model.sort_state()[0] not in VIEW_MODE_COLUMNS[mode] and not self._model.sorts_by_step():
            self._rebuild(lambda: self._model.set_sort(COLUMN_ID, False), reveal=False)
            if self._store is not None:
                self._store.set(ROI_TABLE_SORT, [COLUMN_ID, False])

    # -- notices ---------------------------------------------------------------------------

    def title_columns(self) -> tuple[SubtitleColumn, ...]:
        """The status fields the dock's title bar shows now (to seed a dock that connected after the panel was built)."""
        return self._columns

    def status_text(self) -> str:
        """The same fields as one line: "5 ROIs  ·  2 groups  ·  2 selected", or the notice that is showing."""
        return "  ·  ".join(column.text for column in self._columns if column.text)

    def _set_columns(self, columns: tuple[SubtitleColumn, ...]) -> None:
        if columns != self._columns:
            self._columns = columns
            self.title_columns_changed.emit(columns)

    def _show_notice(self, text: str, *, error: bool = False) -> None:
        """A refusal or a hint takes the place of the counts in the title bar for a while (red for an error; the full text is its
        tool tip, and the status bar gets it too)."""
        theme = get_active_theme()
        self._set_columns((SubtitleColumn(text, color=theme.accent_red if error else theme.text_secondary, tooltip=text),))
        self._notice_timer.start(_ERROR_NOTICE_MS if error else _NOTICE_MS)
        self.status_message.emit(text)

    def _show_counts(self) -> None:
        """The counts in the title bar, in fixed places (a group count that appears never shifts the others)."""
        self._notice_timer.stop()
        total = len(self._model.rows())
        chosen = len(self._selection.selected_roi_ids())
        group_count = len(self._toolbox.groups())
        self._set_columns(
            (
                SubtitleColumn("No ROIs" if total == 0 else f"{total} ROI{'' if total == 1 else 's'}", widest="9999 ROIs"),
                SubtitleColumn(f"{group_count} group{'' if group_count == 1 else 's'}" if group_count else "", widest="999 groups"),
                SubtitleColumn(f"{chosen} selected" if chosen else ""),  # no width: takes the rest, so it is the field that gives way
            )
        )

    def _guarded(self, action: str, command: Callable[[], None]) -> bool:
        """Run a toolbox command; show a refusal (bad value, stale id) in the
        title bar instead of letting it vanish. Returns whether it ran."""
        try:
            command()
        except (ValueError, KeyError) as exc:
            self._show_notice(f"{action}: {_message(exc)}", error=True)
            return False
        return True

    def cancel(self) -> None:
        """The task indicator's Cancel: stop the calculation of the step columns (what was fitted is kept)."""
        self._step_controls.cancel()

    def calculate_at_startup(self) -> None:
        """Called once when the app has finished loading after launch: the step columns' rows on screen are calculated (`StepColumnControls.calculate_at_startup`)."""
        if self._redraw_timer.isActive() and not self._gate.defer():
            self.refresh_now()  # a change of the rows is still waiting for its rebuild: ask about the rows as they are now
        self._step_controls.calculate_at_startup()

    # -- toolbar state ----------------------------------------------------------------------

    def _update_toolbar_state(self, view_selection: tuple[list[int], list[QModelIndex]] | None = None) -> None:
        """Enable and explain the toolbar buttons for the selection. ``view_selection``: what `_view_selection` says, when the caller has it already (it is the costly part)."""
        ids = self._selected_ids()
        _rois, headers = view_selection if view_selection is not None else self._view_selection()
        rows = self._model.rows()
        scope = movement_scope(ids, rows, grouped=self._model.is_grouped_view()) if ids else None
        sorted_by_number = self._model.sort_state() == (COLUMN_ID, False)
        movable = scope is not None and sorted_by_number
        selected_groups = self._group_ids_of(headers)
        group_ids = selected_groups if not _rois else []
        moving_groups = bool(group_ids) and self._model.is_grouped_view()

        for button, word, step in ((self._up_button, "up", -1), (self._down_button, "down", 1)):
            if moving_groups:
                button.setEnabled(True)
                noun = "group" if len(group_ids) == 1 else "groups"
                button.setToolTip(f"Move the selected {noun} {word} one place (Alt+{'Up' if step < 0 else 'Down'}).")
                continue
            button.setEnabled(movable)
            if not sorted_by_number:
                button.setToolTip("Sort by # (ascending) to reorder ROIs.")
            elif ids and scope is None:
                button.setToolTip("Select ROIs from a single group to reorder them.")
            else:
                button.setToolTip(f"Move the selected ROIs {word} one place (Alt+{'Up' if step < 0 else 'Down'}).")

    # -- editing a cell -----------------------------------------------------------------------

    def _edit_targets(self, roi_id: int) -> list[int]:
        """The ROI edited, or, if it is part of a multi-ROI selection, the
        whole selection (so one edit sets a diameter on all of them)."""
        selected = self._selected_ids()
        return selected if roi_id in selected and len(selected) > 1 else [roi_id]

    def _on_cell_edited(self, kind: str, key: object, column: int, text: str) -> None:
        if kind == "group":
            self._guarded("Rename group", lambda: self._toolbox.rename_group(str(key), text))
            return
        roi_id = int(key)  # type: ignore[arg-type]
        if column == COLUMN_NAME:
            self._guarded("Rename ROI", lambda: self._toolbox.set_roi_label(roi_id, text))
            return
        self._set_numeric_cells(self._edit_targets(roi_id), column, text)

    def _set_numeric_cells(self, targets: list[int], column: int, text: str) -> None:
        """Set one x / y / size / angle column to ``text`` (a length in the display unit, an angle in degrees) on every
        ROI in ``targets``: the one path for an edit, a paste, a fill down and a step."""
        unit = self._model.unit()
        try:
            value = parse_angle(text) if column == COLUMN_ANGLE else parse_length(text, unit)
        except ValueError as exc:
            self._show_notice(str(exc), error=True)
            return
        noun = f"{len(targets)} ROIs" if len(targets) > 1 else f"ROI {targets[0]}"
        if column in (COLUMN_X, COLUMN_Y):
            axis = "x" if column == COLUMN_X else "y"
            if self._guarded(f"Set {axis}", lambda: self._toolbox.place_rois(targets, **{axis: value}, **self._edit_kwargs())) and len(targets) > 1:
                self._show_notice(f"Set {axis} of {noun} to {text.strip()} {unit.label}.")
            return
        rectangle_field = {COLUMN_WIDTH: "width_px", COLUMN_HEIGHT: "height_px", COLUMN_ANGLE: "angle_deg"}.get(column)
        if column in RIM_COLUMNS:
            self._set_rim_cells(targets, column, value, text)
            return
        field = "sample_diameter_px" if column == COLUMN_SAMPLE else None
        if field is None and rectangle_field is None:
            return
        shapes = {row.roi_id: row.shape for row in self._model.rows()}
        targets = [i for i in targets if column in SHAPE_FIELDS.get(shapes.get(i, ""), ())]  # a mask has no diameter, a circle no width
        if rectangle_field is not None:
            if not targets:
                self._show_notice("These ROIs are not rectangles: only a rectangle has a width, a height and an angle.")
                return
            word = {COLUMN_WIDTH: "width", COLUMN_HEIGHT: "height", COLUMN_ANGLE: "angle"}[column]
            if self._guarded(f"Set {word}", lambda: self._toolbox.resize_rectangles(targets, **{rectangle_field: value}, **self._edit_kwargs())) and len(targets) > 1:
                self._show_notice(f"Set the {word} of {len(targets)} rectangles.")
            return
        if not targets:
            self._show_notice("These ROIs have no diameter: only a circle has one.")
            return
        if self._guarded("Set diameter", lambda: self._toolbox.resize_rois(targets, **{field: value}, **self._edit_kwargs())) and len(targets) > 1:
            self._show_notice(f"Set the diameter of {noun}.")

    def _set_rim_cells(self, targets: list[int], column: int, value: float, text: str) -> None:
        """Set the rim's offset or thickness (px, already parsed) of the ROIs in ``targets`` that have a rim: the same for a circle, a rectangle and a pixel map."""
        rows = {row.roi_id: row for row in self._model.rows()}
        targets = [i for i in targets if i in rows and has_cell(rows[i], column)]  # a reference has no rim, nor has a ROI whose rim is switched off
        if not targets:
            self._show_notice("These ROIs have no rim to set (a reference has none; Add rim gives a ROI one).")
            return
        word, keyword = ("offset", "offset_px") if column == COLUMN_RIM_OFFSET else ("thickness", "thickness_px")
        if self._guarded(f"Set rim {word}", lambda: self._toolbox.set_rim(targets, **{keyword: value}, **self._edit_kwargs())) and len(targets) > 1:
            self._show_notice(f"Set the rim {word} of {len(targets)} ROIs to {text.strip()} {self._model.unit().label}.")

    # -- Excel-style copy / paste / fill down / step (on the current cell) ---------------------

    def _current_roi_cell(self) -> tuple[QModelIndex, int] | None:
        index = self._tree.currentIndex()
        roi_id = self._model.roi_id(index) if index.isValid() else None
        return None if roi_id is None else (index, roi_id)

    def _live_rows(self) -> dict[int, RoiRow]:
        """Every ROI's row made from the toolbox as it is now (the table shows a change after a short pause; a copy and a paste must go by what is stored)."""
        rows = build_roi_rows(self._toolbox.rois_at(self._selection.current_cube()), self._toolbox.groups(), self._toolbox.detection_settings())
        return {row.roi_id: row for row in rows}

    def _copy_cell(self) -> None:
        """Copy the picked cells (`RoiTreeView.cell_range`), or with none picked the current cell. The copy goes to the clipboard as the numbers (for this table: pixels and
        degrees, so a change of unit in between does no harm) and as tab-separated text (for other programs); the copied cells get the marching ants."""
        rows, columns = self._tree.cell_range()
        if not rows:
            cell = self._current_roi_cell()
            if cell is None or cell[0].column() not in NUMERIC_COLUMNS:
                return
            rows, columns = (cell[1],), (cell[0].column(),)
        live = self._live_rows()
        values = tuple(tuple(cell_number(live[r], c) if r in live else None for c in columns) for r in rows)
        if all(value is None for row in values for value in row):
            self._show_notice("Nothing to copy: these cells have no value.")
            return
        block = CellBlock(tuple(columns), values)
        mime = QMimeData()
        mime.setText(block_to_text(block, self._model.unit()))
        mime.setData(MIME_TYPE, block_to_payload(block))
        QApplication.clipboard().setMimeData(mime)
        self._tree.set_copied_cells(rows, columns, block.token)
        count = sum(value is not None for row in values for value in row)
        self._show_notice(f"Copied {count} cell{'' if count == 1 else 's'} ({names_of(columns)}). Esc lets go of the marks.")

    @staticmethod
    def _clipboard_block() -> CellBlock | None:
        """The block the clipboard holds if it came from a copy in this table (`cell_clipboard.MIME_TYPE`), else None."""
        mime = QApplication.clipboard().mimeData()
        if mime is None or not mime.hasFormat(MIME_TYPE):
            return None
        return block_from_payload(bytes(mime.data(MIME_TYPE)))

    def _on_clipboard_changed(self) -> None:
        """Something else was copied (here or in another program): the copied cells' ants end, as in Excel."""
        token = self._tree.copied_token()
        if token:
            block = self._clipboard_block()
            if block is None or block.token != token:
                self._tree.clear_copied_cells()

    def _refuse_paste(self, text: str) -> None:
        """A paste that cannot be done says why: in the title bar like every refusal, and in a small tip at the pointer, where the user is looking."""
        self._show_notice(text, error=True)
        QToolTip.showText(QCursor.pos(), text, self._tree, QRect(), _PASTE_TIP_MS)

    def _paste_cells(self) -> None:
        """Paste what was copied from this table into the matching columns of the target rows (`cell_clipboard.plan_paste` has the rules): the picked cells if some are picked, else the
        selected ROIs (the current row alone with none selected). One undo step. What was pasted is then selected (a block that runs on down from one row reaches new rows)."""
        block = self._clipboard_block()
        if block is None:
            self._paste_one_value()
            return
        order = self._model.ordered_roi_ids()
        rows, columns = self._tree.cell_range()
        if rows:
            target_ids, target_columns = list(rows), set(columns)
        else:
            selected = set(self._selected_ids())
            target_ids, target_columns = [r for r in order if r in selected], None
            if not target_ids:
                cell = self._current_roi_cell()
                target_ids = [cell[1]] if cell is not None else []
        live = self._live_rows()
        plan = plan_paste(block, target_ids, order, target_columns, lambda roi_id, column: roi_id in live and has_cell(live[roi_id], column))
        if plan.refusal:
            self._refuse_paste(plan.refusal)
            return
        try:
            self._toolbox.set_cell_values(plan.values, **self._edit_kwargs())
        except (ValueError, KeyError) as exc:
            self._refuse_paste(f"Paste: {_message(exc)}")
            return
        pasted = set(plan.rows)
        if not pasted <= set(self._selected_ids()):
            self._selection.set_roi_selection(pasted)  # a block that ran on down reached rows that were not selected (a locked selection refuses: the range below is then cut to what is selected)
        self._tree.set_cell_range(plan.rows, plan.columns)
        self._tree.restrict_cell_range(self._selection.selected_roi_ids())
        count = plan.cell_count
        self._show_notice(f"Pasted {count} cell{'' if count == 1 else 's'} into {len(plan.rows)} ROI{'' if len(plan.rows) == 1 else 's'}." + (f" ({plan.note}.)" if plan.note else ""))

    def _paste_one_value(self) -> None:
        """Text from another program: its first value goes into the current column of every selected ROI (of the current row alone with none selected)."""
        cell = self._current_roi_cell()
        if cell is None:
            return
        index, roi_id = cell
        if index.column() not in NUMERIC_COLUMNS:
            self._show_notice("Paste works on the x, y, size and angle columns.")
            return
        lines = QApplication.clipboard().text().strip().splitlines()
        text = lines[0].split("\t")[0] if lines else ""
        self._set_numeric_cells(self._selected_ids() or [roi_id], index.column(), text)

    def _fill_down(self) -> None:
        """The topmost selected row's value in the current column goes to the other selected rows."""
        cell = self._current_roi_cell()
        if cell is None or cell[0].column() not in NUMERIC_COLUMNS:
            self._show_notice("Fill down works on the x, y, size and angle columns.")
            return
        column = cell[0].column()
        rows = [r for r in self._tree.selectionModel().selectedRows() if self._model.roi_id(r) is not None]
        if len(rows) < 2:
            self._show_notice("Select two or more ROIs to fill down.")
            return
        rows.sort(key=lambda r: self._tree.visualRect(r).top())
        text = str(rows[0].siblingAtColumn(column).data(Qt.ItemDataRole.EditRole) or "")
        self._set_numeric_cells([self._model.roi_id(r) for r in rows[1:]], column, text)  # type: ignore[misc]

    def _step_cell(self, index: QModelIndex, direction: int, large: bool) -> None:
        """One notch of the mouse wheel over a number (a plain wheel on a selected row, Ctrl+wheel on any row): the number steps, on every selected ROI if the row is selected.

        A **position** moves the selected ROIs together by the step, so their arrangement stays (typing an x or y sets one value on all of them, which lines them up);
        a **size or angle** is set on all of them to the hovered ROI's stepped value, as typing it is. One undo step per notch."""
        roi_id = self._model.roi_id(index)
        column = index.column()
        if roi_id is None or column not in NUMERIC_COLUMNS:
            return
        unit = self._model.unit()
        if column in (COLUMN_X, COLUMN_Y):
            step = direction * step_amount_px(large, unit)
            targets = self._edit_targets(roi_id)
            dx, dy = (step, 0.0) if column == COLUMN_X else (0.0, step)
            self._guarded("Move", lambda: self._toolbox.translate_rois(targets, dx, dy, **self._edit_kwargs()))
            return
        text = self._live_edit_text(roi_id, column)
        stepped = angle_step_text(text, direction, large) if column == COLUMN_ANGLE else step_text(text, direction, large, unit, signed=column == COLUMN_RIM_OFFSET)
        if stepped is not None:
            self._on_cell_edited("roi", roi_id, column, stepped)

    def _live_edit_text(self, roi_id: int, column: int) -> str:
        """What the cell editor would start with, from the toolbox's ROI as it is now. The table shows a change only after a short pause, so a wheel notch that comes
        before it must not step from the value the cell still shows (a fast scroll would lose steps)."""
        roi = next((r for r in self._toolbox.rois_at(self._selection.current_cube()) if r.area_roi_id == roi_id), None)
        if roi is None:
            return ""
        (row,) = build_roi_rows([roi], (), self._toolbox.detection_settings())
        return self._model.edit_text_of(row, column)

    # -- commands ------------------------------------------------------------------------------

    def _choose_color(self, initial_hex: str, title: str) -> str | None:
        color = QColorDialog.getColor(QColor(initial_hex), self, title)
        return color.name() if color.isValid() else None

    def _group_selected_or_new(self) -> None:
        ids = self._selected_ids()
        default = f"Group {len(self._toolbox.groups()) + 1}"
        name, accepted = QInputDialog.getText(
            self, "Group ROIs" if ids else "New group", "Group name", text=default
        )
        if not accepted:
            return
        if ids:
            self._guarded("Group ROIs", lambda: self._toolbox.group_rois(ids, name))
        else:
            self._guarded("New group", lambda: self._toolbox.create_group(name))

    def _add_selected_to_group(self, group_id: str) -> None:
        ids = self._selected_ids()
        if ids:
            self._guarded("Add to group", lambda: self._toolbox.add_rois_to_group(ids, group_id))

    def _ungroup_selected(self) -> None:
        ids = self._selected_ids()
        empty = [gid for gid in self._selected_group_ids() if not any(row.group_id == gid for row in self._model.rows())]
        if empty:  # an empty group has no ROIs to take out: it is just removed
            self._delete_groups(empty)
        if ids:
            self._guarded("Ungroup", lambda: self._toolbox.remove_rois_from_groups(ids))

    def _color_selected(self) -> None:
        rois, headers = self._view_selection()
        if headers and not rois:
            real = self._selected_group_ids()
            if real:
                self._recolor_groups(real)
                return
        ids = self._selected_ids()
        if not ids:
            return
        first = self._model.row_for(ids[0])
        color = self._choose_color(first.color_hex if first else "#f59e0b", "Choose ROI color")
        if color is not None:
            self._guarded("Set color", lambda: self._toolbox.set_roi_colors(ids, color))

    def _clear_color_selected(self) -> None:
        ids = self._selected_ids()
        if ids:
            self._guarded("Clear color", lambda: self._toolbox.set_roi_colors(ids, None))

    def _recolor_group(self, group_id: str) -> None:
        self._recolor_groups([group_id])

    def _recolor_groups(self, group_ids: list[str]) -> None:
        """One colour for every given group (each member gets a fresh tint of it)."""
        first = next((g for g in self._toolbox.groups() if g.group_id in group_ids), None)
        if first is None:
            return
        title = "Choose group color" if len(group_ids) == 1 else "Choose color for the groups"
        color = self._choose_color(first.sample_color_hex, title)
        if color is not None:  # one undo step for all of them (each was its own step until 2026-12-18)
            self._guarded("Recolor group", lambda: self._toolbox.recolor_groups({gid: color for gid in group_ids}))

    def _on_chip_double_clicked(self, index: QModelIndex) -> None:
        if self._model.is_group(index):
            group_id = self._model.group_id(index)
            if group_id is not None:
                self._recolor_group(group_id)
            return
        roi_id = self._model.roi_id(index)
        if roi_id is None:
            return
        targets = self._edit_targets(roi_id)
        row = self._model.row_for(roi_id)
        color = self._choose_color(row.color_hex if row else "#f59e0b", "Choose ROI color")
        if color is not None:
            self._guarded("Set color", lambda: self._toolbox.set_roi_colors(targets, color))

    def _reset_diameters_selected(self) -> None:
        ids = self._selected_ids()
        if ids:
            self._guarded("Reset diameters", lambda: self._toolbox.reset_roi_diameters(ids, **self._edit_kwargs()))

    def _shift_selected(self) -> None:
        ids = self._selected_ids()
        if not ids:
            return
        unit = self._model.unit()
        dialog = ShiftDialog(len(ids), unit.label, self)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        dx, dy = dialog.shift()
        self._guarded("Shift", lambda: self._toolbox.translate_rois(ids, from_display(dx, unit), from_display(dy, unit), **self._edit_kwargs()))

    def _reorder(self, target_for: Callable[[tuple[int, ...], list[int]], int]) -> None:
        if self._model.sort_state() != (COLUMN_ID, False):
            self._show_notice("Sort by # (ascending) to reorder ROIs.", error=True)
            return
        ids = self._selected_ids()
        if not ids:
            return
        scope = movement_scope(ids, self._model.rows(), grouped=self._model.is_grouped_view())
        if scope is None:
            self._show_notice("Select ROIs from a single group to reorder them.", error=True)
            return
        target = target_for(scope, ids)
        self._guarded("Reorder", lambda: self._toolbox.move_in_order(ids, target, scope_ids=scope))

    def _move_selected(self, direction: int) -> None:
        rois, _headers = self._view_selection()
        group_ids = self._selected_group_ids()
        if group_ids and not rois and self._model.is_grouped_view():
            self._move_groups(group_ids, direction)  # only group headers are selected: move the groups themselves
            return
        self._reorder(lambda scope, ids: step_target_index(scope, ids, direction))

    def _move_to_edge(self, *, top: bool) -> None:
        self._reorder(lambda scope, ids: 0 if top else len(scope))

    def _delete_selected(self) -> None:
        """Delete the selected ROIs; a selected group header counts as all its ROIs."""
        ids = self._selected_ids()
        if ids:
            self._guarded("Delete", lambda: self._toolbox.delete_rois(tuple(ids)))
            return
        self._delete_groups(self._selected_group_ids())  # only empty groups selected: nothing but the groups to remove

    def _scope_for_drop(self, target: DropTarget) -> tuple[int, ...]:
        """The ROIs in the list a drop was aimed at, ascending by number: all
        of them for the flat list, else that group's (or "Ungrouped"'s)."""
        rows = self._model.rows()
        if target.kind == "flat":
            return tuple(sorted(row.roi_id for row in rows))
        return tuple(sorted(row.roi_id for row in rows if row.group_id == target.group_id))

    def _on_roi_dropped(self, ids: object, target: DropTarget) -> None:
        """ROIs were dragged and dropped. Onto a group header they join that
        group (onto "Ungrouped" they leave their groups). Between the rows of a
        list they are moved there, when they all come from that same list;
        otherwise (some come from another group) the drop puts them in the
        group whose list it landed in."""
        moved = sorted({int(roi_id) for roi_id in ids})  # type: ignore[union-attr]
        if target.kind != "flat":
            scope = self._scope_for_drop(target)
            if target.kind == "header" or any(roi_id not in scope for roi_id in moved):
                self._put_in_group(moved, target.group_id)
                return
        else:
            scope = self._scope_for_drop(target)
        if self._model.sort_state() != (COLUMN_ID, False):
            self._show_notice("Sort by # (ascending) to reorder ROIs by dragging.", error=True)
            return
        before = sum(1 for roi_id in scope[: target.position] if roi_id in set(moved))
        index = target.position - before
        self._guarded("Reorder", lambda: self._toolbox.move_in_order(moved, index, scope_ids=scope))

    def _put_in_group(self, roi_ids: list[int], group_id: str | None) -> None:
        if group_id is None:
            self._guarded("Ungroup", lambda: self._toolbox.remove_rois_from_groups(roi_ids))
        else:
            self._guarded("Add to group", lambda: self._toolbox.add_rois_to_group(roi_ids, group_id))

    def _move_groups(self, group_ids: list[str], direction: int) -> None:
        """Move the groups one place up (-1) or down (+1). The selected groups
        keep their order relative to each other; a block already at the end of
        the list stays there."""
        if self._groups_sorted_by_label():
            self._show_notice("Groups are sorted by a column: sort by # to move them.", error=True)
            return
        chosen = set(group_ids)
        order = [group.group_id for group in self._toolbox.groups()]
        final = list(order)
        if direction < 0:
            for i in range(1, len(final)):
                if final[i] in chosen and final[i - 1] not in chosen:
                    final[i - 1], final[i] = final[i], final[i - 1]
        else:
            for i in range(len(final) - 2, -1, -1):
                if final[i] in chosen and final[i + 1] not in chosen:
                    final[i + 1], final[i] = final[i], final[i + 1]
        self._apply_group_order(order, final)

    def _groups_sorted_by_label(self) -> bool:
        """The grouped view lists the groups by label or by a step's value, not in their own order (moving them would show nothing)."""
        return self._model.is_grouped_view() and (self._model.sort_state()[0] == COLUMN_NAME or self._model.sorts_by_step())

    def _set_groups_expanded(self, indexes: list[QModelIndex], expanded: bool) -> None:
        """Expand or collapse these group headers; one already in that state stays as it is."""
        for index in indexes:
            if self._tree.isExpanded(index) != expanded:
                self._tree.setExpanded(index, expanded)

    def _move_groups_to_edge(self, group_ids: list[str], *, top: bool) -> None:
        """Put the groups at the top / bottom of the list, keeping their order relative to each other."""
        if self._groups_sorted_by_label():
            self._show_notice("Groups are sorted by a column: sort by # to move them.", error=True)
            return
        chosen = set(group_ids)
        order = [group.group_id for group in self._toolbox.groups()]
        picked = [gid for gid in order if gid in chosen]
        others = [gid for gid in order if gid not in chosen]
        self._apply_group_order(order, picked + others if top else others + picked)

    def _apply_group_order(self, order: list[str], final: list[str]) -> None:
        """Reach ``final`` with `reorder_group` (one undo step per group that moves)."""
        if final == order:
            return
        self._reselect_groups = self._selected_group_ids()

        def run() -> None:
            for index, group_id in enumerate(final):
                self._toolbox.reorder_group(group_id, index)

        self._guarded("Move group", run)

    # -- context menu ---------------------------------------------------------------------------

    def _show_context_menu(self, pos: QPoint) -> None:
        index = self._tree.indexAt(pos)
        menu = QMenu(self)
        if not index.isValid():
            give_icon(menu.addAction("New empty group…", self._group_selected_or_new_empty), "group")
        elif self._model.is_group(index):
            self._fill_group_menu(menu, index)
        else:
            roi_id = self._model.roi_id(index)
            # (A locked selection stays as it is: the menu then acts on the locked ROIs, and says how many in its entries.)
            if roi_id is not None and roi_id not in self._selection.selected_roi_ids() and not self._selection.roi_selection_locked():
                self._selection.set_roi_selection({roi_id})
            if roi_id is not None and index.column() in NUMERIC_COLUMNS:
                self._tree.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)  # "Copy cells" then means the cell that was clicked
            self._fill_roi_menu(menu)
        if not menu.isEmpty():
            menu.addSeparator()
        if index.isValid():
            self._column_display.add_to(menu, self._tree.column_at(pos.x()))  # (a number cell: its column's decimals and notation; nothing for any other)
        lock_selection = give_icon(menu.addAction(roi_selection_lock.MENU_TEXT), "lock")
        lock_selection.setCheckable(True)
        lock_selection.setChecked(self._selection.roi_selection_locked())
        lock_selection.setToolTip(roi_selection_lock.TIP)
        lock_selection.toggled.connect(self._selection.set_roi_selection_locked)
        menu.setToolTipsVisible(True)
        lock = give_icon(menu.addAction("Groups-only view (groups stay collapsed)"), "groups_only")
        lock.setCheckable(True)
        lock.setChecked(self._group_only)
        lock.triggered.connect(lambda _checked=False: self.set_group_only(not self._group_only))
        label_only = give_icon(menu.addAction("Highlight only label"), "highlight_label")
        label_only.setCheckable(True)
        label_only.setChecked(self._tree.label_only_highlight())
        label_only.triggered.connect(self._set_label_only_highlight)
        menu.exec(self._tree.viewport().mapToGlobal(pos))
        menu.deleteLater()  # (a child of this panel: one would be left behind per right-click, with its icons)

    def _set_label_only_highlight(self, on: bool) -> None:
        self._tree.set_label_only_highlight(on)
        if self._store is not None:
            self._store.set(ROI_TABLE_LABEL_ONLY_HIGHLIGHT, on)

    def _group_selected_or_new_empty(self) -> None:
        name, accepted = QInputDialog.getText(
            self, "New group", "Group name", text=f"Group {len(self._toolbox.groups()) + 1}"
        )
        if accepted:
            self._guarded("New group", lambda: self._toolbox.create_group(name))

    @staticmethod
    def _key_text(binding_id: str) -> str:
        """The first key of a binding as a menu shows it (``Ctrl+C``)."""
        return sequences(binding_id)[0].toString(QKeySequence.SequenceFormat.NativeText)

    def _fill_cell_menu(self, menu: QMenu) -> None:
        """Copy cells / Paste cells / Cancel cell selection: the same actions as the keys, for the picked cells (or the cell that was clicked). Each is in the menu
        only while it can be done (2026-11-19): Copy needs picked cells or a number cell under the pointer, Paste something copied, Cancel a cell selection."""
        picked = bool(self._tree.cell_range()[0])
        cell = self._current_roi_cell()
        if picked or (cell is not None and cell[0].column() in NUMERIC_COLUMNS):
            give_icon(menu.addAction(f"Copy cells\t{self._key_text('roi_table.copy')}", self._copy_cell), "copy")
        if self._clipboard_block() is not None:
            give_icon(menu.addAction(f"Paste cells\t{self._key_text('roi_table.paste')}", self._paste_cells), "paste")
        if self._tree.has_cell_marks():
            give_icon(
                menu.addAction(f"Cancel cell selection\t{self._key_text('roi_table.cancel_selection')}", self._tree.clear_cell_marks), "cancel"
            )
        menu.addSeparator()

    def _fill_roi_menu(self, menu: QMenu) -> None:
        """The menu of a ROI row. An entry is in it only while its prerequisite holds (2026-11-19, maintainer): everything that acts on ROIs needs a selected ROI
        (a locked, empty selection leaves none), Remove from group a grouped one, Clear color one with a colour of its own, Move an ordering that can be moved."""
        ids = self._selected_ids()
        self._fill_cell_menu(menu)
        if not ids:
            return
        noun = "ROI" if len(ids) == 1 else f"{len(ids)} ROIs"
        chosen = set(ids)
        rows = [row for row in self._model.rows() if row.roi_id in chosen]
        give_icon(menu.addAction(f"Group {noun}…\t{self._key_text('groups.group')}", self._group_selected_or_new), "group")
        groups = self._toolbox.groups()
        if groups:
            submenu = give_icon(menu.addMenu("Add to group"), "add_to")
            for group in groups:
                submenu.addAction(group.name, lambda gid=group.group_id: self._add_selected_to_group(gid))
        if any(row.group_id is not None for row in rows):
            give_icon(menu.addAction(f"Remove from group\t{self._key_text('groups.ungroup')}", self._ungroup_selected), "ungroup")
        menu.addSeparator()
        give_icon(menu.addAction("Set color…", self._color_selected), "colour")
        if any(row.has_own_color for row in rows):
            give_icon(menu.addAction("Clear color", self._clear_color_selected), "colour_clear")
        give_icon(menu.addAction("Reset diameters to default", self._reset_diameters_selected), "reset")
        give_icon(menu.addAction("Shift position…", self._shift_selected), "shift_position")
        add_ignore_entries(menu, self._toolbox, ids, self._guarded)
        menu.addSeparator()
        movable = (
            self._model.sort_state() == (COLUMN_ID, False)
            and movement_scope(ids, self._model.rows(), grouped=self._model.is_grouped_view()) is not None
        )
        if movable:
            move_menu = give_icon(menu.addMenu("Move"), "move")
            for text, key, handler in (
                ("To top", "move_top", lambda: self._move_to_edge(top=True)),
                ("Up", "move_up", lambda: self._move_selected(-1)),
                ("Down", "move_down", lambda: self._move_selected(1)),
                ("To bottom", "move_bottom", lambda: self._move_to_edge(top=False)),
            ):
                give_icon(move_menu.addAction(text, handler), key)
            menu.addSeparator()
        give_icon(menu.addAction(f"Delete {noun}", self._delete_selected), "delete")

    def _fill_group_menu(self, menu: QMenu, index: QModelIndex) -> None:
        """The menu of a group header; like the ROI menu it offers only what can be done now (Expand not in the Groups-only view, Rename for one group, a Move that
        would go nowhere is left out, and the whole Move submenu while the groups are sorted by name)."""
        group_id = self._model.group_id(index)
        selected = self._selected_group_ids()
        targets = selected if group_id in selected else ([group_id] if group_id is not None else [])
        _rois, headers = self._view_selection()
        shown = headers if any(header == index for header in headers) else [index]  # the headers this menu acts on
        if not self._group_only:
            give_icon(menu.addAction("Expand", lambda: self._set_groups_expanded(shown, True)), "expand")
        give_icon(menu.addAction("Collapse", lambda: self._set_groups_expanded(shown, False)), "collapse")
        menu.addSeparator()
        if group_id is None:
            return  # "Ungrouped" is not a real group: nothing else applies
        many = len(targets) > 1
        order = [group.group_id for group in self._toolbox.groups()]
        positions = sorted(order.index(gid) for gid in targets if gid in order)
        at_top = positions == list(range(len(positions)))
        at_bottom = positions == list(range(len(order) - len(positions), len(order)))
        if not many:
            give_icon(menu.addAction("Rename…", lambda: self._tree.edit(index)), "rename")
        give_icon(menu.addAction("Set color…", lambda: self._recolor_groups(targets)), "colour")
        if len(order) >= 2:  # a palette or gradient over the selected groups, or all (`group_color_dialog.py`)
            give_icon(menu.addAction("Color groups…", lambda: open_group_coloring(
                self, self._toolbox, self._selection.current_cube(), targets, self._store, self._guarded, self._display_style)), "colour_groups")
        member_ids = sorted(row.roi_id for row in self._model.rows() if row.group_id in targets)
        add_ignore_entries(menu, self._toolbox, member_ids, self._guarded, members=True)
        menu.addSeparator()
        moves = []  # (text, icon, handler) of the moves that would change something
        if not at_top:
            moves += [
                ("To top", "move_top", lambda: self._move_groups_to_edge(targets, top=True)),
                ("Up", "move_up", lambda: self._move_groups(targets, -1)),
            ]
        if not at_bottom:
            moves += [
                ("Down", "move_down", lambda: self._move_groups(targets, 1)),
                ("To bottom", "move_bottom", lambda: self._move_groups_to_edge(targets, top=False)),
            ]
        if moves and not self._groups_sorted_by_label():
            move_menu = give_icon(menu.addMenu("Move groups" if many else "Move group"), "move")
            for text, key, handler in moves:
                give_icon(move_menu.addAction(text, handler), key)
            menu.addSeparator()
        give_icon(menu.addAction("Ungroup (keeps the ROIs)", lambda: self._delete_groups(targets)), "ungroup")
        give_icon(
            menu.addAction("Delete groups and their ROIs" if many else "Delete group and its ROIs", self._delete_selected_groups_with_rois(targets)), "delete"
        )

    def _delete_selected_groups_with_rois(self, group_ids: list[str]) -> Callable[[], None]:
        def run() -> None:
            ids = sorted(row.roi_id for row in self._model.rows() if row.group_id in group_ids)
            if ids:
                self._guarded("Delete", lambda: self._toolbox.delete_rois(tuple(ids)))
            elif not ids:
                self._delete_groups(group_ids)

        return run

    def _delete_groups(self, group_ids: list[str]) -> None:
        for group_id in group_ids:
            self._guarded("Delete group", lambda gid=group_id: self._toolbox.delete_group(gid))
