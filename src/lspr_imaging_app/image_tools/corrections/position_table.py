"""The position correction that is applied: one rigid shift per cube, snapped to a grid (2026-12-06). Pure (no Qt).

Made from a position check (`image_tools/position/`, per-cube medians: `analysis/position_summary.cube_position`), and saved **in the session**
(schema 1.22), because the check's own file (`analysis/position.h5`) is replaced by the next check while scan results depend on what was applied.

Why one shift per cube (`docs/corrections_unification_plan_2026-12-06.md` sections 11-13): on the LbL recording the scatter between the wavelengths
of a cube was measurement noise (~0.03 px), not movement, so a per-frame shift would add it to every frame; the median of a cube is good to ~0.006 px.

**Matrix** of a cube: the rigid motion ``q = R(angle) (p - o) + o + t`` (``o`` the image centre; `rigid.rigid_matrix`), "position-reference pixel ->
frame pixel" in processed image space, the same direction as the chromatic correction's matrices. ``t`` and ``angle`` are **snapped**: ``t`` to
multiples of ``q_px``, the angle to multiples of ``q_px / r`` (``r`` the half diagonal), so no pixel moves by more than about ``q_px / 2`` from
the measured position. Snapping lets many cubes share one ROI pixel layout (the scan builds one per distinct matrix).

**Masks** move by the shift rounded to whole pixels only (`mask_offset`); rotation is left out for them (on LbL < 0.05 px at the corner).
Maintainer decision 2026-12-06: per-frame mask warps took 12 GB on 444 cubes.

**Cubes without a measurement** (the check measures one frame in N) are interpolated linearly in time between measured neighbours (in cube order
when the dataset has no frame times), and held at the nearest measured value beyond the first / last. If the chromatic correction was fitted on
another cube ``k`` than the position reference, the table is re-based on ``k`` (``P'(c) = P(c) o P(k)^-1``) so that cube ``k`` is not moved.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from ..position.rigid import rigid_matrix

DEFAULT_Q_PX = 0.05
"""Grid of the applied shift (maintainer, 2026-12-06: 0.05 px is good enough; ~4 pm of peak position at the LbL sensitivity)."""


@dataclass(frozen=True)
class PositionTable:
    """The applied position correction of a dataset. Arrays are per entry of ``cubes`` (ascending), read-only."""

    cubes: np.ndarray  # int
    shift_px: np.ndarray  # [cube, (x, y)], snapped
    angle_rad: np.ndarray  # [cube], snapped
    shape: tuple[int, int]  # (height, width) of the processed planes the check measured
    reference_cube: int  # the cube the check measured against
    base_cube: int  # the cube that is not moved (the chromatic correction's cube; usually = reference_cube)
    q_px: float
    engine_version: int  # `image_tools.position.engine.ALGORITHM_VERSION` of the check it came from
    measured_at_utc: str  # `created_at_utc` of that check's result

    @property
    def centre(self) -> tuple[float, float]:
        return (self.shape[1] - 1) / 2.0, (self.shape[0] - 1) / 2.0

    def _index(self, cube: int) -> int | None:
        i = int(np.searchsorted(self.cubes, int(cube)))
        return i if i < self.cubes.size and int(self.cubes[i]) == int(cube) else None

    def matrix(self, cube: int) -> np.ndarray | None:
        """The 2x3 matrix of ``cube``; None for a cube the table does not hold (no correction)."""
        i = self._index(cube)
        if i is None:
            return None
        return rigid_matrix((float(self.shift_px[i, 0]), float(self.shift_px[i, 1])), float(self.angle_rad[i]), self.centre)

    def mask_offset(self, cube: int) -> tuple[int, int]:
        """The whole-pixel (x, y) shift masks follow in ``cube``; (0, 0) for a cube the table does not hold."""
        i = self._index(cube)
        if i is None:
            return 0, 0
        return int(np.rint(self.shift_px[i, 0])), int(np.rint(self.shift_px[i, 1]))

    def largest_shift_px(self) -> float:
        """The largest movement of any pixel the table applies (shift plus rotation at the corner)."""
        if not self.cubes.size:
            return 0.0
        r = math.hypot(*self.centre)
        return float(np.max(np.hypot(self.shift_px[:, 0], self.shift_px[:, 1]) + np.abs(self.angle_rad) * r))

    def distinct_matrices(self) -> int:
        """How many different matrices the table holds (each costs one ROI layout per wavelength in the scan)."""
        return int(np.unique(np.column_stack([self.shift_px, self.angle_rad[:, None]]), axis=0).shape[0]) if self.cubes.size else 0

    def following_geometry(self, change_xy: np.ndarray, processed_shape: tuple[int, int]) -> PositionTable:
        """The same table after a rotation, flip or crop (2026-12-16, `docs/image_tools_tab_audit_2026-12-16.md`): every cube's motion
        ``P`` becomes ``G P G^-1`` (``change_xy``: old -> new processed pixel, a rotation and / or flip plus a shift), written again as
        "rotate about the new image centre, then shift". Exact; the pure-math pieces:

        - the angle keeps its value under a rotation and changes sign under a flip (``M R M^-1`` for an orthogonal ``M``);
        - the shift turns with the image (``M t``), plus what moving the rotation's centre to the new image centre needs:
          ``(R' - I)(o' - G o)`` (zero without a rotation in the table, tiny with one: ~1e-4 rad x the centre's move).

        The result is **not snapped** again to ``q_px``: snapping would move each cube by up to ``q_px / 2`` for nothing, and equal cubes stay
        equal, so the scan's shared ROI layouts (`distinct_matrices`) are unchanged. ``shape`` becomes ``processed_shape``."""
        g = np.asarray(change_xy, dtype=np.float64)[:2, :3]
        linear, offset = g[:, :2], g[:, 2]
        mirrored = float(np.linalg.det(linear)) < 0.0
        angle = -self.angle_rad if mirrored else self.angle_rad.copy()
        height, width = int(processed_shape[0]), int(processed_shape[1])
        old_centre = np.asarray(self.centre, dtype=np.float64)
        new_centre = np.array([(width - 1) / 2.0, (height - 1) / 2.0])
        moved_centre = linear @ old_centre + offset  # where the old rotation centre lands in the new image
        lever = new_centre - moved_centre
        c, s = np.cos(angle), np.sin(angle)
        # (R' - I) @ lever for every cube at once
        recentre = np.column_stack([(c - 1.0) * lever[0] - s * lever[1], s * lever[0] + (c - 1.0) * lever[1]])
        shift = self.shift_px @ linear.T + recentre
        return _frozen(PositionTable(
            self.cubes.copy(), shift, angle, (height, width), self.reference_cube, self.base_cube, self.q_px, self.engine_version,
            self.measured_at_utc,
        ))

    def rebased(self, base_cube: int) -> PositionTable:
        """The same table with ``base_cube`` as the cube that is not moved (2026-12-16, maintainer decision D1(a) of
        `docs/corrections_tab_audit_2026-12-16.md`): the chromatic correction was run again on another cube. ``P'(c) = P(c) o P(k)^-1``, the
        algebra `build_table` uses: angle ``a_c - a_k``, shift ``t_c - R(a_c - a_k) t_k``. Exact on the stored values; **not snapped** again
        (as `following_geometry`: equal cubes stay equal, cube ``k`` becomes exactly the identity). ``self`` when ``base_cube`` is already
        the base or is not a cube of the table (then no cube can be held still, as in `build_table`)."""
        base = int(base_cube)
        k = self._index(base)
        if base == self.base_cube or k is None:
            return self
        bx, by, ba = float(self.shift_px[k, 0]), float(self.shift_px[k, 1]), float(self.angle_rad[k])
        d = self.angle_rad - ba
        cos, sin = np.cos(d), np.sin(d)
        shift = np.column_stack([self.shift_px[:, 0] - (cos * bx - sin * by), self.shift_px[:, 1] - (sin * bx + cos * by)])
        shift[k], d = (0.0, 0.0), d.copy()
        d[k] = 0.0
        return _frozen(PositionTable(
            self.cubes.copy(), shift, d, self.shape, self.reference_cube, base, self.q_px, self.engine_version, self.measured_at_utc,
        ))

    # -- the session's block (schema 1.22) ------------------------------------------------------------------------------------------

    def to_json(self) -> dict:
        return {
            "cubes": [int(c) for c in self.cubes], "shift_x_px": [float(v) for v in self.shift_px[:, 0]],
            "shift_y_px": [float(v) for v in self.shift_px[:, 1]], "angle_rad": [float(v) for v in self.angle_rad],
            "shape": [int(self.shape[0]), int(self.shape[1])], "reference_cube": int(self.reference_cube), "base_cube": int(self.base_cube),
            "q_px": float(self.q_px), "engine_version": int(self.engine_version), "measured_at_utc": str(self.measured_at_utc),
        }

    @classmethod
    def from_json(cls, data: Mapping) -> PositionTable:
        """Raises KeyError / ValueError / TypeError on a malformed block (the session loader decides what to do)."""
        cubes = np.asarray(data["cubes"], dtype=np.int64)
        shift = np.column_stack([np.asarray(data["shift_x_px"], dtype=np.float64), np.asarray(data["shift_y_px"], dtype=np.float64)])
        angle = np.asarray(data["angle_rad"], dtype=np.float64)
        if not (cubes.ndim == 1 and shift.shape == (cubes.size, 2) and angle.shape == (cubes.size,)):
            raise ValueError("position correction: arrays of different lengths")
        if cubes.size and np.any(np.diff(cubes) <= 0):
            raise ValueError("position correction: cubes not ascending")
        if not (np.isfinite(shift).all() and np.isfinite(angle).all()):
            raise ValueError("position correction: a value is not finite")
        shape = tuple(int(v) for v in data["shape"])
        if len(shape) != 2 or min(shape) <= 0:
            raise ValueError("position correction: bad shape")
        return _frozen(cls(cubes, shift, angle, (shape[0], shape[1]), int(data["reference_cube"]), int(data["base_cube"]), float(data["q_px"]),
                           int(data["engine_version"]), str(data.get("measured_at_utc", ""))))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, PositionTable):
            return NotImplemented
        return self.to_json() == other.to_json()

    __hash__ = None  # mutable-looking arrays: not hashable


def _frozen(table: PositionTable) -> PositionTable:
    for a in (table.cubes, table.shift_px, table.angle_rad):
        a.flags.writeable = False
    return table


def snap(values: np.ndarray, step: float) -> np.ndarray:
    """``values`` rounded to multiples of ``step`` (``step <= 0``: unchanged). ``+ 0.0`` turns -0.0 into 0.0 (same bytes for the same matrix)."""
    values = np.asarray(values, dtype=np.float64)
    return values.copy() if step <= 0 else np.rint(values / step) * step + 0.0


def build_table(
    measured_cubes: Sequence[int], shift_px: np.ndarray, angle_rad: np.ndarray, *, dataset_cubes: Sequence[int], shape: tuple[int, int],
    reference_cube: int, base_cube: int | None = None, q_px: float = DEFAULT_Q_PX, cube_times_s: Mapping[int, float] | None = None,
    engine_version: int = 0, measured_at_utc: str = "",
) -> PositionTable:
    """The applied table for every cube of ``dataset_cubes`` from the per-cube medians of a check (``measured_cubes``, ``shift_px`` [n, 2],
    ``angle_rad`` [n]; NaN rows = not measured). ``base_cube``: the chromatic correction's cube (None = ``reference_cube``).
    ``cube_times_s``: a time per cube for the interpolation (None or incomplete: cube order). Raises ValueError without any measured cube."""
    cubes_in = np.asarray(measured_cubes, dtype=np.int64)
    shift_in = np.asarray(shift_px, dtype=np.float64).reshape(-1, 2)
    angle_in = np.asarray(angle_rad, dtype=np.float64).reshape(-1)
    ok = np.isfinite(shift_in).all(axis=1) & np.isfinite(angle_in)
    cubes_in, shift_in, angle_in = cubes_in[ok], shift_in[ok], angle_in[ok]
    order = np.argsort(cubes_in, kind="stable")
    cubes_in, shift_in, angle_in = cubes_in[order], shift_in[order], angle_in[order]
    if not cubes_in.size:
        raise ValueError("The position check has no measured cube.")
    # the reference cube is the reference: no movement by definition (its measured value is its own noise)
    if int(reference_cube) in set(int(c) for c in cubes_in):
        k = int(np.flatnonzero(cubes_in == int(reference_cube))[0])
        shift_in[k], angle_in[k] = 0.0, 0.0
    else:
        cubes_in = np.append(cubes_in, int(reference_cube))
        shift_in = np.vstack([shift_in, [0.0, 0.0]])
        angle_in = np.append(angle_in, 0.0)
        order = np.argsort(cubes_in, kind="stable")
        cubes_in, shift_in, angle_in = cubes_in[order], shift_in[order], angle_in[order]

    cubes = np.array(sorted(set(int(c) for c in dataset_cubes)), dtype=np.int64)
    if cube_times_s is not None and all(int(c) in cube_times_s for c in np.concatenate([cubes, cubes_in])):
        x_out = np.array([float(cube_times_s[int(c)]) for c in cubes])
        x_in = np.array([float(cube_times_s[int(c)]) for c in cubes_in])
    else:
        x_out, x_in = cubes.astype(np.float64), cubes_in.astype(np.float64)
    order = np.argsort(x_in, kind="stable")  # np.interp needs ascending x (times may not follow cube numbers)
    x_in, s_in, a_in = x_in[order], shift_in[order], angle_in[order]
    sx = np.interp(x_out, x_in, s_in[:, 0])  # holds the end values beyond the ends
    sy = np.interp(x_out, x_in, s_in[:, 1])
    ang = np.interp(x_out, x_in, a_in)

    base = int(reference_cube if base_cube is None else base_cube)
    if base != int(reference_cube) and base in set(int(c) for c in cubes):
        b = int(np.flatnonzero(cubes == base)[0])
        bx, by, ba = sx[b], sy[b], ang[b]
        # P'(c) = P(c) o P(k)^-1 for rigid motions about the same centre: angle a_c - a_k, shift t_c - R(a_c - a_k) t_k
        d = ang - ba
        cos, sin = np.cos(d), np.sin(d)
        sx, sy, ang = sx - (cos * bx - sin * by), sy - (sin * bx + cos * by), d

    h, w = int(shape[0]), int(shape[1])
    r = math.hypot((w - 1) / 2.0, (h - 1) / 2.0)
    shift = np.column_stack([snap(sx, q_px), snap(sy, q_px)])
    angle = snap(ang, q_px / r if r > 0 else 0.0)
    return _frozen(PositionTable(cubes, shift, angle, (h, w), int(reference_cube), base, float(q_px), int(engine_version), str(measured_at_utc)))
