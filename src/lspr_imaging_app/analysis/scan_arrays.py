"""The numbers of a scan in the shape the result file has (plan doc section 15): ``[cube, roi, wavelength, side]``.

``scan_cubes`` yields one :class:`~.scan.CubeResult` per cube, in completion order, with arrays shaped ``(roi, frame of this cube, side)``.
:func:`cube_numbers` turns one of them into a :class:`CubeNumbers`: that cube's frames put on the wavelength axis of the plan (a frame the cube
does not have stays NaN / 0), ``[roi, wavelength, side]``. This is what the scan file writer takes (``scan_store.ScanWriter``): a run that
saves to ``scan.h5`` holds only the cubes on their way to the file, never the whole run (with 3,754 ROIs and 2,921 cubes the whole run is
~16 GB; one cube is ~5.5 MB).

:class:`ScanArrays` holds a whole run, for a run that keeps its numbers in memory only (no file: tests and tools). ``put`` places a cube; the
order in which cubes finish cannot change the arrays. ``cube(pos)`` gives one cube back as a :class:`CubeNumbers` (views, no copy).

``side`` is 0 = sample, 1 = reference (``frame_reduce.SAMPLE`` / ``REFERENCE``). ``done[cube]`` is True once that cube was placed: a
cube that was never placed is "not computed", not "all NaN". No Qt.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .scan import CubeResult
from .scan_jobs import ScanPlan


@dataclass(frozen=True)
class CubeNumbers:
    """The numbers of one cube of a plan, ``[roi, wavelength, side]`` over every ROI and wavelength of the plan. Rows a run did not compute
    (a ``roi_subset``) are NaN / 0."""

    cube_pos: int  # position of the cube in the plan
    values: dict[str, np.ndarray]  # method -> float64, NaN = no value
    std: np.ndarray  # float64, spread of the valid pixels
    n_valid: np.ndarray  # uint32, pixels that had a value
    n_nominal: np.ndarray  # uint32, pixels in the aperture after the exclusions
    n_masked: np.ndarray  # uint32, aperture pixels the ignore mask removed (0 = the mask did not touch this ROI side)


def cube_numbers(plan: ScanPlan, result: CubeResult) -> CubeNumbers:
    """One finished cube on the plan's wavelength axis. A result with a ``roi_subset`` fills only those ROI rows (the others stay NaN / 0:
    they were not computed in this run, and the file keeps what it holds for them)."""
    shape = (len(plan.roi_ids), len(plan.wavelength_axis_nm), 2)
    numbers = CubeNumbers(
        cube_pos=int(result.cube_pos),
        values={m: np.full(shape, np.nan) for m in result.values},
        std=np.full(shape, np.nan),
        n_valid=np.zeros(shape, dtype=np.uint32),
        n_nominal=np.zeros(shape, dtype=np.uint32),
        n_masked=np.zeros(shape, dtype=np.uint32),
    )
    columns = list(plan.axis_positions[result.cube_pos])
    if result.roi_subset is None:
        where = (slice(None), columns, slice(None))
    else:
        where = (np.asarray(result.roi_subset, dtype=np.intp)[:, None], np.asarray(columns, dtype=np.intp)[None, :], slice(None))
    for method, values in result.values.items():
        numbers.values[method][where] = values
    numbers.std[where] = result.std
    numbers.n_valid[where] = result.n_valid
    numbers.n_nominal[where] = result.n_nominal
    numbers.n_masked[where] = result.n_masked
    return numbers


@dataclass
class ScanArrays:
    """A whole run in memory, ``[cube, roi, wavelength, side]`` (only for a run without a scan file)."""

    cube_indices: tuple[int, ...]
    roi_ids: tuple[int, ...]
    wavelength_nm: tuple[float, ...]
    values: dict[str, np.ndarray]  # method -> float64 [cube, roi, wavelength, side], NaN = no value
    std: np.ndarray  # float64, spread of the valid pixels
    n_valid: np.ndarray  # uint32, pixels that had a value
    n_nominal: np.ndarray  # uint32, pixels in the aperture after the exclusions
    n_masked: np.ndarray  # uint32, aperture pixels the ignore mask removed (0 = the mask did not touch this ROI side)
    done: np.ndarray  # bool [cube]

    @property
    def n_done(self) -> int:
        return int(self.done.sum())

    def put(self, numbers: CubeNumbers) -> None:
        """Place one finished cube. A cube is placed once; placing it again is a bug and raises."""
        pos = numbers.cube_pos
        if self.done[pos]:
            raise ValueError(f"cube position {pos} (cube {self.cube_indices[pos]}) was placed twice")
        for method, values in numbers.values.items():
            self.values[method][pos] = values
        self.std[pos] = numbers.std
        self.n_valid[pos] = numbers.n_valid
        self.n_nominal[pos] = numbers.n_nominal
        self.n_masked[pos] = numbers.n_masked
        self.done[pos] = True

    def cube(self, pos: int) -> CubeNumbers:
        """Cube ``pos`` as a :class:`CubeNumbers` (views into these arrays: a write through it changes them)."""
        return CubeNumbers(
            cube_pos=int(pos), values={m: v[pos] for m, v in self.values.items()}, std=self.std[pos], n_valid=self.n_valid[pos],
            n_nominal=self.n_nominal[pos], n_masked=self.n_masked[pos],
        )


def new_arrays(plan: ScanPlan) -> ScanArrays:
    shape = (len(plan.cube_indices), len(plan.roi_ids), len(plan.wavelength_axis_nm), 2)
    return ScanArrays(
        cube_indices=plan.cube_indices,
        roi_ids=plan.roi_ids,
        wavelength_nm=plan.wavelength_axis_nm,
        values={m: np.full(shape, np.nan) for m in plan.settings.methods},
        std=np.full(shape, np.nan),
        n_valid=np.zeros(shape, dtype=np.uint32),
        n_nominal=np.zeros(shape, dtype=np.uint32),
        n_masked=np.zeros(shape, dtype=np.uint32),
        done=np.zeros(len(plan.cube_indices), dtype=bool),
    )


def place(arrays: ScanArrays, plan: ScanPlan, result: CubeResult) -> None:
    """Put one finished cube into ``arrays`` (``cube_numbers`` then ``ScanArrays.put``). A cube is placed once; placing it again raises."""
    arrays.put(cube_numbers(plan, result))
