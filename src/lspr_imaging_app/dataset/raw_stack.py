"""A folder of `RawImage_<N>.raw` camera frames as an `ImageDataset` (2026-12-03). The frames are read where they are
(`raw_frame.py`); nothing is converted or written. To convert, export the loaded dataset as OME-Zarr like any other.

N counts the frames of the run from 1, one LED after the other, so with n LEDs: cube = (N - 1) // n and LED =
(N - 1) % n. The LED wavelengths come from the run's `EvaluationResults.csv` (`io/evaluation_results_csv.py`), which is
therefore required: without it the images cannot be told apart, and wavelengths are never guessed. Confirmed on the
example run: absorbance recomputed from the raw files matches the CSV's with the files in this order.

What is left out, and said in `ImageDataset.load_notes` and the log:

- a cube that does not have all n frames (a spectrum cannot be built from part of a sweep; the maintainer's call,
  2026-12-03). It keeps its number, so cube numbers still match the CSV's `BlockIndex`;
- a file whose size differs from the run's frame size (a cut-off write), which makes its cube incomplete.

**Dropped frames.** The order above holds only while no frame is missing from the numbering. Each header carries the
camera's frame counter, and (counter - N) must be the same for the whole run; if it changes, the run is refused. Only the
first and last file are read for this (tens of thousands of files on a slow disk): the counter rises by at least 1 per
file number, so the difference can only grow, and equal ends mean equal everywhere. If the ends differ, the first file
that differs is found by halving.
"""

from __future__ import annotations

import logging
import os
from collections import Counter
from pathlib import Path

from ..io.evaluation_results_csv import EVALUATION_RESULTS_CSV_NAME, find_evaluation_results_csv, read_run_wavelengths
from ..raw_frame import raw_frame_number, read_raw_header
from .model import ImageDataset, ImageKey, ImageRecord

RAW_STACK_SOURCE_FORMAT = "raw_stack"

_LOGGER = logging.getLogger("lspr_imaging_app.workflow")
_LISTED_CUBES = 5


class RawStackError(FileNotFoundError):
    """The folder holds raw frames that cannot be loaded; the message says why. A `FileNotFoundError` because to every
    caller it means "no loadable dataset here"."""


def has_raw_stack(folder: Path) -> bool:
    if not folder.is_dir():
        return False
    with os.scandir(folder) as entries:
        return any(raw_frame_number(entry.name) is not None for entry in entries)


def _list_frames(folder: Path) -> dict[int, tuple[Path, int]]:
    """N -> (path, size in bytes). `os.scandir` hands over the sizes with the listing (no extra disk call on Windows)."""
    frames: dict[int, tuple[Path, int]] = {}
    with os.scandir(folder) as entries:
        for entry in entries:
            number = raw_frame_number(entry.name)
            if number is None or not entry.is_file():
                continue
            if number in frames:
                raise RawStackError(f"Two raw files have the image number {number}: {frames[number][0].name} and {entry.name}.")
            frames[number] = (Path(entry.path), int(entry.stat().st_size))
    return frames


def _frame_file_bytes(frames: dict[int, tuple[Path, int]]) -> int:
    """The size of a complete frame of this run: the most common file size, checked against that file's own header."""
    usual = Counter(size for _path, size in frames.values()).most_common(1)[0][0]
    example = frames[min(number for number, (_path, size) in frames.items() if size == usual)][0]
    try:
        header = read_raw_header(example)
    except (OSError, ValueError) as exc:
        raise RawStackError(f"Cannot read the raw frames: {exc}") from exc
    if header.file_bytes != usual:
        raise RawStackError(f"{example.name}: its header describes {header.file_bytes:,} bytes, the file has {usual:,}.")
    return usual


def _check_frame_counter(frames: dict[int, tuple[Path, int]], numbers: list[int]) -> None:
    """Refuse a run in which (camera frame counter - file number) changes: see the module docstring."""

    def offset(position: int) -> int:
        number = numbers[position]
        try:
            return read_raw_header(frames[number][0]).frame_counter - number
        except (OSError, ValueError) as exc:
            raise RawStackError(f"Cannot read the raw frames: {exc}") from exc

    first = offset(0)
    if len(numbers) < 2 or offset(len(numbers) - 1) == first:
        return
    good, bad = 0, len(numbers) - 1
    while bad - good > 1:
        middle = (good + bad) // 2
        if offset(middle) == first:
            good = middle
        else:
            bad = middle
    raise RawStackError(
        f"The camera's frame counter jumps between {frames[numbers[good]][0].name} and {frames[numbers[bad]][0].name}: "
        "frames were probably lost, so the files from there on cannot be assigned to their LEDs. The run is not loaded."
    )


def _cube_list(cubes: list[int], present: dict[int, int], per_cube: int) -> str:
    listed = ", ".join(f"cube {cube}: {present.get(cube, 0)} of {per_cube} images" for cube in cubes[:_LISTED_CUBES])
    return listed + (", ..." if len(cubes) > _LISTED_CUBES else "")


def load_raw_stack_dataset(folder: Path) -> ImageDataset:
    """`folder`'s `RawImage_N.raw` files as an `ImageDataset` (records only, no pixels read). Acquisition metadata is not
    attached here (`dataset.io.load_acquisition_metadata` reads the times). Raises `RawStackError`."""
    frames = _list_frames(folder)
    if not frames:
        raise RawStackError(f"No RawImage_<number>.raw files found in {folder}")
    csv_path = find_evaluation_results_csv(folder)
    if csv_path is None:
        raise RawStackError(
            f"{folder.name} holds raw camera frames, but there is no {EVALUATION_RESULTS_CSV_NAME} in it or in the folder "
            "above. That file says which LED wavelengths were used (and when each cube was measured); copy it there."
        )
    try:
        wavelengths = read_run_wavelengths(csv_path)
    except (OSError, ValueError) as exc:
        raise RawStackError(str(exc)) from exc
    per_cube = len(wavelengths)

    file_bytes = _frame_file_bytes(frames)
    wrong_size = sorted(number for number, (_path, size) in frames.items() if size != file_bytes)
    usable = sorted(number for number, (_path, size) in frames.items() if size == file_bytes)
    _check_frame_counter(frames, usable)

    present: dict[int, int] = Counter((number - 1) // per_cube for number in usable)
    last_cube = (max(frames) - 1) // per_cube
    complete = [cube for cube in range(last_cube + 1) if present.get(cube, 0) == per_cube]
    incomplete = [cube for cube in range(last_cube + 1) if present.get(cube, 0) != per_cube]

    notes: list[str] = []
    if wrong_size:
        names = ", ".join(frames[number][0].name for number in wrong_size[:_LISTED_CUBES])
        more = ", ..." if len(wrong_size) > _LISTED_CUBES else ""
        notes.append(f"{len(wrong_size)} raw file(s) with a wrong size ignored ({names}{more}).")
    if incomplete:
        notes.append(f"{len(incomplete)} incomplete cube(s) skipped ({_cube_list(incomplete, present, per_cube)}).")
    for note in notes:
        _LOGGER.warning("%s: %s", folder.name, note)
    if not complete:
        raise RawStackError(f"No complete cube in {folder.name}: a cube needs all {per_cube} images. " + " ".join(notes))

    records = [
        ImageRecord(ImageKey(wavelength_nm=wavelengths[led], spectral_cube_index=cube), frames[cube * per_cube + led + 1][0])
        for cube in complete
        for led in range(per_cube)
    ]
    return ImageDataset(folder=folder, records=records, source_format=RAW_STACK_SOURCE_FORMAT, load_notes=tuple(notes))
