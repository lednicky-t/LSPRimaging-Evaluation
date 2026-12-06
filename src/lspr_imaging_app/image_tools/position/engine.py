"""Image position of every frame against **the same wavelength of one reference cube** (the cube the ROIs and the chromatic correction were set on).

Same wavelength: the chromatic offset and the wavelength's own contrast cancel, and every shift is absolute over the whole run, so a disturbance
between two experiment steps is seen like any other. The result per frame is the matrix taking a reference-frame pixel coordinate to the frame's
(shift + rotation, pixel centres at whole numbers, in the coordinates of the planes handed in), the form `ChromaticModule.affine_for` uses.

1. `select_tiles`: about a dozen patches spread over the image, each where it has structure in both directions.
2. `screen_tiles`: patches that disagree with the majority in a sample of frames are dropped (things that come and go, or stay with the camera while
   the sample moves). Every frame also leaves out, on its own, the patches that disagree in it.
3. `measure_frame`: each patch's shift (`tile`), then shift + rotation (`rigid`). Reads only the patches (``read_region``); the whole plane is read
   only when too few patches are found where expected, to look for a large jump.
4. `measure_run`: all frames, with flags.

Focus cannot be corrected: it is only flagged, from the loss of fine detail (``sharpness``) against the reference.

Pure computation (rule of `analysis`): planes come in through callbacks, nothing is written, no Qt. Frames are measured independently of each other
(no start value carried from the frame before), so a run gives the same numbers in any order and with any number of workers.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace

import numpy as np

from ...applog.events import log_event
from ...progress import Cancelled, ProgressCallback
from .rigid import fit_rigid
from .tile import FILTER_PAD_PX, TileReference, TileShift, measure_tile, prepare_tile, smooth

logger = logging.getLogger(__name__)

NOT_MEASURED = "not measured"  # too few patches could be found at any shift
DISAGREE = "patches disagree"  # something changed in part of the image
BLURRED = "less sharp"  # focus, or movement during the exposure
POOR_MATCH = "poor match"  # the frame does not look like the reference at the best shift

_COARSE_BINNING = 4
_SMALLEST_TILE_PX = 32

ALGORITHM_VERSION = 1
"""Raise when a change can alter a measured shift: a saved result (`analysis/position_store.py`) of another version is marked out of date."""


@dataclass(frozen=True)
class PositionParams:
    tile_px: int = 96  # on real 1440 x 1080 frames 96 px did as well as 128 and 192 (record in the position plan)
    grid: tuple[int, int] = (4, 3)  # patches across, down
    margin_px: int = 12  # how far a patch is followed without looking at the whole plane
    tolerance_px: float = 0.15  # a patch this far from the fitted shift + rotation does not agree
    min_tiles: int = 3  # fewer agreeing patches: the frame is not measured
    min_correlation: float = 0.5  # a patch matching worse than this at its best shift is not used
    agree_share: float = 0.6  # flagged when a smaller share of the patches still inside the image agrees
    sharpness_limit: float = 0.9  # flagged below this share of the wavelength's usual sharpness (see `flag_run`)
    correlation_limit: float = 0.9  # the same for the match


DEFAULTS = PositionParams()


@dataclass(frozen=True)
class Tile:
    x: int  # left column of the patch
    y: int  # top row
    size: int

    @property
    def centre(self) -> tuple[float, float]:
        return self.x + (self.size - 1) / 2.0, self.y + (self.size - 1) / 2.0


@dataclass(frozen=True)
class PositionReference:
    """The reference plane of one wavelength, prepared."""

    shape: tuple[int, int]
    tiles: tuple[Tile, ...]
    prepared: tuple[TileReference, ...]
    coarse: np.ndarray  # the whole plane, binned, for finding a large jump


@dataclass(frozen=True)
class FramePosition:
    shift: tuple[float, float]  # px at the image centre; NaN when not measured
    angle_rad: float
    scale: float  # diagnostic only
    n_tiles: int
    n_used: int  # patches agreeing with the fit
    spread_px: float  # RMS distance of those from the fit
    correlation: float  # their median match
    sharpness: float  # their median `tile.relative_sharpness`; after `flag_run`: 1 = as sharp as usual at this wavelength
    searched: bool  # the whole plane had to be searched
    tile_shifts: np.ndarray  # [tile, (x, y)], NaN where a patch gave nothing
    tile_used: np.ndarray  # bool per patch
    matrix: np.ndarray  # 2x3 reference -> frame; identity when not measured
    flags: tuple[str, ...] = ()

    @property
    def measured(self) -> bool:
        return NOT_MEASURED not in self.flags


@dataclass(frozen=True)
class PositionRecord:
    cube_index: int
    wavelength_nm: float
    position: FramePosition


@dataclass(frozen=True)
class PositionRun:
    reference_cube: int
    tiles: tuple[Tile, ...]
    records: tuple[PositionRecord, ...]  # by wavelength, then cube
    shape: tuple[int, int]  # (height, width) of the planes measured


def _pad(params: PositionParams) -> int:
    return params.margin_px + FILTER_PAD_PX


def select_tiles(planes: Sequence[np.ndarray], params: PositionParams = DEFAULTS) -> tuple[Tile, ...]:
    """Patches for the run, chosen on `planes` (the reference cube at one or several wavelengths): in each cell of a grid over the image, the place
    whose structure fixes a shift best in its weakest direction (smaller eigenvalue of the summed gradient matrix). Cells without structure
    get none."""
    import cv2

    if not planes:
        raise ValueError("No reference plane to choose patches on.")
    height, width = planes[0].shape[:2]
    invalid = np.zeros((height, width), dtype=bool)  # pixels without a measurement (the corners a rotation creates are NaN)
    pad = _pad(params)
    across, down = params.grid
    size = min(int(params.tile_px), (width - 2 * pad) // across, (height - 2 * pad) // down)
    if size < _SMALLEST_TILE_PX:
        raise ValueError(f"The image ({width} x {height} px) is too small for {across} x {down} patches.")
    xx = yy = xy = 0.0
    for plane in planes:
        if plane.shape[:2] != (height, width):
            raise ValueError("Every plane must have the same shape.")
        invalid |= ~np.isfinite(plane)
        plane = _filled(plane)
        detail = smooth(plane) - smooth(plane, 8.0)  # without the illumination slope, which has gradients but belongs to the camera
        level = float(np.median(np.abs(plane))) or 1.0  # as contrast, so a bright wavelength does not decide alone
        gy, gx = np.gradient(detail / level)
        box = (size, size)
        xx = xx + cv2.boxFilter(gx * gx, cv2.CV_64F, box)
        yy = yy + cv2.boxFilter(gy * gy, cv2.CV_64F, box)
        xy = xy + cv2.boxFilter(gx * gy, cv2.CV_64F, box)
    weakest = (xx + yy) / 2.0 - np.sqrt(((xx - yy) / 2.0) ** 2 + xy**2)
    if invalid.any():  # a patch and the margin around it must hold measured pixels only
        reach = size + 2 * pad + 1
        weakest[cv2.dilate(invalid.astype(np.uint8), np.ones((reach, reach), np.uint8)) > 0] = 0.0

    def starts(extent: int, cells: int) -> list[np.ndarray]:
        cell = (extent - 2 * pad) // cells
        step = max(size // 8, 1)
        return [np.unique(np.append(np.arange(pad + k * cell, pad + (k + 1) * cell - size + 1, step), pad + (k + 1) * cell - size)) for k in range(cells)]

    best: list[tuple[float, Tile]] = []
    for ys in starts(height, down):
        for xs in starts(width, across):
            score = weakest[np.ix_(ys + size // 2, xs + size // 2)]
            row, column = np.unravel_index(int(np.argmax(score)), score.shape)
            best.append((float(score[row, column]), Tile(int(xs[column]), int(ys[row]), size)))
    typical = float(np.median([score for score, _tile in best if score > 0.0] or [0.0]))
    return tuple(tile for score, tile in best if score > 0.02 * typical)


def _filled(plane: np.ndarray) -> np.ndarray:
    """``plane`` with its unmeasured (NaN) pixels set to the median of the others, for the whole-plane steps (which a NaN would spread through)."""
    finite = np.isfinite(plane)
    if finite.all():
        return plane
    return np.where(finite, plane, np.median(plane[finite]) if finite.any() else 0.0)


def region_box(tile: Tile, params: PositionParams = DEFAULTS, offset: tuple[int, int] = (0, 0)) -> tuple[int, int, int, int]:
    """``(y0, y1, x0, x1)`` of the part of a plane `measure_frame` reads for ``tile`` looked for ``offset`` (x, y) from its own place."""
    pad = _pad(params)
    y0, x0 = tile.y - pad + int(offset[1]), tile.x - pad + int(offset[0])
    side = tile.size + 2 * pad
    return y0, y0 + side, x0, x0 + side


def prepare_reference(plane: np.ndarray, tiles: Sequence[Tile], params: PositionParams = DEFAULTS) -> PositionReference:
    boxes = [region_box(t, params) for t in tiles]
    prepared = tuple(prepare_tile(plane[y0:y1, x0:x1], params.margin_px) for y0, y1, x0, x1 in boxes)
    return PositionReference((int(plane.shape[0]), int(plane.shape[1])), tuple(tiles), prepared, _binned(plane))


def _binned(plane: np.ndarray) -> np.ndarray:
    import cv2

    small = (plane.shape[1] // _COARSE_BINNING, plane.shape[0] // _COARSE_BINNING)
    return cv2.resize(np.array(_filled(plane), dtype=np.float32), small, interpolation=cv2.INTER_AREA)


def _coarse_shift(reference: PositionReference, plane: np.ndarray) -> tuple[int, int]:
    """The whole-pixel shift of the whole image, up to a fifth of its size: the middle of the reference searched for in the binned frame."""
    import cv2

    frame = _binned(plane)
    my, mx = frame.shape[0] // 5, frame.shape[1] // 5
    score = cv2.matchTemplate(frame, reference.coarse[my:-my, mx:-mx], cv2.TM_CCOEFF_NORMED)
    best = cv2.minMaxLoc(score)[3]
    return (best[0] - mx) * _COARSE_BINNING, (best[1] - my) * _COARSE_BINNING


def _measure_from(reference: PositionReference, read_region: Callable[[int, int, int, int], np.ndarray], params: PositionParams,
                  offset: tuple[int, int], searched: bool) -> FramePosition:
    """The position with every patch looked for around ``offset`` (whole pixels)."""
    height, width = reference.shape
    n = len(reference.tiles)
    shifts = np.full((n, 2), np.nan)
    results: list[TileShift | None] = [None] * n
    in_view = np.zeros(n, dtype=bool)
    looked = np.tile(np.asarray(offset, dtype=int), (n, 1))  # the whole-pixel place each patch was last looked for, from its own

    def look(i: int) -> None:
        y0, y1, x0, x1 = region_box(reference.tiles[i], params, (looked[i, 0], looked[i, 1]))
        in_view[i] = y0 >= 0 and x0 >= 0 and y1 <= height and x1 <= width
        results[i], shifts[i] = None, np.nan
        if not in_view[i]:
            return  # moved out of the image
        found = measure_tile(reference.prepared[i], read_region(y0, y1, x0, x1), params.margin_px)
        if found.converged and found.correlation >= params.min_correlation:
            results[i] = found
            shifts[i] = (found.shift[0] + looked[i, 0], found.shift[1] + looked[i, 1])

    centres = np.array([t.centre for t in reference.tiles])
    middle = ((width - 1) / 2.0, (height - 1) / 2.0)

    def combine():
        measured = np.flatnonzero(np.isfinite(shifts[:, 0]))
        fit = fit_rigid(centres[measured], shifts[measured], middle, params.tolerance_px)
        used = np.zeros(n, dtype=bool)
        if fit is not None:
            used[measured[fit.used]] = True
        return fit, used

    for i in range(n):
        look(i)
    fit, used = combine()
    if fit is not None and used.sum() >= 2 and not used.all():
        # A rotation or a jump moves patches by different amounts: look once more for the others where the agreeing ones say they should be.
        expected = np.rint(centres @ fit.matrix[:, :2].T + fit.matrix[:, 2] - centres).astype(int)
        again = [i for i in np.flatnonzero(~used) if np.abs(expected[i] - looked[i]).max() >= 2]
        for i in again:
            looked[i] = expected[i]
            look(i)
        if again:
            fit, used = combine()
    if fit is None or used.sum() < params.min_tiles:
        return FramePosition((np.nan, np.nan), np.nan, np.nan, n, int(used.sum()), np.nan, np.nan, np.nan, searched, shifts, used,
                           np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]), (NOT_MEASURED,))
    agreeing = [results[i] for i in np.flatnonzero(used)]
    flags = (DISAGREE,) if used.sum() < params.agree_share * in_view.sum() else ()
    return FramePosition(
        fit.shift, fit.angle_rad, fit.scale, n, int(used.sum()), fit.spread_px,
        float(np.median([r.correlation for r in agreeing])), float(np.median([r.sharpness for r in agreeing])),
        searched, shifts, used, fit.matrix, flags,
    )


def measure_frame(reference: PositionReference, read_region: Callable[[int, int, int, int], np.ndarray],
                  params: PositionParams = DEFAULTS) -> FramePosition:
    """One frame against its wavelength's reference. ``read_region(y0, y1, x0, x1)`` returns that part of the frame (half-open, always inside the
    image); it is asked for the whole plane only when the patches are not found near their own places."""
    found = _measure_from(reference, read_region, params, (0, 0), False)
    if found.measured and DISAGREE not in found.flags:
        return found
    height, width = reference.shape
    plane = np.asarray(read_region(0, height, 0, width))
    offset = _coarse_shift(reference, plane)
    if max(abs(offset[0]), abs(offset[1])) < 2:  # no jump: what was found stands
        return replace(found, searched=True)
    again = _measure_from(reference, lambda y0, y1, x0, x1: plane[y0:y1, x0:x1], params, offset, True)
    return again if again.n_used > found.n_used else replace(found, searched=True)


def screen_tiles(tiles: Sequence[Tile], reference_planes: dict[float, np.ndarray], sample_cubes: Sequence[int],
                 load_plane: Callable[[int, float], np.ndarray], params: PositionParams = DEFAULTS,
                 cancelled: Callable[[], bool] | None = None) -> tuple[Tile, ...]:
    """The patches that agree with the majority in at least half of the sample frames (``sample_cubes`` at the wavelengths of
    ``reference_planes``). All are kept when fewer than twice ``min_tiles`` would remain, or nothing could be measured."""
    references = {wavelength: prepare_reference(plane, tiles, params) for wavelength, plane in reference_planes.items()}
    agreed = np.zeros(len(tiles))
    frames = 0
    for wavelength, reference in references.items():
        for cube in sample_cubes:
            if cancelled is not None and cancelled():
                raise Cancelled()
            plane = np.asarray(load_plane(int(cube), wavelength))
            found = measure_frame(reference, lambda y0, y1, x0, x1, plane=plane: plane[y0:y1, x0:x1], params)
            if found.measured:
                agreed += found.tile_used
                frames += 1
    if not frames:
        return tuple(tiles)
    kept = tuple(tile for tile, count in zip(tiles, agreed) if count >= 0.5 * frames)
    return kept if len(kept) >= 2 * params.min_tiles else tuple(tiles)


def flag_run(records: Sequence[PositionRecord], params: PositionParams = DEFAULTS) -> tuple[PositionRecord, ...]:
    """Judges each frame against what is usual at its wavelength (a weak wavelength matches less well in every cube, which is not a disturbance):
    rescales ``sharpness`` so that the usual value is 1, and adds `BLURRED` / `POOR_MATCH` for a value below the fixed limit **and** more than
    5 robust SD below the usual one. A wavelength with fewer than 5 measured frames has no "usual": it is left as it is."""
    usual: dict[float, tuple[float, float, float]] = {}  # wavelength -> (usual sharpness, its limit after rescaling, limit of the match)
    for wavelength in {r.wavelength_nm for r in records}:
        group = [r.position for r in records if r.wavelength_nm == wavelength and r.position.measured]
        if len(group) < 5:
            continue

        def below(values: np.ndarray, centre: float, fixed: float) -> float:
            return min(fixed, centre - 5.0 * 1.4826 * float(np.median(np.abs(values - centre))))

        sharp = np.array([m.sharpness for m in group])
        centre = float(np.median(sharp)) or 1.0
        match = np.array([m.correlation for m in group])
        usual[wavelength] = (centre, below(sharp / centre, 1.0, params.sharpness_limit), below(match, float(np.median(match)), params.correlation_limit))
    out = []
    for record in records:
        position = record.position
        if position.measured and record.wavelength_nm in usual:
            centre, sharp_limit, match_limit = usual[record.wavelength_nm]
            flags = [f for f in position.flags if f not in (BLURRED, POOR_MATCH)]
            relative = position.sharpness / centre
            if relative < sharp_limit:
                flags.append(BLURRED)
            if position.correlation < match_limit:
                flags.append(POOR_MATCH)
            position = replace(position, sharpness=relative, flags=tuple(flags))
        out.append(replace(record, position=position))
    return tuple(out)


def _spread_pick(values: Sequence, count: int) -> list:
    """``count`` of ``values`` evenly spread, ends included."""
    if len(values) <= count:
        return list(values)
    return [values[i] for i in sorted({int(round(k * (len(values) - 1) / (count - 1))) for k in range(count)})]


def sample_wavelengths(wavelengths: Sequence[float], count: int = 5) -> list[float]:
    """The reference-cube wavelengths the patches are chosen on, spread over those there are."""
    return _spread_pick(sorted(float(w) for w in wavelengths), count)


def choose_tiles(reference_cube: int, reference_wavelengths: Sequence[float], cubes: Sequence[int],
                 load_plane: Callable[[int, float], np.ndarray], available: Callable[[int, float], bool],
                 params: PositionParams = DEFAULTS, cancelled: Callable[[], bool] | None = None,
                 ) -> tuple[tuple[Tile, ...], dict[float, np.ndarray]]:
    """The patches of a run, and the reference planes loaded to choose them. ``reference_wavelengths``: every spectral wavelength of the reference
    cube; ``cubes``: every cube that could be sampled; ``available(cube, wavelength)``: that frame exists. The choice does not depend on which
    frames are then measured, so a quick and a full check of one dataset use the same patches."""
    choosing = {w: np.asarray(load_plane(reference_cube, w)) for w in sample_wavelengths(reference_wavelengths)}
    if not choosing:
        raise ValueError(f"Cube {reference_cube} (the position reference) has no spectral image.")
    tiles = select_tiles(list(choosing.values()), params)
    if len(tiles) < params.min_tiles:
        raise ValueError("Too little structure in the reference image to follow position.")
    sampled = {w: choosing[w] for w in _spread_pick(sorted(choosing), 3)}
    others = [c for c in sorted({int(c) for c in cubes} - {int(reference_cube)}) if all(available(c, w) for w in sampled)]
    return screen_tiles(tiles, sampled, _spread_pick(others, 5), load_plane, params, cancelled), choosing


def unmeasured(n_tiles: int) -> FramePosition:
    """The result of a frame that could not be compared with anything."""
    return FramePosition((np.nan, np.nan), np.nan, np.nan, n_tiles, 0, np.nan, np.nan, np.nan, False, np.full((n_tiles, 2), np.nan),
                       np.zeros(n_tiles, bool), np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]), (NOT_MEASURED,))


def measure_run(frames: Iterable[tuple[int, float]], load_plane: Callable[[int, float], np.ndarray], reference_cube: int,
                params: PositionParams = DEFAULTS, *, progress: ProgressCallback | None = None,
                cancelled: Callable[[], bool] | None = None) -> PositionRun:
    """Every frame of ``frames`` (``(cube, wavelength)``, dark frames left out by the caller) against ``reference_cube`` at the same wavelength,
    one after the other (the app spreads them over processes: `analysis/position_check.py`, same numbers). ``load_plane(cube, wavelength)`` returns a
    whole plane. Wavelengths the reference cube lacks are listed as not measured. Raises `Cancelled`."""
    started = time.perf_counter()
    wanted = {(int(cube), float(wavelength)) for cube, wavelength in frames}
    by_wavelength: dict[float, list[int]] = {}
    for cube, wavelength in wanted:
        by_wavelength.setdefault(wavelength, []).append(cube)
    total = len(wanted)
    if not total:
        raise ValueError("No frames to measure.")
    done = 0

    def check(message: str) -> None:
        if cancelled is not None and cancelled():
            raise Cancelled()
        if progress is not None:
            progress(done / total, message)

    check("choosing patches")
    referenced = sorted(w for w, cubes in by_wavelength.items() if reference_cube in cubes)
    if not referenced:
        raise ValueError(f"Cube {reference_cube} (the position reference) is not among the frames.")
    tiles, choosing = choose_tiles(reference_cube, referenced, [c for c, _w in wanted], load_plane, lambda c, w: (c, w) in wanted, params, cancelled)
    records: list[PositionRecord] = []
    shape = next(iter(choosing.values())).shape[:2]
    for wavelength in sorted(by_wavelength):
        cubes = sorted(by_wavelength[wavelength])
        if wavelength not in referenced:
            records += [PositionRecord(cube, wavelength, unmeasured(len(tiles))) for cube in cubes]
            done += len(cubes)
            continue
        plane = choosing.get(wavelength)
        reference = prepare_reference(plane if plane is not None else np.asarray(load_plane(reference_cube, wavelength)), tiles, params)
        for cube in cubes:
            check(f"measuring frame {done + 1} of {total}")
            frame = np.asarray(load_plane(cube, wavelength))
            found = measure_frame(reference, lambda y0, y1, x0, x1, frame=frame: frame[y0:y1, x0:x1], params)
            records.append(PositionRecord(cube, wavelength, found))
            done += 1
    out = flag_run(records, params)
    log_event(logger, "position.run", logging.INFO, frames=total, patches=len(tiles), flagged=sum(bool(r.position.flags) for r in out),
              searched=sum(r.position.searched for r in out), total_ms=round((time.perf_counter() - started) * 1e3))
    return PositionRun(int(reference_cube), tiles, out, (int(shape[0]), int(shape[1])))
