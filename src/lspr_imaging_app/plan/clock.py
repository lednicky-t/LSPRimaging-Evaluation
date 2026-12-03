"""Where the experiment steps are placed: in time, or counted in cubes (2026-12-03). Pure, no Qt, no files.

A dataset with image timestamps places its steps in unix milliseconds. A dataset without any has no times, so its steps are counted in cubes: on this *cube clock*
cube ``c`` covers the positions ``[c * CUBE_TICK, (c + 1) * CUBE_TICK)``. Everything that works with positions (the edits, the snapping, which cubes belong to a
step, the time <-> x map) is then the same code for both. The step fields and functions keep their ``unix_ms`` names; on the cube clock read them as positions.

**A position on the cube clock is not a time**: nothing may print it as seconds or a date (`EffectiveStep.duration_text`), and a saved step holds cube numbers
(``start_cube`` / ``end_cube``, `plan/state.py`). A step saved in cubes whose dataset has timestamps later is placed at those cubes' start times (`PlanClock.boundary`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

CUBE_TICK = 1000  # positions per cube on the cube clock


def cube_position(cube: int) -> int:
    """The position at which cube `cube` starts on the cube clock."""
    return int(cube) * CUBE_TICK


def cube_at(position: float) -> int:
    """The cube number whose start is at `position` on the cube clock (a step's edges are always on one)."""
    return int(round(float(position) / CUBE_TICK))


@dataclass(frozen=True, eq=False)  # compared by identity: one is made per dataset
class PlanClock:
    cubes: np.ndarray  # int64, the dataset's cube numbers, ascending
    starts: np.ndarray  # float64, each cube's start position (unix ms, or the cube clock's); NaN where a cube has no time
    end: int | None  # just after the last cube: where a step that runs to the end of the data ends
    by_cube: bool  # True: the cube clock (the dataset has no timestamps)

    @classmethod
    def counting_cubes(cls, cubes: Sequence[int]) -> "PlanClock":
        numbers = np.unique(np.asarray(cubes, dtype=np.int64))
        end = cube_position(int(numbers[-1]) + 1) if numbers.size else None
        return cls(numbers, numbers.astype(np.float64) * CUBE_TICK, end, True)

    @classmethod
    def timed(cls, cubes: Sequence[int], start_unix_ms: Sequence[float | None], end_unix_ms: int) -> "PlanClock":
        numbers = np.asarray(cubes, dtype=np.int64)
        starts = np.array([np.nan if v is None else float(v) for v in start_unix_ms], dtype=np.float64)
        order = np.argsort(numbers, kind="stable")
        return cls(numbers[order], starts[order], int(end_unix_ms), False)

    def _index(self, cube: int) -> int | None:
        at = int(np.searchsorted(self.cubes, int(cube)))
        return at if at < self.cubes.size and self.cubes[at] == int(cube) else None

    def start(self, cube: int) -> int | None:
        """The position at which cube `cube` starts (None: not a cube of the dataset, or one without a time)."""
        at = self._index(cube)
        return None if at is None or not np.isfinite(self.starts[at]) else int(self.starts[at])

    def spans(self, cubes: Sequence[int]) -> tuple[np.ndarray, np.ndarray]:
        """(first, last) position inside each cube, two ``float64`` arrays in the order of `cubes`, NaN for a cube the dataset has not: on the cube clock a cube fills its
        whole tick. (A timed clock knows only the starts; the dataset has the frame times.)"""
        if not self.by_cube:
            raise ValueError("the frame times of a timed dataset come from the dataset")
        first = np.array([np.nan if self._index(c) is None else float(cube_position(c)) for c in cubes], dtype=np.float64)
        return first, first + (CUBE_TICK - 1)

    def boundary(self, cube: int) -> int | None:
        """The position of the step edge in front of cube number `cube`: the start of the first cube from `cube` on that has a time, else the end of the data."""
        if self.by_cube:
            return cube_position(cube)
        for at in range(int(np.searchsorted(self.cubes, int(cube))), self.cubes.size):
            if np.isfinite(self.starts[at]):
                return int(self.starts[at])
        return self.end
