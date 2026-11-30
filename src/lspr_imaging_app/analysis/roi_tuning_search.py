"""ROI position tuning by a **compass search** instead of a full lattice (2026-11-30). Pure numpy: no Qt, no files; the scan, the fits and the ranking are passed in.

Why. A 9 x 9 lattice scans 81 positions per ROI although the objective over the positions is a smooth, single-peaked bowl (measured on 12 ROIs of the real LbL
dataset, ``docs/roi_position_tuning_search_study_2026-11-30.md``). A compass search looks at a 3 x 3 block of positions around where the ROI is now, moves to the best of
what it has seen, and when the best is the middle of the block, halves the step and looks again: 4 px, 2 px, 1 px. Replayed on the real surface it picked the
lattice's position for 10 of 12 ROIs and was within 1 % of its objective for all of them, with 20 positions per ROI instead of 81.

How it fits the rest. Each ROI follows its **own** path, so one scan "slot" holds a different shift per ROI (``roi_tuning.shifted_roi_set_each``); the scan of every slot is
the ordinary lattice scan (``roi_tuning_run.scan_slots``: every frame read once, reduced in every slot), so a position's numbers are bit-identical to what a lattice trial
gives at that position (pinned by a test). The passes are sequential (the next positions depend on the last result): that is the price, and the reason a search is about
2x, not 4x, faster for a dozen ROIs. A finished search is an ordinary result: the positions any ROI visited, with NaN / "not scanned" where a ROI did not go.

* :class:`CompassSettings` - the steps and limits.
* :class:`CompassWalk` - one ROI's walk; knows nothing but the grid and which position is best now.
* :func:`run_compass_search` - the loop over passes, for all ROIs together.
"""

from __future__ import annotations

import copy
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from ..applog.events import log_event
from ..progress import Cancelled

logger = logging.getLogger(__name__)

Cell = tuple[int, int]  # a position on the grid of the finest step: (ix, iy), (0, 0) = where the ROI is

MAX_PASSES = 40  # a guard against a walk that never ends; a real walk is 3 to 6 passes


@dataclass(frozen=True)
class CompassSettings:
    """``finest_step_px``: the resolution of the answer (the lattice pitch of the other method). The first block is ``start_factor`` times that, then half, ... down to
    the finest step: 4, 2, 1 px for 1 px / factor 4. ``max_range_px``: a ROI is never tried further than this from where it is (per axis), so a ramp cannot walk it away;
    a ROI whose best position is on that limit is reported (the peak may lie further out). ``max_moves_per_stage``: how often a ROI may move at one step size."""

    finest_step_px: float = 1.0
    start_factor: int = 4
    max_range_px: float = 16.0
    max_moves_per_stage: int = 8

    @classmethod
    def for_pitch(cls, finest_step_px: float, *, start_step_px: float = 4.0, max_range_px: float = 16.0) -> CompassSettings:
        """The settings for a finest step of ``finest_step_px``: the first block is about ``start_step_px`` wide (rounded to a power-of-two multiple of the finest step), so 4 px gives
        the steps 4, 2, 1 px for a 1 px pitch and 4, 2 px for a 2 px pitch. Measured on the real data (2026-11-30): an 8 px first block visited positions far from every peak
        and cost 30 positions per ROI against 20."""
        factor = 1
        while factor * 2 * finest_step_px <= start_step_px * 1.0000001:
            factor *= 2
        return cls(finest_step_px=finest_step_px, start_factor=factor, max_range_px=max_range_px)

    def __post_init__(self) -> None:
        if not (np.isfinite(self.finest_step_px) and self.finest_step_px > 0):
            raise ValueError(f"the finest step must be a positive number of pixels, not {self.finest_step_px}")
        if self.start_factor < 1 or self.start_factor & (self.start_factor - 1):
            raise ValueError(f"the start factor must be a power of two (1, 2, 4, ...), not {self.start_factor}")
        if self.max_range_px < self.finest_step_px:
            raise ValueError("the range limit must be at least one finest step")

    @property
    def stages(self) -> tuple[int, ...]:
        """Step sizes in units of the finest step: (4, 2, 1) for the default. A step larger than the range limit is left out (its block would lie outside the range)."""
        out, factor = [], self.start_factor
        while factor >= 1:
            if factor <= self.limit:
                out.append(factor)
            factor //= 2
        return tuple(out)

    @property
    def limit(self) -> int:
        """Furthest cell from the centre along an axis, in units of the finest step."""
        return int(np.floor(self.max_range_px / self.finest_step_px + 1e-9))

    def offset_px(self, cell: Cell) -> tuple[float, float]:
        return cell[0] * self.finest_step_px, cell[1] * self.finest_step_px


class CompassWalk:
    """One ROI's compass walk on the grid of the finest step. Ask :meth:`next_positions` with the best position found so far; it answers with the positions still to try."""

    def __init__(self, settings: CompassSettings) -> None:
        self._settings = settings
        self._stage = 0
        self._moves = 0
        self.centre: Cell = (0, 0)
        self.visited: set[Cell] = set()
        self.done = False
        self._started = False
        self.last_step = settings.stages[0]
        """Step size (units of the finest step) of the block last returned by :meth:`next_positions`: the scale of the neighbourhood the walk is deciding in."""

    def next_positions(self, best: Cell | None) -> list[Cell]:
        """The not-yet-tried cells of the next 3 x 3 block, nearest the centre first; empty when the walk is over. ``best``: the best cell among those tried (None = none can be ranked,
        which ends the walk: there is nothing to follow). The first call (nothing tried yet) ignores it."""
        if self.done:
            return []
        if self._started:
            if best is None:
                self.done = True
                return []
            self._decide(best)
        while not self.done:
            new = self._new_in_block()
            if new:
                self.last_step = self._settings.stages[self._stage]
                self._started = True
                self.visited.update(new)
                return new
            self._end_stage()  # the whole block was tried already: nothing to learn at this step size
        return []

    def _decide(self, best: Cell) -> None:
        if best == self.centre or self._moves >= self._settings.max_moves_per_stage:
            self._end_stage()
        else:
            self.centre = best
            self._moves += 1

    def _end_stage(self) -> None:
        self._stage += 1
        self._moves = 0
        if self._stage >= len(self._settings.stages):
            self.done = True

    def _new_in_block(self) -> list[Cell]:
        step, limit = self._settings.stages[self._stage], self._settings.limit
        cx, cy = self.centre
        block = [(cx + dx * step, cy + dy * step) for dy in (-1, 0, 1) for dx in (-1, 0, 1)]
        block.sort(key=lambda c: (abs(c[0] - cx) + abs(c[1] - cy), c))
        return [c for c in block if c not in self.visited and abs(c[0]) <= limit and abs(c[1]) <= limit]


WINDOW_STEPS = 2.0
"""The neighbourhood a ROI's objective is judged in, in steps of the block the walk last looked at (Chebyshev distance from the walk's centre)."""


def inside_window(offsets: np.ndarray, centres_px: np.ndarray, radius_px: np.ndarray) -> np.ndarray:
    """``bool [position, roi]``: the position lies within ``radius_px[roi]`` (per axis) of the ROI's centre ``centres_px[roi]``."""
    offsets = np.asarray(offsets, dtype=np.float64)
    centres, radius = np.asarray(centres_px, dtype=np.float64), np.asarray(radius_px, dtype=np.float64)
    inside = np.abs(offsets[:, None, 0] - centres[None, :, 0]) <= radius[None, :] + 1e-9
    inside &= np.abs(offsets[:, None, 1] - centres[None, :, 1]) <= radius[None, :] + 1e-9
    return inside


def windowed(obj, centres_px: np.ndarray, radius_px: np.ndarray):
    """``obj`` (``LatticeObjectives``) with every number of a ROI left out (NaN) at the positions farther than ``radius_px[roi]`` from ``centres_px[roi]`` (``[roi, 2]``).

    Why. The default objective ``snr_smooth`` divides by a noise that is a quadratic fitted over *all* the positions given. A search that has walked far has visited positions with
    several times the noise of the best ones, which a quadratic cannot follow: measured on the real data (ROI 20, 2026-11-30) the smoothed noise at the best position came out
    16 % too high and the walk stopped 6 px short of the lattice's best. The noise of a position is a local property, so each ROI is judged on its own neighbourhood. Every
    objective works on these arrays, so any of them can be used (a position outside the window simply has no value)."""
    inside = inside_window(obj.offsets, centres_px, radius_px)
    out = copy.copy(obj)
    for name, value in vars(obj).items():
        if isinstance(value, np.ndarray) and value.dtype.kind == "f" and value.shape == inside.shape:
            object.__setattr__(out, name, np.where(inside, value, np.nan))
    return out


@dataclass
class SearchOutcome:
    """What a search leaves, arrays over the positions any ROI visited (``positions`` rows, (0, 0) among them): ``mean``, ``std``, ... ``[position, cube, roi, wavelength, side]``
    as in a matrix, ``traces`` ``[position, roi, cube]``, ``visited`` ``bool [position, roi]``; entries a ROI did not visit hold NaN / 0."""

    offsets: np.ndarray
    mean: np.ndarray
    std: np.ndarray
    n_valid: np.ndarray
    n_nominal: np.ndarray
    n_masked: np.ndarray
    traces: np.ndarray
    visited: np.ndarray
    at_limit: np.ndarray
    centres_px: np.ndarray  # float64 [roi, 2]: where each walk ended
    window_px: np.ndarray  # float64 [roi]: the radius it judged its last block in
    passes: int
    slots: int
    busy: dict[str, float]


ScanFn = Callable[[np.ndarray, int, "Callable[[float, str], None] | None", np.ndarray], "object"]
"""``scan(offsets_px[slot, roi, 2], pass_number, progress, active[roi]) -> object`` (only the ``active`` ROIs need numbers: the others have finished, and their spare slots are ignored) with arrays ``mean, std, n_valid, n_nominal, n_masked`` ``[slot, cube, roi, wl, side]`` and ``seconds``."""
TracesFn = Callable[[object, np.ndarray], np.ndarray]
"""``traces(scanned, real[slot, roi]) -> float64 [slot, roi, cube]`` (NaN where ``real`` is False)."""
ObjectivesFn = Callable[[np.ndarray, np.ndarray], object]
"""``objectives(traces[position, roi, cube], offsets_px[position, 2]) -> LatticeObjectives``."""
BestFn = Callable[[object], np.ndarray]
"""``best(objectives) -> int [roi]``: the row of each ROI's best position, -1 = none (the ranking's ``best``)."""


def run_compass_search(
    n_rois: int,
    n_cubes: int,
    n_wavelengths: int,
    settings: CompassSettings,
    *,
    scan: ScanFn,
    traces: TracesFn,
    objectives: ObjectivesFn,
    best: BestFn,
    progress: Callable[[float, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> SearchOutcome:
    """Search the best position of ``n_rois`` ROIs together. Each pass: every ROI that is not finished names the cells it still wants (``CompassWalk``), the pass scans them in as
    many slots as the most demanding ROI needs (a ROI with fewer sits at its own centre in the spare slots and the result is ignored), the new positions are fitted, and all
    objectives are recomputed over everything visited so far; that decides each ROI's next block. Raises :class:`~..progress.Cancelled` when ``cancelled()`` says so."""
    started = time.perf_counter()
    walks = [CompassWalk(settings) for _ in range(n_rois)]
    rows: dict[Cell, int] = {}  # union row of a cell: the positions any ROI visited, in order of discovery
    cell_of_row: list[Cell] = []
    shape = (0, n_cubes, n_rois, n_wavelengths, 2)
    mean, std = np.full(shape, np.nan), np.full(shape, np.nan)
    n_valid, n_nominal, n_masked = (np.zeros(shape, dtype=np.uint32) for _ in range(3))
    trace_rows = np.full((0, n_rois, n_cubes), np.nan)
    visited = np.zeros((0, n_rois), dtype=bool)
    busy: dict[str, float] = {}
    best_cell: list[Cell | None] = [None] * n_rois
    passes = slots_total = 0

    def row_of(cell: Cell) -> int:
        nonlocal mean, std, n_valid, n_nominal, n_masked, trace_rows, visited
        if cell not in rows:
            rows[cell] = len(cell_of_row)
            cell_of_row.append(cell)
            grow = (1, n_cubes, n_rois, n_wavelengths, 2)
            mean = np.concatenate([mean, np.full(grow, np.nan)])
            std = np.concatenate([std, np.full(grow, np.nan)])
            n_valid, n_nominal, n_masked = (np.concatenate([a, np.zeros(grow, dtype=np.uint32)]) for a in (n_valid, n_nominal, n_masked))
            trace_rows = np.concatenate([trace_rows, np.full((1, n_rois, n_cubes), np.nan)])
            visited = np.concatenate([visited, np.zeros((1, n_rois), dtype=bool)])
        return rows[cell]

    while passes < MAX_PASSES:
        if cancelled is not None and cancelled():
            raise Cancelled()
        wanted = [walk.next_positions(best_cell[i]) for i, walk in enumerate(walks)]
        n_slots = max((len(w) for w in wanted), default=0)
        if n_slots == 0:
            break
        offsets = np.zeros((n_slots, n_rois, 2))  # a spare slot: the ROI stays where it is
        real = np.zeros((n_slots, n_rois), dtype=bool)
        for i, cells in enumerate(wanted):
            for k, cell in enumerate(cells):
                offsets[k, i] = settings.offset_px(cell)
                real[k, i] = True
        passes += 1
        slots_total += n_slots
        active = sum(1 for w in wanted if w)
        low, high = (passes - 1) / (len(settings.stages) + 2), passes / (len(settings.stages) + 2)  # the pass count is not known in advance: an estimate that never reaches 1
        pass_progress = None if progress is None else (lambda f, m, a=low, b=high, n=passes, s=n_slots: progress(a + (b - a) * f, f"pass {n}: {s} positions, {m}"))
        scanned = scan(offsets, passes, pass_progress, real.any(axis=0))
        for name, seconds in getattr(scanned, "seconds", {}).items():
            busy[name] = busy.get(name, 0.0) + seconds
        fitted = traces(scanned, real)
        for i, cells in enumerate(wanted):
            for k, cell in enumerate(cells):
                u = row_of(cell)
                mean[u, :, i], std[u, :, i] = scanned.mean[k, :, i], scanned.std[k, :, i]
                n_valid[u, :, i], n_nominal[u, :, i], n_masked[u, :, i] = scanned.n_valid[k, :, i], scanned.n_nominal[k, :, i], scanned.n_masked[k, :, i]
                trace_rows[u, i] = fitted[k, i]
                visited[u, i] = True
        union_offsets = np.array([settings.offset_px(c) for c in cell_of_row], dtype=np.float64)
        centres = np.array([settings.offset_px(w.centre) for w in walks], dtype=np.float64)
        radius = np.array([WINDOW_STEPS * w.last_step * settings.finest_step_px for w in walks], dtype=np.float64)
        picked = np.asarray(best(windowed(objectives(trace_rows, union_offsets), centres, radius)))
        best_cell = [cell_of_row[int(r)] if r >= 0 else None for r in picked]
        log_event(logger, "tuning.search_pass", logging.INFO, search_pass=passes, slots=n_slots, rois_active=active, positions=len(cell_of_row), seconds=round(time.perf_counter() - started, 2))
    if passes >= MAX_PASSES:
        raise RuntimeError(f"the search did not finish in {MAX_PASSES} passes")
    if (0, 0) not in rows:
        raise RuntimeError("the search never looked at the ROIs' current centres")
    limit = settings.limit
    at_limit = np.array([c is not None and (abs(c[0]) == limit or abs(c[1]) == limit) for c in best_cell])
    union_offsets = np.array([settings.offset_px(c) for c in cell_of_row], dtype=np.float64)
    centres = np.array([settings.offset_px(w.centre) for w in walks], dtype=np.float64)
    radius = np.array([WINDOW_STEPS * settings.finest_step_px for _ in walks], dtype=np.float64)  # the finest step's neighbourhood: where the final choice is made
    return SearchOutcome(union_offsets, mean, std, n_valid, n_nominal, n_masked, trace_rows, visited, at_limit, centres, radius, passes, slots_total, busy)
