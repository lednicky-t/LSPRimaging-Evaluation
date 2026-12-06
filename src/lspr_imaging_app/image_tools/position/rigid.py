"""One shift + rotation of the whole image from the shifts of its tiles, leaving out the tiles that disagree.

A point ``p`` of the reference frame is at ``q = R(angle) (p - o) + o + t`` in the frame (``o``: the image centre, so ``t`` is the shift at the centre).
Most tiles are assumed to show the sample; the ones that do not move with them (a bubble, a hand, dirt fixed to the camera) are found by trying every
shift from one tile and every shift + rotation from two, and keeping the one most tiles agree with. Deterministic (no random sampling).
All those hypotheses (78 for 12 tiles) are worked out together as arrays: one at a time in Python they were a quarter of the time of a frame.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class RigidFit:
    shift: tuple[float, float]  # px at the image centre
    angle_rad: float  # positive: x turns towards y (clockwise on screen, where y points down)
    scale: float  # magnification the same tiles would suggest; a diagnostic (focus), not part of the position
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


def _hypotheses(p: np.ndarray, q: np.ndarray, o: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(angle ``[h]``, shift ``[h, (x, y)]``) of every hypothesis: the shift of each tile alone, in tile order, then the shift + rotation of each
    pair ``(i, j)``, ``i < j``, in order of ``i`` then ``j``."""
    first, second = np.triu_indices(len(p), 1)
    pairs = np.stack((first, second), axis=1)
    pp, qq = p[pairs], q[pairs]  # [pair, tile of the pair, (x, y)]
    pm, qm = pp.mean(axis=1), qq.mean(axis=1)
    a, b = pp - pm[:, None], qq - qm[:, None]  # `_least_squares`, for all pairs at once
    dot = np.sum(a * b, axis=(1, 2))
    cross = np.sum(a[:, :, 0] * b[:, :, 1] - a[:, :, 1] * b[:, :, 0], axis=1)
    angle = np.where(np.sum(a * a, axis=(1, 2)) > 0.0, np.arctan2(cross, dot), 0.0)
    c, s = np.cos(angle), np.sin(angle)
    x, y = (pm - o).T
    shift = qm - o - np.stack((c * x - s * y, s * x + c * y), axis=1)
    return np.concatenate((np.zeros(len(p)), angle)), np.concatenate((q - p, shift))


def _most_agreed(p: np.ndarray, q: np.ndarray, o: np.ndarray, tolerance_px: float) -> np.ndarray:
    """Which tiles agree with the best hypothesis: the one most tiles lie within ``tolerance_px`` of; among equals the one with the smallest sum of
    squared distances (each capped at the tolerance); among those still equal the first."""
    angle, shift = _hypotheses(p, q, o)
    c, s = np.cos(angle)[:, None], np.sin(angle)[:, None]  # [hypothesis, 1] against the tiles' [tile]
    offset_x = o[0] + shift[:, 0:1] - (c * o[0] - s * o[1])
    offset_y = o[1] + shift[:, 1:2] - (s * o[0] + c * o[1])
    far = np.hypot(c * p[:, 0] - s * p[:, 1] + offset_x - q[:, 0], s * p[:, 0] + c * p[:, 1] + offset_y - q[:, 1])  # [hypothesis, tile]
    inside = far <= tolerance_px
    count = inside.sum(axis=1)
    candidates = np.flatnonzero(count == count.max())
    cost = np.sum(np.minimum(far[candidates], tolerance_px) ** 2, axis=1)
    return inside[candidates[np.argmin(cost)]]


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

    used = _most_agreed(p, q, o, tolerance_px)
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
