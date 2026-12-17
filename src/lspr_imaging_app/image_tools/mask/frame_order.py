"""The order the wavelengths of a cube were recorded in: what "from this frame on" means for a persistent mask (2026-12-04). No Qt.

By acquisition time when every frame of the cube has one, else ascending wavelength (the usual recording order). Cubes follow
each other by their number. Which of the two was used is logged once per dataset: the same session opened without its times, on
data that was not recorded in ascending order, would put a mask that starts inside a cube on other frames of that cube.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence

from ...applog import log_event

logger = logging.getLogger(__name__)


def acquisition_order(cube: int, wavelengths: Sequence[float], times_ms: Mapping[tuple[int, float], int]) -> tuple[float, ...]:
    """`wavelengths` of `cube` in recording order: by `times_ms` when it has every one of them, else ascending."""
    ascending = sorted(float(wavelength) for wavelength in wavelengths)
    if ascending and all((int(cube), wavelength) in times_ms for wavelength in ascending):
        return tuple(sorted(ascending, key=lambda wavelength: (times_ms[(int(cube), wavelength)], wavelength)))
    return tuple(ascending)


class DatasetFrameOrder:
    """`acquisition_order` of the loaded dataset's cubes. The frame times are read once (a copy of every frame's time)."""

    def __init__(
        self,
        wavelengths_for_cube: Callable[[int], Sequence[float]],
        frame_times_ms: Callable[[], Mapping[tuple[int, float], int]],
    ) -> None:
        self._wavelengths_for_cube = wavelengths_for_cube
        self._frame_times_ms = frame_times_ms
        self._times: Mapping[tuple[int, float], int] | None = None
        self._logged = False

    def forget(self) -> None:
        """Another dataset, or other timing metadata."""
        self._times = None
        self._logged = False

    def of_cube(self, cube: int) -> tuple[float, ...]:
        if self._times is None:
            self._times = self._frame_times_ms()
        wavelengths = self._wavelengths_for_cube(int(cube))
        order = acquisition_order(cube, wavelengths, self._times)
        if order and not self._logged:
            self._logged = True
            timed = all((int(cube), wavelength) in self._times for wavelength in order)
            log_event(
                logger, "mask.frame_order", logging.INFO, basis="acquisition_times" if timed else "ascending_wavelength",
                cube=int(cube), wavelengths=len(order), ascending=list(order) == sorted(order),
            )
        return order


def follow_dataset(mask: object, dataset: object) -> None:
    """Give `mask` (a `MaskModule`) the recording order of `dataset` (a `DatasetModule`) and keep it current. Connect this
    before anything that reads masks on `dataset_loaded`. (Passed in untyped: `image_tools` does not import `dataset`.)"""
    order = DatasetFrameOrder(dataset.wavelengths_for_cube, dataset.frame_times_unix_ms)
    mask.set_wavelength_order(order.of_cube)

    def forget(*_args: object) -> None:
        order.forget()
        mask.forget_wavelength_order()

    dataset.dataset_loaded.connect(forget)
    dataset.metadata_changed.connect(forget)  # the recording order comes from the frames' times
    dataset.dataset_cleared.connect(forget)
