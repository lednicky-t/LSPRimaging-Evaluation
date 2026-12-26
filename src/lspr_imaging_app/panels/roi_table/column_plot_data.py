"""What the column plot draws: the selected columns of the ROI / Groups table turned into numbers per row. No widgets, and **no new calculation**: a geometry
value is the table row's, a step or comparison value is the one `StepTableModule` holds for the cell, read with the table's own rule (`step_columns.sort_value`), so the plot
shows the number the column shows. Record: ``docs/roi_table_column_plot_proposal_2026-12-03.md``.

**Rows** (`ROW_MODES`): the selected ROIs, all ROIs, or the groups; always in the order the table lists them (so sorting the table sorts the plot).

**Quantity.** Each column says what its numbers are ("Shift (nm)", "Size (px)"); columns of one quantity share an axis, others get their own. A step mean is a *shift* with
the Subtract switch on and a *peak position* with it off: the same unit, but 2 nm and 550 nm on one axis would say nothing.

A row without a number in a column is NaN there: left out of the drawing and counted (never a zero).
"""

from __future__ import annotations

import math
from collections.abc import Collection, Sequence
from dataclasses import dataclass

import numpy as np

from ...analysis.step_table import OP_BULK, OP_LBL, OP_SNR, GroupMembers
from ...selection.step_table_module import StepColumn, StepTableModule
from .column_keys import ColumnKey, column_key
from .model import RoiTreeModel
from .rows import (
    COLUMN_ANGLE,
    COLUMN_AREA,
    COLUMN_HEIGHT,
    COLUMN_RIM_OFFSET,
    COLUMN_RIM_THICKNESS,
    COLUMN_SAMPLE,
    COLUMN_WIDTH,
    COLUMN_X,
    COLUMN_Y,
    LengthUnit,
    RoiRow,
    cell_number,
    to_display,
    to_display_area,
)
from .step_columns import DISPLAY_EXCESS_Z, DISPLAY_SEM, DISPLAY_STD, is_excess, plain_title, shows_mean, sort_value

ROWS_SELECTED, ROWS_ALL, ROWS_GROUPS = "selected", "all", "groups"
ROW_MODES = (ROWS_SELECTED, ROWS_ALL, ROWS_GROUPS)

ERROR_NONE, ERROR_SPREAD, ERROR_EXCESS = "none", "spread", "excess"
"""What a column's uncertainty is: none (a size, a ratio, a column that shows the spread itself), the step's SD / SEM (the plot's Uncertainty menu picks), or the
uncertainty of measured minus predicted."""

_GEOMETRY_EXPORT = {
    COLUMN_X: "x", COLUMN_Y: "y", COLUMN_SAMPLE: "D_s", COLUMN_RIM_OFFSET: "rim offset d", COLUMN_RIM_THICKNESS: "rim width w",
    COLUMN_WIDTH: "W", COLUMN_HEIGHT: "H", COLUMN_ANGLE: "angle", COLUMN_AREA: "area",
}

_GEOMETRY_TITLES = {
    COLUMN_X: "x", COLUMN_Y: "y", COLUMN_SAMPLE: "D_s", COLUMN_RIM_OFFSET: "d (rim offset)", COLUMN_RIM_THICKNESS: "w (rim width)",
    COLUMN_WIDTH: "W", COLUMN_HEIGHT: "H", COLUMN_ANGLE: "θ", COLUMN_AREA: "Area",
}


@dataclass(frozen=True)
class PlotRow:
    """One place on the row axis: a ROI or a group."""

    label: str  # "ROI 12 (label)" or the group's name
    tick: str  # what the axis writes under it
    members: tuple[int, ...]  # the ROIs a click on it selects
    color: str  # the ROI's own colour (the table's dot) or the group's
    group_name: str  # "" for a ROI in no group
    group_color: str  # "" for a ROI in no group
    selected: bool
    roi: RoiRow | None = None  # None for a group row
    group_id: str | None = None  # a group row's id (None: the "Ungrouped" row)


@dataclass(frozen=True, eq=False)
class PlotColumn:
    key: ColumnKey
    title: str
    quantity: str  # the axis label, unit included
    color: str  # the plan bar's colour of a step column; "" otherwise
    error: str  # ERROR_*
    y: np.ndarray  # one number per row, NaN where there is none
    sd: np.ndarray
    sem: np.ndarray
    excess_u: np.ndarray
    current: np.ndarray  # bool: False = calculated from inputs that have changed since
    export_label: str = ""  # the CSV header, ASCII, with the unit

    def uncertainty(self, kind: str) -> np.ndarray | None:
        """The ± of every value, `kind` being "sem" or "sd"; None where the column has none."""
        if self.error == ERROR_SPREAD:
            return self.sem if kind == "sem" else self.sd
        return self.excess_u if self.error == ERROR_EXCESS else None

    def missing(self) -> int:
        return int(np.count_nonzero(~np.isfinite(self.y)))


@dataclass(frozen=True, eq=False)
class PlotTable:
    mode: str  # ROWS_*
    rows: tuple[PlotRow, ...]
    columns: tuple[PlotColumn, ...]
    notes: tuple[str, ...] = ()
    needs_rois: tuple[int, ...] = ()  # what "Calculate" calculates (empty with `needs_groups` empty: nothing to do)
    needs_groups: tuple[GroupMembers, ...] = ()

    def needs_calculation(self) -> bool:
        return bool(self.needs_rois or self.needs_groups)

    def quantities(self) -> tuple[str, ...]:
        """The axes the columns need, in the columns' order, each once."""
        return tuple(dict.fromkeys(c.quantity for c in self.columns))


def plot_rows(model: RoiTreeModel, selected: Collection[int], mode: str) -> tuple[PlotRow, ...]:
    """The rows of `mode` in the order the table lists them. The groups exist only in the grouped view (not in the Linked view, whose headers are not groups)."""
    chosen = {int(i) for i in selected}
    out: list[PlotRow] = []
    seen: set[int] = set()
    grouped = model.is_grouped_view()
    for group, rows in model.display_order():
        if mode == ROWS_GROUPS:
            if not grouped or group is None or not rows:
                continue
            members = tuple(sorted(r.roi_id for r in rows))
            out.append(PlotRow(
                group.name, group.name, members, group.color_hex, group.name, group.color_hex, selected=chosen.issuperset(members), group_id=group.group_id,
            ))
            continue
        real = grouped and group is not None and not group.synthetic
        for row in rows:
            if row.roi_id in seen or (mode == ROWS_SELECTED and row.roi_id not in chosen):
                continue
            seen.add(row.roi_id)  # (the Linked view lists a shared reference under several samples)
            number = f"R{row.roi_id}" if row.role == "reference" else str(row.roi_id)
            name = f"ROI {number}" + (f" ({row.label})" if row.label else "")
            out.append(PlotRow(
                name, number, (row.roi_id,), row.color_hex, group.name if real else "", group.color_hex if real else "", selected=row.roi_id in chosen, roi=row,
            ))
    return tuple(out)


def geometry_quantity(column: int, unit: LengthUnit) -> str:
    if column in (COLUMN_X, COLUMN_Y):
        return f"ROI position ({unit.label})"
    if column == COLUMN_ANGLE:
        return "Angle (°)"
    if column == COLUMN_AREA:
        return f"Area ({unit.label}²)"
    return f"Size ({unit.label})"


def step_quantity(column: StepColumn, mode: str, subtract: bool) -> str:
    """What the numbers of a step or comparison column are under the table's display `mode`."""
    unit = f" ({column.unit})" if column.unit else ""
    if is_excess(mode):
        return "(Measured − predicted) / u" if mode == DISPLAY_EXCESS_Z else f"Measured − predicted{unit}"
    if column.op == OP_SNR:
        return "Signal to noise"
    if not shows_mean(mode):
        return f"{'SEM' if mode == DISPLAY_SEM else 'SD'}{unit}"
    if column.op == OP_BULK:
        return f"S_bulk{unit}"
    if column.op == OP_LBL:
        return f"S0 (LbL){unit}"
    if column.kind == "compare" or subtract:
        return f"Shift{unit}"
    return f"Peak position{unit}"


def _ascii(text: str) -> str:
    return text.replace("µ", "u").replace("μ", "u").replace("²", "^2").replace("°", "deg").replace("−", "-")


def step_title(column: StepColumn) -> str:
    if column.kind == "compare":
        return plain_title(column.title)
    return f"{column.order} · {column.title}" if column.title else f"step {column.order}"


def _geometry_column(key: int, rows: Sequence[PlotRow], unit: LengthUnit) -> PlotColumn:
    y = np.full(len(rows), np.nan)
    for i, row in enumerate(rows):
        if row.roi is None:
            continue
        if key == COLUMN_AREA:
            y[i] = to_display_area(row.roi.area_px, unit)
            continue
        number = cell_number(row.roi, key)
        if number is not None:
            y[i] = number if key == COLUMN_ANGLE else to_display(number, unit)
    nothing = np.full(len(rows), np.nan)
    quantity = geometry_quantity(key, unit)
    export = f"{_GEOMETRY_EXPORT[key]} ({_ascii(quantity.split('(')[-1].rstrip(')'))})"
    return PlotColumn(key, _GEOMETRY_TITLES[key], quantity, "", ERROR_NONE, y, nothing, nothing, nothing, np.ones(len(rows), dtype=bool), export)


def _step_column(column: StepColumn, rows: Sequence[PlotRow], steps: StepTableModule, mode: str) -> PlotColumn:
    n = len(rows)
    y, sd, sem, u = (np.full(n, np.nan) for _ in range(4))
    current = np.ones(n, dtype=bool)
    for i, row in enumerate(rows):
        cell = steps.roi_cell(row.members[0], column.ref) if row.roi is not None else steps.group_cell(row.group_id, row.members, column.ref)
        if cell is None:
            continue
        number = sort_value(cell, mode)
        if number is not None:
            y[i] = number
        sd[i], sem[i], u[i], current[i] = cell.sd, cell.sem, cell.excess_u, cell.current
    if is_excess(mode):
        error = ERROR_NONE if mode == DISPLAY_EXCESS_Z else ERROR_EXCESS
    else:
        error = ERROR_SPREAD if shows_mean(mode) and column.has_sd and mode not in (DISPLAY_STD, DISPLAY_SEM) else ERROR_NONE
    quantity = step_quantity(column, mode, steps.baseline_enabled())
    export = column.export_label or f"step {column.order} ({column.title})"
    unit = f" ({column.unit})" if column.unit else ""
    export = f"{export} {column.value_word}{unit}" if not is_excess(mode) else f"{export} {_ascii(quantity)}"
    return PlotColumn(column_key(column), step_title(column), quantity, column.color or "", error, y, sd, sem, u, current, export)


def collect(model: RoiTreeModel, steps: StepTableModule | None, keys: Sequence[ColumnKey], selected: Collection[int], mode: str) -> PlotTable:
    """The plot's numbers for the selected columns `keys` and the ROI selection `selected`, rows as `mode` says."""
    rows = plot_rows(model, selected, mode)
    by_key = {column_key(c): c for c in model.step_columns()}
    columns: list[PlotColumn] = []
    notes: list[str] = []
    wanted_steps = False
    text_columns = 0
    for key in keys:
        if isinstance(key, int):
            if key in _GEOMETRY_TITLES:
                columns.append(_geometry_column(key, rows, model.unit()))
            else:
                text_columns += 1
            continue
        column = by_key.get(key)
        if column is None or steps is None:
            continue
        columns.append(_step_column(column, rows, steps, model.column_mode(column)))
        wanted_steps = True
    if text_columns:
        notes.append("#/ROIs, Label and Type hold no number to plot.")
    if mode == ROWS_GROUPS:
        if not model.is_grouped_view():
            notes.append("There are no groups to show (no ROI groups, or the table is in the Linked view).")
        elif any(isinstance(c.key, int) for c in columns):
            notes.append("A group has no position or size of its own: those columns are empty with Rows: Groups.")
    needs_rois: tuple[int, ...] = ()
    needs_groups: tuple[GroupMembers, ...] = ()
    if wanted_steps and rows:
        if mode == ROWS_GROUPS:
            groups = tuple(GroupMembers(r.group_id, r.members) for r in rows)
            needs_groups = groups if steps.count_not_current([], groups) else ()
        else:
            ids = tuple(r.members[0] for r in rows)
            needs_rois = ids if steps.count_not_current(ids, []) else ()
    return PlotTable(mode, rows, tuple(columns), tuple(notes), needs_rois, needs_groups)


# -- series: what is one line (or one set of bars) --------------------------------------------------------------------------------

COLOUR_GROUPS, COLOUR_COLUMNS = "groups", "columns"
COLOUR_MODES = (COLOUR_GROUPS, COLOUR_COLUMNS)

SYMBOLS = ("o", "s", "t", "d", "+", "x", "star", "p", "h", "t1", "t2", "t3")
"""One point shape per plotted column, so columns stay apart whatever the colour means."""
MAX_COLUMNS = len(SYMBOLS)
"""More selected columns than shapes: the first ones are drawn and the plot says so."""
COLUMN_PALETTE = ("#4f9cf9", "#f2994a", "#4ecb71", "#e06c9f", "#a78bfa", "#2ec4b6", "#e5534b", "#c9a227", "#8d99ae", "#7bc8f6", "#b5651d", "#9ccc65")
"""Colours of columns that have none of their own (the table's values; a step column keeps the plan bar's colour)."""


def column_color(column: PlotColumn, position: int) -> str:
    return column.color or COLUMN_PALETTE[position % len(COLUMN_PALETTE)]


@dataclass(frozen=True)
class Series:
    """One legend entry: a column, or one group's part of a column."""

    column: int  # position in `PlotTable.columns`
    rows: tuple[int, ...]  # positions in `PlotTable.rows`
    color: str  # the line's colour; "" = no common colour (the ROIs outside any group, or group rows: every point has its own)
    point_colors: tuple[str, ...]  # one per entry of `rows`
    key: str  # the line's name in the Manual draw order's list
    label: str  # without the number of values
    count: int  # values it holds


def series_of(table: PlotTable, positions: Sequence[int], colour: str, *, split_groups: bool) -> list[Series]:
    """The series of the columns at `positions`. Coloured by group, each column is cut into one series per group when `split_groups` (ROI rows; a histogram of group rows);
    otherwise a column is one series. A series without a single value is left out (it would be a legend entry for nothing)."""
    out: list[Series] = []
    several = len(positions) > 1
    for position in positions:
        column = table.columns[position]
        parts: dict[tuple[str, str], list[int]] = {}
        if colour == COLOUR_GROUPS and split_groups:
            for i, row in enumerate(table.rows):
                parts.setdefault((row.group_name, row.group_color), []).append(i)
        else:
            parts[("", "")] = list(range(len(table.rows)))
        for (name, group_color), indices in parts.items():
            count = int(np.count_nonzero(np.isfinite(column.y[indices]))) if indices else 0
            if not count:
                continue
            if colour == COLOUR_COLUMNS:
                line = column_color(column, position)
                points = (line,) * len(indices)
                label = column.title
            else:
                line = group_color
                points = tuple(table.rows[i].color for i in indices) if not group_color else (group_color,) * len(indices)
                if name:
                    label = f"{column.title} · {name}" if several else name
                else:
                    label = f"{column.title} · no group" if len(parts) > 1 else column.title
            key = f"{column.title}|{name}" if name else column.title
            out.append(Series(position, tuple(indices), line, points, key, label, count))
    return out


# -- histogram ----------------------------------------------------------------------------------------------------------------------

AUTO_BINS = 0
AUTO_BIN_LIMITS = (5, 60)


def bin_edges(values: np.ndarray, bins: int = AUTO_BINS) -> np.ndarray | None:
    """The edges of a histogram of the finite `values`, from the lowest to the highest; None with no value. `bins` is the number of bins; `AUTO_BINS`: the
    Freedman-Diaconis rule (bin width from the middle half of the data, so one outlier does not widen every bin), kept within `AUTO_BIN_LIMITS`."""
    finite = np.asarray(values, dtype=np.float64)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return None
    low, high = float(finite.min()), float(finite.max())
    if not high > low:
        low, high = low - 0.5, high + 0.5
    if bins <= AUTO_BINS:
        quarter, three_quarters = np.percentile(finite, (25.0, 75.0))
        width = 2.0 * float(three_quarters - quarter) / finite.size ** (1.0 / 3.0)
        bins = math.ceil((high - low) / width) if width > 0 else AUTO_BIN_LIMITS[0]
        bins = min(max(bins, AUTO_BIN_LIMITS[0]), AUTO_BIN_LIMITS[1])
    return np.linspace(low, high, int(bins) + 1)


def bin_index(values: np.ndarray, edges: np.ndarray) -> np.ndarray:
    """The bin of every value, as `numpy.histogram` counts them (the last bin holds its upper edge); -1 for a value that is NaN or outside the edges."""
    v = np.asarray(values, dtype=np.float64)
    index = np.searchsorted(edges, v, side="right") - 1
    index[v == edges[-1]] = len(edges) - 2
    inside = np.isfinite(v) & (v >= edges[0]) & (v <= edges[-1])
    return np.where(inside, index, -1)


def summary(values: np.ndarray) -> tuple[int, float, float, float]:
    """``(n, mean, median, SD)`` of the finite values (NaN where there are too few)."""
    finite = np.asarray(values, dtype=np.float64)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return 0, math.nan, math.nan, math.nan
    sd = float(finite.std(ddof=1)) if finite.size > 1 else math.nan
    return int(finite.size), float(finite.mean()), float(np.median(finite)), sd
