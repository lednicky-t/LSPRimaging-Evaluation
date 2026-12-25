"""``PositionCheckModule``: the position check of the Image panel's Analysis tab as a module, on the position engine.

How far the image moves in each frame, against the **same wavelength of one reference cube** (`image_tools/position/engine.py`). A sample ROI and its
reference ROI sit at fixed pixels, so a moving image adds noise or a trend to their numbers. It reads one frame in every N **in recording order**
(the density, `run(every)`, default 5; 1 = every frame; maintainer: a skipped frame is skipped time, so the measured frames are spread
evenly in time across cube boundaries, and every cube keeps at least one). The correction uses one shift per cube (the median of its measured
frames); a cube without one is interpolated in time (`correction_table`). There is no quick check of one wavelength per cube; a quick result an older file holds is left in
the file and not shown.

**Run on request**, off the GUI thread (`analysis/position_check.py`, worker processes). The result is saved in the session, ``analysis/position.h5``
(`analysis/position_store.py`), and read back when the session is opened or the result is asked for. The result itself changes no number; the
optional position correction is made from it (`correction_table`) and applied by `image_tools/corrections/` when the user switches it on.

The reference cube comes from the app (no choice of its own): the cube of the reference frame (the frame the chromatic correction's Run
uses too, one reference for both corrections), else the first cube. A result records the cube it used, and is out of date when the
reference frame has moved to another cube since.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ..analysis.check_report import CheckReport
from ..analysis.position_check import (
    DEFAULT_EVERY, DEFAULT_SECONDS_PER_FRAME, PositionCheckRequest, Sampling, max_every, recording_order, run_position_check, sample_frames,
)
from ..analysis.position_store import FILE_NAME, FULL, PositionFileError, PositionResult, geometry_key, new_result, read_results, save_result
from ..analysis.position_summary import CubePosition, PositionEvent, StepPosition, build_report, cube_position, find_events, step_position
from ..dataset.model import is_dark_frame_wavelength
from ..image_tools.corrections.position_table import DEFAULT_Q_PX, PositionTable, build_table
from ..image_tools.geometry.transform import spatial_output_shape
from ..image_tools.position import engine
from ..progress import Cancelled
from ..storage.session_index import session_dir_for
from .background_run import BackgroundRun

if TYPE_CHECKING:  # only used in annotations
    from ..dataset.module import DatasetModule
    from ..image_tools.geometry.module import GeometryModule
    from ..storage.session_coordinator import SessionCoordinator
    from .experiment_plan_module import ExperimentPlanModule
    from .reference_frame_module import ReferenceFrameModule

logger = logging.getLogger(__name__)

Steps = tuple[tuple[str, tuple[int, ...]], ...]  # (step label, the cubes wholly inside it)


@dataclass(frozen=True)
class PositionView:
    """Everything a window shows of one result, worked out off the GUI thread."""

    result: PositionResult
    series: CubePosition
    events: tuple[PositionEvent, ...]
    report: CheckReport
    steps: tuple[StepPosition, ...] = ()


@dataclass(frozen=True)
class _Outcome:
    views: dict[str, PositionView]
    depth: str | None  # the depth to show; None: cancelled
    save_error: str = ""  # the measurement is there, writing it into the session failed
    measured: tuple[int, float] = (0, 0.0)  # (frames measured, wall seconds): this machine's speed, for the next estimate


REGROUP_DELAY_MS = 200  # after the last change of the experiment steps


def _view(result: PositionResult, steps: Steps) -> PositionView:
    series = cube_position(result)
    return PositionView(result, series, tuple(find_events(result, series)), build_report(result, steps), step_position(series, steps))


class PositionCheckModule(QObject):
    state_changed = pyqtSignal()
    """A run began or ended, a result was read or dropped, or what the reference cube follows from changed: re-read."""
    notice = pyqtSignal(str)
    """A plain sentence for the user: nothing can be measured, and why."""
    started = pyqtSignal(str)
    progress = pyqtSignal(float, str)
    finished = pyqtSignal(str, str)
    """("completed" | "failed" | "cancelled", message). Reading a saved result does not emit it."""

    def __init__(
        self, dataset: DatasetModule, experiment_plan: ExperimentPlanModule, geometry: GeometryModule,
        reference_frame: ReferenceFrameModule, session_coordinator: SessionCoordinator, parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._dataset = dataset
        self._plan = experiment_plan
        self._geometry = geometry
        self._reference_frame = reference_frame
        self._sessions = session_coordinator
        self._views: dict[str, PositionView] = {}
        self._shown: str | None = None
        self._failure: str | None = None
        self._epoch = self._run_epoch = 0  # `clear` moves the epoch on: a run of an earlier one is not shown, even if it had just finished
        self.processes: int | None = None  # None = automatic (`lspr_core.perf`); tests set 1
        self.seconds_per_frame = DEFAULT_SECONDS_PER_FRAME  # wall time per measured frame of the last run here (the presenter remembers it)
        self._order: tuple[object, tuple[tuple[int, float], ...], dict] | None = None  # (dataset key, frames in recording order, their times)
        self._run = BackgroundRun("position", self)
        self._run.done.connect(self._on_done)
        self._run.progress.connect(self.progress)
        self._reader = BackgroundRun("position-read", self)
        self._reader.done.connect(self._on_read)
        self._load_later = QTimer(self)  # reading after a session change waits until every module has restored it (the plan's steps go into the report)
        self._load_later.setSingleShot(True)
        self._load_later.timeout.connect(self.load_saved)
        self._regroup_later = QTimer(self)  # one drag of a step edge changes the plan at every mouse move
        self._regroup_later.setSingleShot(True)
        self._regroup_later.setInterval(REGROUP_DELAY_MS)
        self._regroup_later.timeout.connect(self._regroup)
        experiment_plan.steps_changed.connect(lambda _reason: self._regroup_later.start())
        dataset.dataset_cleared.connect(self.clear)
        dataset.dataset_loaded.connect(lambda *_args: self._forget_order())
        dataset.metadata_changed.connect(lambda *_args: self._forget_order())  # the order comes from the frames' times
        session_coordinator.active_session_changed.connect(self._on_session_changed)
        for changed in (geometry.geometry_changed, reference_frame.reference_frame_changed):
            changed.connect(lambda *_args: self.state_changed.emit())  # out of date, or another reference cube from now on

    # -- what there is ----------------------------------------------------------------------------------------------------------

    def view(self) -> PositionView | None:
        """The result being shown."""
        return self._views.get(self._shown) if self._shown is not None else None

    def report(self) -> CheckReport | None:
        view = self.view()
        return None if view is None else view.report

    def stale_reason(self) -> str:
        """Why the shown result no longer describes the images as they are now; empty when it does."""
        view = self.view()
        if view is None:
            return ""
        result = view.result
        if result.algorithm_version != engine.ALGORITHM_VERSION:
            return "it was measured by another version of the position check"
        if result.geometry != geometry_key(self._geometry.settings()):
            return "rotate, flip or crop has changed since"
        shape = self._image_shape()
        if shape is not None and tuple(result.run.shape) != shape:
            return (f"it was measured on images of {result.run.shape[1]} x {result.run.shape[0]} px, they are {shape[1]} x {shape[0]} px now "
                    "(the image shows only the measured area)")
        cubes = set(self._dataset.spectral_cubes())
        measured = {int(c) for c in view.series.cubes}
        current = self.reference_cube()
        if current is not None and current[0] != result.run.reference_cube:
            return f"the reference frame is now in cube {current[0]} (it was measured against cube {result.run.reference_cube})"
        if not measured <= cubes or result.run.reference_cube not in cubes:
            return "it holds cubes this dataset does not have"
        if len(cubes - measured) > 0:
            return f"{len(cubes - measured)} cubes of the dataset are not in it"
        return ""

    def _image_shape(self) -> tuple[int, int] | None:
        """(height, width) of the images the check measures (after rotate / flip / crop); None without a dataset."""
        grid = self._dataset.pixel_grid()
        if grid is None:
            return None
        settings = self._geometry.settings()
        if not settings.image_tools_enabled:
            return grid.shape
        height, width = spatial_output_shape(grid.shape, settings)
        return (int(height), int(width))

    def correction_table(self, base_cube: int | None, q_px: float = DEFAULT_Q_PX) -> tuple[PositionTable | None, str]:
        """The position correction made from the shown result (`image_tools/corrections/position_table.build_table`): one snapped shift per cube
        of the dataset, unmeasured cubes interpolated in time. ``base_cube``: the chromatic correction's cube (None = the position reference).
        Returns (table, "") or (None, why not) - no result, or an out-of-date one: never correct by a result that no longer fits the images."""
        view = self.view()
        if view is None:
            return None, "Run the position check first: the correction is made from its result."
        why = self.stale_reason()
        if why:
            return None, f"The position check is out of date ({why}): run it again before applying the correction."
        cubes = tuple(int(c) for c in self._dataset.spectral_cubes())
        times = {c: self._dataset.cube_start_seconds(c) for c in cubes}
        series, run = view.series, view.result.run
        try:
            table = build_table(
                series.cubes, series.shift_px, series.angle_rad, dataset_cubes=cubes, shape=run.shape, reference_cube=run.reference_cube,
                base_cube=base_cube, q_px=q_px, cube_times_s=times if all(t is not None for t in times.values()) else None,
                engine_version=view.result.algorithm_version, measured_at_utc=view.result.created_at_utc,
            )
        except ValueError as exc:
            return None, str(exc)
        return table, ""

    def failure(self) -> str | None:
        return self._failure

    def is_running(self) -> bool:
        return self._run.is_running()

    def file_path(self) -> Path | None:
        home, session_id = self._dataset.dataset_home(), self._sessions.active_session_id()
        if home is None or session_id is None:
            return None
        return session_dir_for(home, session_id) / "analysis" / FILE_NAME

    def _regroup(self) -> None:
        """The experiment steps changed: group the measured cubes into them again (the report's table and the per-step numbers). Nothing is measured
        again and nothing is saved: the shifts are the same."""
        if self._run.is_running() or self._reader.is_running():
            self._regroup_later.start()  # what they bring was grouped by the steps of before
            return
        if not self._views:
            return
        steps = self._steps(tuple(int(c) for c in self._dataset.spectral_cubes()))
        self._views = {
            depth: replace(view, report=build_report(view.result, steps), steps=step_position(view.series, steps)) for depth, view in self._views.items()
        }
        self.state_changed.emit()

    # -- the reference cube -------------------------------------------------------------------------------------------------------

    def reference_cube(self) -> tuple[int, str] | None:
        """(the cube every frame is compared with, why this one); None without a dataset."""
        cubes = tuple(int(c) for c in self._dataset.spectral_cubes())
        if not cubes:
            return None
        frame = self._reference_frame.manual_frame()  # the one reference: the chromatic correction's Run reads the same frame
        if frame is not None and frame[0] in cubes:
            return int(frame[0]), "the cube of the reference frame"
        return cubes[0], "the first cube"

    # -- the density: which frames are measured ----------------------------------------------------------------------------------

    def _paths(self) -> dict[tuple[int, float], str]:
        return {key: str(record.path) for key, record in self._dataset.record_map().items() if not is_dark_frame_wavelength(key[1])}

    def _forget_order(self) -> None:
        self._order = None

    def _recording_order(self) -> tuple[tuple[tuple[int, float], ...], dict]:
        """The dataset's spectral frames in recording order and their times (Unix ms; empty without acquisition timing). Worked out once per
        dataset: the density pop-up asks at every step of its spin box."""
        if not self._dataset.spectral_cubes():  # no dataset
            return (), {}
        records = self._dataset.record_map()
        key = (self._dataset.dataset_home(), len(records))
        if self._order is None or self._order[0] != key:
            times = self._dataset.frame_times_unix_ms()
            self._order = (key, recording_order(self._paths(), times), times)
        return self._order[1], self._order[2]

    def max_every(self) -> int:
        """The sparsest density that still measures every cube (the fewest frames a cube has)."""
        return max_every(self._recording_order()[0])

    def sampling(self, every: int) -> Sampling:
        """What a check at density ``every`` (one frame in every ``every``, in recording order) would measure; ``every`` is held to 1..`max_every`."""
        ordered, times = self._recording_order()
        return sample_frames(ordered, min(max(int(every), 1), max_every(ordered)), times)

    def estimate_seconds(self, sampling: Sampling) -> float:
        """About how long a check of ``sampling`` takes on this machine (the last run's speed; a measured default before the first)."""
        return len(sampling.frames) * self.seconds_per_frame

    # -- running ----------------------------------------------------------------------------------------------------------------

    def run(self, every: int = DEFAULT_EVERY) -> bool:
        """Start the check of one frame in every ``every`` (recording order; 1 = every frame), off the GUI thread. True if started; False, with a
        `notice`, if not."""
        cubes = tuple(int(c) for c in self._dataset.spectral_cubes())
        reference = self.reference_cube()
        if reference is None:
            self.notice.emit("Open a dataset first: the position is measured on its images.")
            return False
        if len(cubes) < 2:
            self.notice.emit("The position is measured between cubes: this dataset has only one.")
            return False
        paths = self._paths()
        if not any(cube == reference[0] for cube, _w in paths):
            self.notice.emit(f"Cube {reference[0]}, the position reference, has no spectral image.")
            return False
        sampling = self.sampling(every)
        depth, what = FULL, ("every frame" if sampling.every == 1 else f"one frame in {sampling.every}")
        request = PositionCheckRequest(paths, tuple(sorted(sampling.frames)), reference[0], self._geometry.settings())
        self._failure = None
        self._reader.cancel()
        self._run_epoch = self._epoch
        self._run.start(self._work(depth, request, self.file_path(), self._steps(cubes), self._dataset.dataset_home()))
        self.started.emit(f"position check, {what}")
        self.state_changed.emit()
        return True

    def cancel(self) -> None:
        self._run.cancel()

    def _steps(self, cubes: tuple[int, ...]) -> Steps:
        steps = self._plan.steps()
        if not steps:
            return ()
        membership = self._plan.membership(cubes, steps)
        return tuple(
            (f"{step.order}: {step.label}" if step.order else str(step.label), tuple(c for c, used in zip(cubes, membership.used[k]) if used))
            for k, step in enumerate(membership.steps)
        )

    def _work(
        self, depth: str, request: PositionCheckRequest, path: Path | None, steps: Steps, home: Path | None,
    ) -> Callable[[Callable[[], bool], Callable[[float, str], None]], _Outcome]:
        processes, views = self.processes, dict(self._views)

        def work(cancelled: Callable[[], bool], report: Callable[[float, str], None]) -> _Outcome:
            start = time.perf_counter()
            try:
                run = run_position_check(request, processes=processes, progress=report, cancelled=cancelled)
            except Cancelled:
                return _Outcome({}, None)
            measured = (len(request.frames), time.perf_counter() - start)
            result = new_result(depth, run, request.geometry, request.params)
            save_error = ""
            if path is not None:
                try:
                    save_result(path, result, dataset_label="" if home is None else home.name)
                    for other, stored in read_results(path).items():  # the other depth may not have been read from the session yet
                        if other != depth:
                            views[other] = _view(stored, steps)
                except (OSError, PositionFileError) as exc:
                    logger.warning("Could not save the position result to %s: %s", path, exc)
                    save_error = str(exc)
            views[depth] = _view(result, steps)
            return _Outcome(views, depth, save_error, measured)

        return work

    def _on_done(self, token: object, outcome: object, error: object) -> None:
        if not self._run.is_current(token):
            return
        if self._run_epoch != self._epoch:  # the dataset or session it was started in is gone
            self.finished.emit("cancelled", "")
        elif isinstance(error, BaseException):
            self._failure = f"{type(error).__name__}: {error}"
            self.finished.emit("failed", self._failure)
        elif not isinstance(outcome, _Outcome) or outcome.depth is None:
            self.finished.emit("cancelled", "")
        else:
            self._views, self._shown, self._failure = outcome.views, outcome.depth, None
            frames, seconds = outcome.measured
            if frames >= 50:  # a tiny run is mostly start-up: it would make the estimate far too long
                self.seconds_per_frame = seconds / frames
            self.finished.emit("completed", self._views[outcome.depth].report.summary)
            if outcome.save_error:  # after `finished`, so that this is what stays on the status bar
                self.notice.emit(f"The position result is shown but could not be saved in the session: {outcome.save_error}")
        self.state_changed.emit()

    # -- the saved result -------------------------------------------------------------------------------------------------------

    def load_saved(self) -> None:
        """Read the session's saved results, off the GUI thread; `state_changed` when they are in."""
        path = self.file_path()
        if path is None or self.is_running() or not path.is_file():
            return
        steps = self._steps(tuple(int(c) for c in self._dataset.spectral_cubes()))

        def work(_cancelled, _report):
            results = read_results(path)
            return {FULL: _view(results[FULL], steps)} if FULL in results else {}  # a retired quick result stays in the file, unshown

        self._reader.start(work)

    def _on_read(self, token: object, views: object, error: object) -> None:
        if not self._reader.is_current(token) or self.is_running():
            return
        if isinstance(error, BaseException):
            self._failure = str(error) if isinstance(error, PositionFileError) else f"{type(error).__name__}: {error}"
            self.notice.emit(f"The saved position result could not be read: {self._failure}")
        elif isinstance(views, dict) and views:
            self._views, self._failure = views, None
            latest = max(views, key=lambda d: views[d].result.created_at_utc)
            self._shown = self._shown if self._shown in views else latest
        self.state_changed.emit()

    def _on_session_changed(self, _root: object) -> None:
        self.clear()
        self._load_later.start(0)

    def clear(self) -> None:
        """Another dataset or session: drop what is shown and stop a run."""
        self._epoch += 1
        self._run.cancel()
        self._reader.cancel()
        self._views, self._shown, self._failure = {}, None, None
        self.state_changed.emit()

    def shutdown(self) -> None:
        self._load_later.stop()
        self._reader.shutdown()
        self._run.shutdown()
