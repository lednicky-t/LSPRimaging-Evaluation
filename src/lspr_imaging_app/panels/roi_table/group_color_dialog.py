"""The "Color groups…" window (ROI / Groups table, a group header's right-click menu; 2026-12-18).

Colours many groups at once, either from a palette (each group its own colour, members in shades of it) or along a
gradient (a colour scheme run across the groups in the order they lie on the image, members in the group's colour).
"Reference ROIs too" (off by default) decides whether a group's reference ROIs show the group's colour or the
Reference colour. It is a display switch (`RoiDisplayStyle.references_take_group_color`, rule in `roi/color_rule.py`),
so it holds for every way a group is coloured (Set color…, a new group, this window) and follows role changes; the
stored member colours are the same either way. Remembered with the window's options and restored at start.
The colours themselves are worked out by `roi/group_coloring.py` (pure); this window only collects the options,
shows a preview strip and hands the result to `RoiToolbox.recolor_groups` (one undo step per Apply / OK). The last
options are remembered (`ROI_TABLE_GROUP_COLORING`).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ...colour_schemes import SCHEMES
from ...roi import RoiToolbox
from ...roi.group_coloring import (
    GRADIENT_KEYS,
    MAX_REPEATS,
    MEMBERS_SAME,
    MEMBERS_SHADES,
    MODE_GRADIENT,
    MODE_PALETTE,
    ORDER_TABLE,
    ORDER_X,
    ORDER_Y,
    SPACING_EVEN,
    SPACING_POSITION,
    GroupColoring,
    default_members,
    group_colors,
    visiting_order,
)
from ...roi.display_style import RoiDisplayStyle
from ...roi.palette import PALETTES
from ...storage.ui_state_keys import ROI_TABLE_GROUP_COLORING
from ..gradient_swatch import SWATCH_SIZE, scheme_swatch
from ..ui_state import UiStateStore

_PREVIEW_WIDTH, _PREVIEW_HEIGHT = 360, 22
_ORDERS = ((ORDER_X, "Left → right"), (ORDER_Y, "Top → bottom"), (ORDER_TABLE, "Table order"))
_SPACINGS = ((SPACING_EVEN, "Even steps"), (SPACING_POSITION, "By distance on the image"))
_MEMBERS = ((MEMBERS_SHADES, "Shades of the group colour"), (MEMBERS_SAME, "The group colour itself"))

Position = tuple[float, float] | None


def _combo(parent: QWidget, entries: Sequence[tuple[str, str]], current: str) -> QComboBox:
    combo = QComboBox(parent)
    for key, label in entries:
        combo.addItem(label, key)
    combo.setCurrentIndex(max(0, combo.findData(current)))
    return combo


class GroupColorDialog(QDialog):
    """``targets``: the groups the window can colour, as ``(label, [(group_id, position), ...])`` choices for "Apply
    to" (e.g. the selected groups, all groups); ``apply(colors, member_shades, include_references)`` runs the command."""

    def __init__(
        self,
        parent: QWidget | None,
        targets: Sequence[tuple[str, Sequence[tuple[str, Position]]]],
        options: GroupColoring,
        apply: Callable[[dict[str, str], bool, bool], None],
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Color groups")
        self._targets = [(label, list(groups)) for label, groups in targets]
        self._apply = apply
        form = QFormLayout()

        self._target = QComboBox(self)
        for label, _groups in self._targets:
            self._target.addItem(label)
        form.addRow("Apply to", self._target)

        self._palette_mode = QRadioButton("Palette: every group its own colour", self)
        self._gradient_mode = QRadioButton("Gradient: a colour scheme across the groups", self)
        modes = QButtonGroup(self)
        for button in (self._palette_mode, self._gradient_mode):
            modes.addButton(button)
        (self._gradient_mode if options.mode == MODE_GRADIENT else self._palette_mode).setChecked(True)
        mode_box = QVBoxLayout()
        mode_box.addWidget(self._palette_mode)
        mode_box.addWidget(self._gradient_mode)
        form.addRow("Colouring", mode_box)

        self._palette = _combo(self, [(key, label) for key, label, _colors in PALETTES], options.palette)
        self._palette.setToolTip("Past its own colours a palette goes on with further colours, each as different as possible from those given: no colour repeats.")
        form.addRow("Palette", self._palette)
        self._gradient = QComboBox(self)
        self._gradient.setIconSize(SWATCH_SIZE)
        for scheme in (s for key in GRADIENT_KEYS for s in SCHEMES if s.key == key):
            self._gradient.addItem(scheme_swatch(scheme), scheme.label, scheme.key)
        self._gradient.setCurrentIndex(max(0, self._gradient.findData(options.gradient)))
        form.addRow("Scheme", self._gradient)

        self._order = _combo(self, _ORDERS, options.order)
        self._order.setToolTip("The order colours are handed out in. On the image: by the mean centre of each group's ROIs on the cube shown.")
        self._reverse = QCheckBox("Reverse", self)
        self._reverse.setChecked(options.reverse)
        order_row = QHBoxLayout()
        order_row.addWidget(self._order, 1)
        order_row.addWidget(self._reverse)
        form.addRow("Direction", order_row)

        self._spacing = _combo(self, _SPACINGS, options.spacing)
        self._spacing.setToolTip("Even: equal colour steps between neighbouring groups. By distance: steps in proportion to how far apart the groups lie (only with an order on the image).")
        form.addRow("Spacing", self._spacing)
        self._start, self._end = QDoubleSpinBox(self), QDoubleSpinBox(self)
        for box, value in ((self._start, options.start), (self._end, options.end)):
            box.setRange(0.0, 100.0)
            box.setDecimals(0)
            box.setSuffix(" %")
            box.setValue(round(100.0 * value))
        range_row = self._range_row = QHBoxLayout()
        range_row.addWidget(self._start)
        range_row.addWidget(QLabel("to", self))
        range_row.addWidget(self._end)
        self._start.setToolTip("The part of the scheme used: e.g. 10 % to 90 % leaves out its darkest and lightest ends. Start above end runs it backwards.")
        self._end.setToolTip(self._start.toolTip())
        form.addRow("Range", range_row)
        self._repeats = QSpinBox(self)
        self._repeats.setRange(1, MAX_REPEATS)
        self._repeats.setValue(options.repeats)
        self._repeats.setToolTip("Run through the scheme this many times: neighbouring groups differ more, at the cost of colours coming back.")
        form.addRow("Repeats", self._repeats)

        self._members = _combo(self, _MEMBERS, options.members)
        self._members.setToolTip("The ROIs inside each group. Any colour set on a ROI by hand is replaced.")
        form.addRow("ROIs in a group", self._members)
        self._references = QCheckBox("Reference ROIs too", self)
        self._references.setChecked(options.include_references)
        self._references.setToolTip(
            "On: a group's reference ROIs show the group's colour like its samples. "
            "Off: they show the Reference colour (as set on the ribbon), so a reference stays recognisable. "
            "Holds for every group, also one coloured with Set color… or newly made."
        )
        form.addRow("", self._references)

        self._preview = QLabel(self)
        self._preview.setFixedSize(_PREVIEW_WIDTH, _PREVIEW_HEIGHT)
        self._preview.setToolTip("The groups' colours in the order they are handed out.")
        form.addRow("Preview", self._preview)
        self._form = form

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel, self
        )
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self._run)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

        self._palette_mode.toggled.connect(self._on_mode)
        for combo in (self._target, self._palette, self._gradient, self._order, self._spacing, self._members):
            combo.currentIndexChanged.connect(self._refresh)
        for box in (self._start, self._end):
            box.valueChanged.connect(self._refresh)
        self._repeats.valueChanged.connect(self._refresh)
        self._reverse.toggled.connect(self._refresh)
        self._refresh()

    def options(self) -> GroupColoring:
        return GroupColoring(
            mode=MODE_GRADIENT if self._gradient_mode.isChecked() else MODE_PALETTE,
            palette=str(self._palette.currentData()),
            gradient=str(self._gradient.currentData()),
            order=str(self._order.currentData()),
            reverse=self._reverse.isChecked(),
            spacing=str(self._spacing.currentData()),
            start=self._start.value() / 100.0,
            end=self._end.value() / 100.0,
            repeats=self._repeats.value(),
            members=str(self._members.currentData()),
            include_references=self._references.isChecked(),
        )

    def colors(self) -> dict[str, str]:
        """``{group_id: #rrggbb}`` for the groups chosen under "Apply to", with the options shown."""
        groups = self._targets[self._target.currentIndex()][1] if self._targets else []
        colors = group_colors([position for _gid, position in groups], self.options())
        return {gid: color for (gid, _position), color in zip(groups, colors)}

    def _on_mode(self) -> None:
        mode = MODE_PALETTE if self._palette_mode.isChecked() else MODE_GRADIENT
        self._members.setCurrentIndex(max(0, self._members.findData(default_members(mode))))  # the usual choice for the mode; can still be changed
        self._refresh()

    def _refresh(self) -> None:
        gradient = self._gradient_mode.isChecked()
        self._form.setRowVisible(self._palette, not gradient)
        for widget in (self._gradient, self._spacing):
            self._form.setRowVisible(widget, gradient)
        self._form.setRowVisible(self._range_row, gradient)
        self._form.setRowVisible(self._repeats, gradient)
        self._spacing.setEnabled(self._order.currentData() != ORDER_TABLE)
        self._draw_preview()

    def _draw_preview(self) -> None:
        options = self.options()
        groups = self._targets[self._target.currentIndex()][1] if self._targets else []
        positions = [position for _gid, position in groups]
        colors = group_colors(positions, options)
        ordered = [colors[i] for i in visiting_order(positions, options.order, options.reverse)]
        pixmap = QPixmap(_PREVIEW_WIDTH, _PREVIEW_HEIGHT)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setPen(Qt.PenStyle.NoPen)
        width = _PREVIEW_WIDTH / max(len(ordered), 1)
        for i, color in enumerate(ordered):
            painter.setBrush(QColor(color))
            painter.drawRect(QRectF(i * width, 0.0, width + 0.5, float(_PREVIEW_HEIGHT)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(128, 128, 128), 1.0))
        painter.drawRect(QRectF(0.5, 0.5, _PREVIEW_WIDTH - 1.0, _PREVIEW_HEIGHT - 1.0))
        painter.end()
        self._preview.setPixmap(pixmap)

    def _run(self) -> None:
        colors = self.colors()
        if colors:
            options = self.options()
            self._apply(colors, options.members == MEMBERS_SHADES, options.include_references)

    def _ok(self) -> None:
        self._run()
        self.accept()


def group_positions(toolbox: RoiToolbox, cube: int | None) -> dict[str, Position]:
    """The mean stored centre of each group's ROIs on ``cube`` (``None`` for a group with none there)."""
    centres = {roi.area_roi_id: (float(roi.center_x), float(roi.center_y)) for roi in toolbox.rois_at(cube)}
    out: dict[str, Position] = {}
    for group in toolbox.groups():
        points = [centres[i] for i in group.area_roi_ids if i in centres]
        out[group.group_id] = (sum(x for x, _ in points) / len(points), sum(y for _, y in points) / len(points)) if points else None
    return out


def restore_reference_coloring(store: UiStateStore, display_style: RoiDisplayStyle | None) -> None:
    """At start: the "Reference ROIs too" switch as last left (it is kept with the window's options)."""
    if display_style is not None:
        display_style.set_references_take_group_color(GroupColoring.from_payload(store.get(ROI_TABLE_GROUP_COLORING)).include_references)


def open_group_coloring(
    parent: QWidget,
    toolbox: RoiToolbox,
    cube: int | None,
    selected_group_ids: Sequence[str],
    store: UiStateStore | None,
    guarded: Callable[[str, Callable[[], None]], bool],
    display_style: RoiDisplayStyle | None = None,
) -> None:
    """Show the window for the selected groups (when two or more) or all groups; remember its options on OK / Apply."""
    positions = group_positions(toolbox, cube)
    order = [group.group_id for group in toolbox.groups()]  # table order
    chosen = set(selected_group_ids)
    targets = []
    if len(chosen) >= 2:
        targets.append((f"Selected groups ({len(chosen)})", [(gid, positions[gid]) for gid in order if gid in chosen]))
    targets.append((f"All groups ({len(order)})", [(gid, positions[gid]) for gid in order]))
    options = GroupColoring.from_payload(store.get(ROI_TABLE_GROUP_COLORING) if store is not None else None)

    def apply(colors: dict[str, str], member_shades: bool, include_references: bool) -> None:
        if store is not None:
            store.set(ROI_TABLE_GROUP_COLORING, dialog.options().to_payload())
        if display_style is not None:
            display_style.set_references_take_group_color(include_references)
        guarded("Color groups", lambda: toolbox.recolor_groups(colors, member_shades=member_shades))

    dialog = GroupColorDialog(parent, targets, options, apply)
    dialog.exec()
