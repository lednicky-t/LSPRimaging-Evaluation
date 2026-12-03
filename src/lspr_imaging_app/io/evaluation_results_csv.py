"""Read the `EvaluationResults.csv` that comes with a `RawImage_<N>.raw` run (2026-12-03).

The file is written by the software that measured the run, one row per (cube, ROI pair). Only the run's description is read
here: the LED wavelengths, the time of every cube and the pump notes. Its evaluation results (`EvalValue`, `Absorbance`)
are not imported.

**Wavelengths** (`Wavelengths`, ';'-separated, one per LED, in the order the LEDs were captured) are repeated on every row;
a file where they change from one cube to the next is refused (a cube's first row is the one read).

**Times come from `ElapsedSeconds`, not from `Timestamp`.** `ElapsedSeconds` steps by the same 3.1999 s from cube to cube
for the whole example run (72 min, 1161 cubes), and its first value, 2.9999 s, is 15/16 of that step: it is a frame clock,
read at a cube's last LED. `Timestamp` agrees with it (and with the raw files' own modification times) for the first
~30 cubes, then falls behind steadily, to 625 s at the end, while its step grows from 3.2 to 4.2 s: it is when the PC got to
the row. `Timestamp` is used only once, to place the run on the calendar: run start = first row's Timestamp - its
ElapsedSeconds. So the app's time axis shows the file's `ElapsedSeconds`.

One time per cube is recorded, so every image of a cube gets that time (per-image times are not made up).
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from lspr_core import ImagingAcquisitionMetadata, ImagingCommentEvent, ImagingCubeTiming

SOURCE_FORMAT_RAW_EVALUATION_RESULTS_CSV = "lspri_raw_evaluation_results_csv"
EVALUATION_RESULTS_CSV_NAME = "EvaluationResults.csv"

_REQUIRED_COLUMNS = ("Timestamp", "ElapsedSeconds", "BlockIndex", "PairIndex", "Wavelengths")
_REPORT_EVERY_ROWS = 20_000

Progress = Callable[[float, str], None]


def find_evaluation_results_csv(folder: Path) -> Path | None:
    """`EvaluationResults.csv` in `folder` or directly above it (images kept in a subfolder of the run). Deliberately not
    searched further up: a file from another run must not describe these images."""
    for candidate in (folder, folder.parent):
        path = candidate / EVALUATION_RESULTS_CSV_NAME
        if path.is_file():
            return path
    return None


def _columns(header: list[str]) -> dict[str, int]:
    return {name.strip(): position for position, name in enumerate(header)}


def is_evaluation_results_csv(path: Path) -> bool:
    """Judged from the header row alone, whatever the file is called. Never raises."""
    try:
        with path.open("rb") as handle:
            first = handle.read(4096).decode("utf-8-sig", errors="replace").splitlines()[0]
        names = _columns(next(csv.reader([first])))
    except (OSError, IndexError, StopIteration, csv.Error):
        return False
    return all(name in names for name in _REQUIRED_COLUMNS)


def _parse_wavelengths(text: str, name: str) -> tuple[float, ...]:
    try:
        wavelengths = tuple(float(value) for value in text.split(";") if value.strip())
    except ValueError as exc:
        raise ValueError(f"{name}: the Wavelengths column is not a ';'-separated list of numbers: {text[:80]!r}") from exc
    if not wavelengths or any(not value > 0 for value in wavelengths) or len(set(wavelengths)) != len(wavelengths):
        raise ValueError(f"{name}: the Wavelengths column must list different positive wavelengths, one per LED: {text[:80]!r}")
    return wavelengths


def _open_rows(handle, name: str) -> tuple[dict[str, int], int]:
    header = next(csv.reader([handle.readline()]), [])
    columns = _columns(header)
    missing = [column for column in _REQUIRED_COLUMNS if column not in columns]
    if missing:
        raise ValueError(f"{name}: not an evaluation-results file (missing column(s): {', '.join(missing)}).")
    return columns, len(header)


def read_run_wavelengths(path: Path) -> tuple[float, ...]:
    """The LED wavelengths in capture order, from the first data row only (the file can be well over 100 MB)."""
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        columns, width = _open_rows(handle, path.name)
        for row in csv.reader(handle):
            if len(row) >= width:
                return _parse_wavelengths(row[columns["Wavelengths"]], path.name)
    raise ValueError(f"{path.name}: has no data rows, so the LED wavelengths are unknown.")


@dataclass(frozen=True)
class RunCube:
    elapsed_s: float
    comment: str


@dataclass(frozen=True)
class RunLog:
    wavelengths_nm: tuple[float, ...]
    start_unix_ms: int
    cubes: dict[int, RunCube]


_last_read: tuple[tuple[str, int, int], RunLog] | None = None
"""The last file read, keyed by (path, size, modification time): a second question about the same unchanged file (an
export or a manual import after the load) does not spend the ~2 s again."""


def read_run_log(path: Path, *, progress: Progress | None = None) -> RunLog:
    """Every cube's time and pump note. Rows after the first of a cube only repeat them. A row cut short (a file copied
    while still being written) is skipped. `progress(fraction, message)` may raise to cancel."""
    global _last_read
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    kept = _last_read
    if kept is not None and kept[0] == key:
        return kept[1]
    log = _parse_run_log(path, stat.st_size, progress)
    _last_read = (key, log)
    return log


def _parse_run_log(path: Path, size: int, progress: Progress | None) -> RunLog:
    name = path.name
    cubes: dict[int, RunCube] = {}
    wavelength_text: str | None = None
    wavelengths: tuple[float, ...] = ()
    start_unix_ms = 0
    first_block: int | None = None
    done_chars = 0

    def counted(lines) -> Iterator[str]:
        nonlocal done_chars
        for line in lines:
            done_chars += len(line)
            yield line

    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        columns, width = _open_rows(handle, name)
        comment_column = columns.get("PumpStepComment")
        step_column = columns.get("PumpStepId")
        for number, row in enumerate(csv.reader(counted(handle))):
            if progress is not None and number % _REPORT_EVERY_ROWS == 0:
                progress(min(done_chars / max(size, 1), 1.0), f"reading {name} ({size / 1e6:.0f} MB)")
            if len(row) < width:
                continue
            try:
                block = int(row[columns["BlockIndex"]])
                if block in cubes:
                    continue
                elapsed_s = float(row[columns["ElapsedSeconds"]])
            except ValueError:
                continue
            text = row[columns["Wavelengths"]]
            if text != wavelength_text:
                parsed = _parse_wavelengths(text, name)
                if wavelength_text is not None and parsed != wavelengths:
                    raise ValueError(f"{name}: the wavelengths change at cube {block}; one run must use one set of LEDs.")
                wavelength_text, wavelengths = text, parsed
            if first_block is None or block < first_block:
                try:
                    stamp = datetime.fromisoformat(row[columns["Timestamp"]].strip().replace("Z", "+00:00"))
                except ValueError as exc:
                    raise ValueError(f"{name}: cube {block} has an unreadable Timestamp: {row[columns['Timestamp']]!r}") from exc
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)  # as the legacy import: reproducible on any machine
                first_block = block
                start_unix_ms = round((stamp.timestamp() - elapsed_s) * 1000.0)
            comment = row[comment_column].strip() if comment_column is not None else ""
            step = row[step_column].strip() if step_column is not None else ""
            cubes[block] = RunCube(elapsed_s, comment or (f"Pump step {step}" if step else ""))
    if not cubes:
        raise ValueError(f"{name}: has no readable data rows.")
    return RunLog(wavelengths, start_unix_ms, cubes)


def import_evaluation_results_metadata(path: Path, *, progress: Progress | None = None) -> ImagingAcquisitionMetadata:
    """The run's wavelengths, cube times and pump notes as `ImagingAcquisitionMetadata` (cube = `BlockIndex`)."""
    log = read_run_log(path, progress=progress)
    timings: list[ImagingCubeTiming] = []
    events: list[ImagingCommentEvent] = []
    noted = any(cube.comment for cube in log.cubes.values())
    previous: str | None = None
    for block in sorted(log.cubes):
        cube = log.cubes[block]
        at_ms = log.start_unix_ms + round(cube.elapsed_s * 1000.0)
        timings.extend(
            ImagingCubeTiming(spectral_cube_index=block, wavelength_nm=wavelength, acquired_at_unix_ms=at_ms)
            for wavelength in log.wavelengths_nm
        )
        # Only the changes, and nothing at all for a run without pump notes. An empty note ends a step (idle).
        if noted and cube.comment != previous:
            events.append(ImagingCommentEvent(acquired_at_unix_ms=at_ms, comment=cube.comment))
            previous = cube.comment
    started = datetime.fromtimestamp(log.start_unix_ms / 1000.0, tz=timezone.utc)
    return ImagingAcquisitionMetadata(
        source_format=SOURCE_FORMAT_RAW_EVALUATION_RESULTS_CSV,
        started_at_utc=started.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        wavelengths_nm=sorted(log.wavelengths_nm),
        image_timings=timings,
        comment_events=events,
    )
