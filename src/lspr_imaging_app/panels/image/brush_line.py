"""A straight-line brush stroke being placed (the selection brush in its Straight lines kind, `image_tools/brush_stroke.BrushKind.LINES`).

The first click sets the start, each further click adds a corner, and the line follows the pointer from the last corner (the rubber band).
Ctrl puts the next segment on a direction in steps of 15 degrees (`snap_to_angle`, relative to the last corner). Backspace takes the last corner
back. The finished corners are one polyline, painted by `stroke_region` like a freehand stroke, as one undo step. How the line combines with
the selection (`how`) is fixed by the first click (the mode picker, or Shift / Alt held then), as for a drag.

Plain Python, no Qt: `AreaSelectionTool` owns one while a line is placed, draws its preview and commits it.
"""

from __future__ import annotations

from ...image_tools.brush_stroke import snap_to_angle

Point = tuple[float, float]


class BrushLine:
    def __init__(self, start: Point, how: str) -> None:
        self.how = how
        self._corners: list[Point] = [(float(start[0]), float(start[1]))]
        self._pointer: Point | None = None  # where the next corner would go (already snapped when Ctrl was down)

    def corners(self) -> list[Point]:
        return list(self._corners)

    def _placed(self, x: float, y: float, snap: bool) -> Point:
        point = (float(x), float(y))
        return snap_to_angle(self._corners[-1], point) if snap else point

    def follow(self, x: float, y: float, snap: bool = False) -> Point:
        """The pointer moved to ``(x, y)``: the rubber band ends there (on a 15-degree direction with `snap`). Returns where it ends."""
        self._pointer = self._placed(x, y, snap)
        return self._pointer

    def add_corner(self, x: float, y: float, snap: bool = False) -> None:
        """A click: a corner at ``(x, y)`` (snapped as `follow`). A click on the last corner adds nothing (it would be a segment of no length)."""
        point = self._placed(x, y, snap)
        if point != self._corners[-1]:
            self._corners.append(point)
        self._pointer = point

    def remove_last(self) -> bool:
        """Backspace: take the last corner back. Returns False when only the start is left (nothing to take back: the caller drops the line)."""
        if len(self._corners) <= 1:
            return False
        self._corners.pop()
        return True

    def preview_points(self) -> list[Point]:
        """The polyline the canvas shows: the corners, then the pointer."""
        if self._pointer is None or self._pointer == self._corners[-1]:
            return list(self._corners)
        return [*self._corners, self._pointer]
