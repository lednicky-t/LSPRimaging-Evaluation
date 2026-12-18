"""ROI order helpers. Pure: no Qt, no ROI objects, only ids.

A ROI's id is its place in the list (1..N). Reordering means choosing which
ROI sits at which place, so every reorder is a *permutation of the ids*.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence


def move_block(order: Sequence[int], moved: Collection[int], target_index: int) -> list[int]:
    """Move the ids in ``moved`` (which keep their order relative to each
    other) so that the block starts at ``target_index``.

    ``target_index`` counts in the list *with the moved ids taken out*, so 0
    puts the block first and ``len(order) - len(moved)`` puts it last; a value
    outside that range is clamped. Ids in ``moved`` that are not in ``order``
    are ignored.

    Moving a single id up one place is ``target_index = its index - 1``; down
    one place is ``its index + 1``."""
    moving = set(moved)
    block = [item for item in order if item in moving]
    rest = [item for item in order if item not in moving]
    index = max(0, min(int(target_index), len(rest)))
    return rest[:index] + block + rest[index:]


def renumbering(new_order: Sequence[int], slots: Sequence[int]) -> dict[int, int]:
    """``{old_id: new_id}`` for putting ROIs in ``new_order`` into the id
    ``slots`` (ascending), position by position. The ROI at position j of
    ``new_order`` takes ``slots[j]``."""
    if len(new_order) != len(slots):
        raise ValueError("new_order and slots must be the same length")
    return {old_id: new_id for old_id, new_id in zip(new_order, slots)}


def grid_lines(
    ids: Sequence[int], xy: Sequence[tuple[float, float]], bands_px: Sequence[float], *, column_major: bool = False
) -> list[list[int]]:
    """The rows of an array (or, with ``column_major``, its columns), each as a list of ids in reading order:
    rows left to right and top row first, columns top to bottom and left column first.

    ``xy[i]`` is the position of ``ids[i]`` (pixels, y pointing down) and ``bands_px[i]`` its own tolerance
    (`grid_bands_px`: about 0.75 of the ROI's width across the line). A ROI joins the row (column) whose mean y (x)
    lies within the mean of its own band and the line's band, so a slightly uneven array still sorts into its rows.
    Per ROI (2026-12-18), not one band for all: a narrow, tall stripe rectangle is far narrower across a column than
    its diagonal, and thin reference rectangles in the gaps between stripes must not join the stripe next to them."""
    if not (len(ids) == len(xy) == len(bands_px)):
        raise ValueError("ids, xy and bands_px must be the same length")
    major, minor = (0, 1) if column_major else (1, 0)  # row-major groups by y, orders inside by x
    entries = sorted(zip(ids, xy, (float(b) for b in bands_px)), key=lambda e: (e[1][major], e[1][minor], e[0]))
    groups: list[list[tuple[int, tuple[float, float], float]]] = []
    centres: list[float] = []
    bands: list[float] = []
    for entry in entries:
        value, band = float(entry[1][major]), entry[2]
        best, best_distance = -1, float("inf")
        for index, centre in enumerate(centres):
            distance = abs(value - centre)
            if distance < best_distance:
                best, best_distance = index, distance
        if best >= 0 and best_distance <= 0.5 * (band + bands[best]):
            line = groups[best]
            line.append(entry)
            centres[best] = sum(float(e[1][major]) for e in line) / len(line)
            bands[best] = sum(e[2] for e in line) / len(line)
        else:
            groups.append([entry])
            centres.append(value)
            bands.append(band)
    order = sorted(range(len(groups)), key=lambda i: centres[i])
    return [[roi_id for roi_id, _xy, _band in sorted(groups[i], key=lambda e: (e[1][minor], e[0]))] for i in order]


def order_by_grid(
    ids: Sequence[int], xy: Sequence[tuple[float, float]], bands_px: Sequence[float], *, column_major: bool = False
) -> list[int]:
    """``ids`` in reading order of an array (see `grid_lines`): row by row, or column by column. The first id is
    always the top-left ROI."""
    return [roi_id for line in grid_lines(ids, xy, bands_px, column_major=column_major) for roi_id in line]


def order_by_grid_from_corner(
    ids: Sequence[int],
    xy: Sequence[tuple[float, float]],
    bands_px: Sequence[float],
    *,
    by: str = "rows",
    from_right: bool = False,
    from_bottom: bool = False,
) -> list[int]:
    """``ids`` in the order a numbering of the array visits them (2026-11-25, the Array "Numbering" picker): ``by`` "rows" or "columns", starting at the top-left
    corner, or at the right (``from_right``) and / or bottom (``from_bottom``) one. The lines (rows or columns) are found as in `grid_lines`; ``from_bottom`` (rows) /
    ``from_right`` (columns) says which line comes first, the other flag which end each line is read from. With the defaults this is `order_by_grid`."""
    if by not in ("rows", "columns"):
        raise ValueError(f"numbering is by 'rows' or 'columns', not {by!r}")
    columns = by == "columns"
    lines = grid_lines(ids, xy, bands_px, column_major=columns)  # rows: top row first, each left to right; columns: left column first, each top to bottom
    reverse_lines, reverse_within = (from_right, from_bottom) if columns else (from_bottom, from_right)
    if reverse_lines:
        lines = lines[::-1]
    if reverse_within:
        lines = [line[::-1] for line in lines]
    return [roi_id for line in lines for roi_id in line]


def grid_bands_px(widths_px: Sequence[float]) -> list[float]:
    """The ``bands_px`` for `grid_lines`: 0.75 of each ROI's width across the line (`roi_shapes.axis_extent`: its
    width in x when finding columns, its height in y when finding rows; a circle's diameter either way), at least
    5 px. 0.75 stays under the pitch of touching ROIs and above the scatter of a slightly uneven array."""
    return [max(0.75 * float(width), 5.0) if width else 5.0 for width in widths_px]
