"""``PositionCheckModule``: the position check of the Image panel's Analysis tab as a module (2026-11-07; rebuilt 2026-12-05 on the position engine).

How far the image moves in each frame, against the **same wavelength of one reference cube** (`image_tools/position/engine.py`). A sample ROI and its
reference ROI sit at fixed pixels, so a moving image adds noise or a trend to their numbers. It reads every frame (the
**full** check; the quick check of one wavelength per cube was retired on 2026-12-06, maintainer: the offsets are to be corrected, so every frame is
needed). A quick result an older file holds is left in the file and not shown.

**Run on request**, off the GUI thread (`analysis/position_check.py`, worker processes). The result is saved in the session, ``analysis/position.h5``
(`analysis/position_store.py`), and read back when the session is opened or the result is asked for. It changes no number: nothing uses it to correct yet.

The reference cube comes from the app (no choice of its own since 2026-12-05): the cube of the reference frame (the frame the chromatic correction's Run
uses too, one reference for both corrections since 2026-12-06), else the first cube. A result records the cube it used, and is out of date when the
reference frame has moved to another cube since.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ..analysis.check_report import CheckReport
from ..analysis.position_check import PositionCheckRequest, run_position_check
from ..analysis.position_store import FILE_NAME, FULL, PositionFileError, PositionResult, geometry_key, new_result, read_results, save_result
from ..analysis.position_summary import CubePosition, PositionEvent, StepPosition, build_report, cube_position, find_events, step_position
from ..dataset.model import is_dark_frame_wavelength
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

    # -- running ----------------------------------------------------------------------------------------------------------------

    def run(self) -> bool:
        """Start the check of every frame, off the GUI thread. True if started; False, with a `notice`, if not."""
        cubes = tuple(int(c) for c in self._dataset.spectral_cubes())
        reference = self.reference_cube()
        if reference is None:
            self.notice.emit("Open a dataset first: the position is measured on its images.")
            return False
        if len(cubes) < 2:
            self.notice.emit("The position is measured between cubes: this dataset has only one.")
            return False
        paths = {key: str(record.path) for key, record in self._dataset.record_map().items() if not is_dark_frame_wavelength(key[1])}
        if not any(cube == reference[0] for cube, _w in paths):
            self.notice.emit(f"Cube {reference[0]}, the position reference, has no spectral image.")
            return False
        depth, frames, what = FULL, tuple(sorted(paths)), "every frame"
        request = PositionCheckRequest(paths, frames, reference[0], self._geometry.settings())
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
            try:
                run = run_position_check(request, processes=processes, progress=report, cancelled=cancelled)
            except Cancelled:
                return _Outcome({}, None)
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
            return _Outcome(views, depth, save_error)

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
