"""One shift + rotation of the whole image from the shifts of its tiles, leaving out the tiles that disagree.

A point ``p`` of the reference frame is at ``q = R(angle) (p - o) + o + t`` in the frame (``o``: the image centre, so ``t`` is the shift at the centre).
Most tiles are assumed to show the sample; the ones that do not move with them (a bubble, a hand, dirt fixed to the camera) are found by trying every
shift from one tile and every shift + rotation from two, and keeping the one most tiles agree with. Deterministic (no random sampling).
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations

import numpy as np


@dataclass(frozen=True)
class RigidFit:
    shift: tuple[float, float]  # px at the image centre
    angle_rad: float  # positive: x turns towards y (clockwise on screen, where y points down)
    scale: float  # magnification the same tiles would suggest; a diagnostic (focus), not part of the motion
    used: np.ndarray  # bool per tile: agrees with the fit
    spread_px: float  # RMS distance of the used tiles from the fit
    matrix: np.ndarray  # 2x3, reference pixel coordinates -> frame pixel coordinates


def rigid_matrix(shift: tuple[float, float], angle_rad: float, centre: tuple[float, float]) -> np.ndarray:
    c, s = np.cos(angle_rad), np.sin(angle_rad)
    linear = np.array([[c, -s], [s, c]])
    offset = np.asarray(centre, dtype=np.float64) + np.asarray(shift, dtype=np.float64) - linear @ np.asarray(centre, dtype=np.float64)
    return np.column_stack((linear, offset))


def _least_squares(p: np.ndarray, q: np.ndarray) -> tuple[float, float, np.ndarray, np.ndarray]:
    """(angle, scale, mean of p, mean of q) of the best rotation taking ``p`` (about its mean) onto ``q``."""
    pm, qm = p.mean(axis=0), q.mean(axis=0)
    a, b = p - pm, q - qm
    dot = float(np.sum(a * b))
    cross = float(np.sum(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]))
    size = float(np.sum(a * a))
    if size <= 0.0:  # one tile: nothing to take a rotation from
        return 0.0, 1.0, pm, qm
    return float(np.arctan2(cross, dot)), float(np.hypot(dot, cross) / size), pm, qm


def fit_rigid(centres: np.ndarray, shifts: np.ndarray, centre: tuple[float, float], tolerance_px: float) -> RigidFit | None:
    """``centres`` and ``shifts`` ``[tile, (x, y)]`` of the tiles that gave a measurement. None without any."""
    p = np.asarray(centres, dtype=np.float64).reshape(-1, 2)
    q = p + np.asarray(shifts, dtype=np.float64).reshape(-1, 2)
    n = len(p)
    if n == 0:
        return None
    o = np.asarray(centre, dtype=np.float64)

    def distances(angle: float, shift: np.ndarray) -> np.ndarray:
        matrix = rigid_matrix((shift[0], shift[1]), angle, (o[0], o[1]))
        return np.hypot(*(p @ matrix[:, :2].T + matrix[:, 2] - q).T)

    def hypotheses():
        for i in range(n):
            yield 0.0, q[i] - p[i]
        for i, j in combinations(range(n), 2):
            angle, _scale, pm, qm = _least_squares(p[[i, j]], q[[i, j]])
            c, s = np.cos(angle), np.sin(angle)
            yield angle, qm - o - np.array([[c, -s], [s, c]]) @ (pm - o)

    best_key, used = None, None
    for angle, shift in hypotheses():
        far = distances(angle, shift)
        inside = far <= tolerance_px
        key = (int(inside.sum()), -float(np.sum(np.minimum(far, tolerance_px) ** 2)))
        if best_key is None or key > best_key:
            best_key, used = key, inside
    for _ in range(3):  # refit on the tiles that agree, and look again which do
        angle, scale, pm, qm = _least_squares(p[used], q[used])
        c, s = np.cos(angle), np.sin(angle)
        shift = qm - o - np.array([[c, -s], [s, c]]) @ (pm - o)
        far = distances(angle, shift)
        inside = far <= tolerance_px
        if not inside.any() or np.array_equal(inside, used):
            break
        used = inside
    spread = float(np.sqrt(np.mean(far[used] ** 2)))
    return RigidFit((float(shift[0]), float(shift[1])), angle, scale, used, spread, rigid_matrix((shift[0], shift[1]), angle, (o[0], o[1])))
