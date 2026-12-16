"""Runs automatic landmark detection off the GUI thread and installs the
result in `ChromaticModule`.

The pure computation is `auto_landmarks.detect_and_track`; this QObject is
only the thread/signal wrapper the rule in CLAUDE.md asks for ("Heavy work
reports progress and can be cancelled"):

- `task_progress(task_id, label, fraction, message)` is the app-wide progress
  shape - one signal a future shared loading indicator can listen to for any
  task. The Chromatic tab and `panels/task_indicator.TaskIndicator` consume it.
- `task_finished(task_id, outcome, message)` closes that shape: emitted once
  per run, after success, failure or cancel alike (`outcome` is "completed",
  "failed" or "cancelled"; `message` is a one-line result for the indicator
  and the log). It is emitted just before the specific `completed`/`failed`/
  `cancelled` signal.
- A **plain `threading.Thread`**, never `QThreadPool`: planes are read
  through `DatasetModule.load_plane` (an OME-Zarr read) and the zarr rule
  forbids pool workers there.
- Cross-thread `emit()` is queued onto the receiver's thread by Qt, so every
  slot (and every module mutation) runs on the GUI thread.

Everything the thread needs is snapshotted by value in `start()` (geometry
settings, the plane loader, wavelengths); the thread never reads a module.

**Results that cannot be installed as they are** (2026-12-16, `docs/corrections_tab_audit_2026-12-16.md` B3-B5):

- A result that arrives while an undo batch is open (a ROI, crop or rotate-line drag holds one from press to release) is **held** and
  installed when the batch closes: installing opens its own undo step, which cannot nest, and joining the drag's step would undo the
  correction with the drag. Until then the run still counts as running (Run is its Stop; Stop drops the held result).
- `abandon(reason)`: the caller saw something during the run that makes its result wrong for the images now (another dataset or session,
  a rotate / flip / crop). The thread is stopped, a held result is dropped, and the run ends as **failed** with ``reason``, so the user
  knows to run again. The thread reads planes through the live dataset, so without this it read the new dataset's frames.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal

from ..progress import Cancelled
from ..undo import undo_manager
from .background.model import BackgroundSettings
from .chromatic import wavelength_interpolation
from .chromatic.auto_landmarks import AutoLandmarkError, AutoLandmarkParams, AutoLandmarkResult, detect_and_track
from .chromatic.model import ChromaticLandmarkObservation
from .chromatic.module import ChromaticModule
from .chromatic.stability import StabilityResult, run_stability_check
from .geometry.model import GeometrySettings
from .preprocess import apply_preprocessing

logger = logging.getLogger(__name__)

TASK_ID = "chromatic_auto_landmarks"
TASK_LABEL = "Chromatic landmarks"


@dataclass(frozen=True)
class AutoDetectSummary:
    """What the tab shows after a successful run."""

    kept_count: int
    requested_count: int
    tracked_wavelength_count: int
    total_wavelength_count: int
    loo_mean_px: float
    loo_max_px: float
    feature_diameter_px: float
    dropped: tuple[str, ...]
    spread_fraction: tuple[float, float] = (1.0, 1.0)
    stability: StabilityResult | None = None
    """Only when the run was asked to check the stability of the correction over the run (`chromatic/stability.py`)."""
    stability_error: str = ""
    """The stability check itself broke (not one cube of it): why. The reference cube's correction is installed all the same."""


def _stability_sentence(stability: StabilityResult) -> str:
    """One line for the task indicator: the verdict and the worst cube."""
    worst = stability.worst
    if worst is None:
        return "stability: no other cube could be compared" if stability.failed else "stability: nothing to compare"
    verdict = "correction stable" if stability.stable else "correction NOT stable"
    return f"{verdict} over the run (worst {worst.max_px:.2f} px, cube {worst.cube_index})"


class ChromaticAutoDetect(QObject):
    task_progress = pyqtSignal(str, str, float, str)  # task_id, label, fraction 0..1, message
    completed = pyqtSignal(object)  # AutoDetectSummary
    failed = pyqtSignal(str)  # readable message
    cancelled = pyqtSignal()
    running_changed = pyqtSignal(bool)
    task_finished = pyqtSignal(str, str, str)  # task_id, outcome, message; once per run

    # Internal: thread -> GUI thread hand-off (result or error, never both).
    _finished = pyqtSignal(object, object)

    def __init__(self, chromatic: ChromaticModule, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._chromatic = chromatic
        self._thread: threading.Thread | None = None
        self._cancel_event = threading.Event()
        self._pending: dict | None = None
        self._held: tuple[object, dict] | None = None  # (outcome, pending): a finished result waiting for an open undo batch to close
        self._abandoned: str | None = None  # why this run's result must not be installed (`abandon`)
        self._finished.connect(self._on_finished)
        undo_manager.changed.connect(self._release_held)

    def is_running(self) -> bool:
        """A run is going on: its thread works, or its result waits for an undo batch to close."""
        return self._thread is not None or self._held is not None

    def start(
        self,
        *,
        cube_index: int,
        reference_wavelength_nm: float,
        image_keys: list[tuple[int, float]],
        landmark_count: int,
        sample_image_count: int,
        border_fraction: float,
        max_step_px: float,
        feature_diameter_px: float | None,
        geometry: GeometrySettings,
        load_plane: Callable[[int, float], np.ndarray],
        check_cubes: Sequence[int] = (),
        spectral_cubes: Sequence[int] = (),
        model_keys: list[tuple[int, float]] | None = None,
    ) -> None:
        """Begin a run. `image_keys` = every (cube, wavelength) a model is
        wanted for (dark frame excluded); the reference cube's own entries
        define the wavelengths to track.

        `check_cubes` (empty = no check): after the reference cube's fit, repeat the landmark search on these cubes and compare each one's
        correction with the reference cube's (`chromatic/stability.py`; `spectral_cubes` = every spectral cube, only to say where in the run
        each one lies). The reference cube's own fit is the baseline, so it is not repeated. The check changes nothing: the correction
        installed is the reference cube's, as without it. Cancelling at any point installs nothing, as before.

        ``model_keys``: every frame that gets a model (default ``image_keys``; `ChromaticModule.refit`)."""
        if self.is_running():
            raise RuntimeError("Automatic landmark detection is already running.")
        wavelengths = tuple(sorted({float(w) for c, w in image_keys if int(c) == int(cube_index)}))
        if len(wavelengths) < 2:
            self.failed.emit("The reference cube needs at least two wavelengths to measure chromatic shifts.")
            return
        # Same selection `ChromaticModule.refit` will make from the same inputs.
        samples = tuple(wavelength_interpolation.sampled_wavelengths(list(wavelengths), int(sample_image_count)))
        params = AutoLandmarkParams(
            reference_wavelength_nm=float(reference_wavelength_nm),
            all_wavelengths_nm=wavelengths,
            sample_wavelengths_nm=samples,
            landmark_count=int(landmark_count),
            border_fraction=float(border_fraction),
            max_step_px=float(max_step_px),
            feature_diameter_px=feature_diameter_px,
        )
        background = BackgroundSettings()  # flattening off: the contrast map does its own background removal

        def load_image(wavelength_nm: float) -> np.ndarray:
            return apply_preprocessing(load_plane(int(cube_index), float(wavelength_nm)), geometry, background)

        probes = tuple(int(c) for c in sorted(set(check_cubes)) if int(c) != int(cube_index))
        use_similarity = self._chromatic.settings().chromatic_landmark_model == "similarity"
        self._pending = dict(
            cube_index=int(cube_index),
            reference_wavelength_nm=float(reference_wavelength_nm),
            image_keys=list(image_keys),
            model_keys=None if model_keys is None else list(model_keys),
            sample_image_count=int(sample_image_count),
            total_wavelengths=len(wavelengths),
        )
        self._cancel_event.clear()
        self._abandoned = None

        def report(fraction: float, message: str) -> None:
            self.task_progress.emit(TASK_ID, TASK_LABEL, fraction, message)

        def load_other(cube: int, wavelength_nm: float) -> np.ndarray:
            return apply_preprocessing(load_plane(int(cube), float(wavelength_nm)), geometry, background)

        def work() -> None:
            outcome: tuple[AutoLandmarkResult, StabilityResult | None, str] | None = None
            error: BaseException | None = None
            try:
                # Every cube costs about the same (the sampled wavelengths' image reads), so the bar gives each one an equal share.
                shares = 1 + len(probes)
                result = detect_and_track(
                    params,
                    load_image,
                    progress=lambda fraction, message: report(fraction / shares, message),
                    cancelled=self._cancel_event.is_set,
                )
                stability, stability_error = None, ""
                if probes:
                    try:
                        stability = run_stability_check(
                            params,
                            int(cube_index),
                            result,
                            probes,
                            load_other,
                            spectral_cubes=tuple(spectral_cubes),
                            use_similarity=use_similarity,
                            progress=lambda fraction, message: report((1.0 + fraction * len(probes)) / shares, message),
                            cancelled=self._cancel_event.is_set,
                        )
                    except Cancelled:
                        raise
                    except Exception as exc:  # the check only reports; it must not throw away the reference fit (audit B2)
                        logger.error("The chromatic stability check failed; the reference cube's correction is installed", exc_info=exc)
                        stability_error = f"{type(exc).__name__}: {exc}"
                outcome = (result, stability, stability_error)
            except BaseException as exc:  # noqa: BLE001 - nothing may escape a thread silently
                error = exc
            self._finished.emit(outcome, error)

        self._thread = threading.Thread(target=work, name="chromatic-auto-landmarks", daemon=True)
        self.running_changed.emit(True)
        self._thread.start()

    def cancel(self) -> None:
        """Stop the run. A result waiting for an undo batch is dropped at once (its thread is already done)."""
        self._cancel_event.set()
        if self._held is not None and self._thread is None:
            self._held = None
            self._end("cancelled", "")

    def abandon(self, reason: str) -> None:
        """The images changed under the run (another dataset or session, a rotate / flip / crop): stop it and end it as failed with
        ``reason`` instead of installing a result made for other images. A no-op when nothing runs."""
        if not self.is_running():
            return
        self._abandoned = reason
        self._cancel_event.set()
        if self._held is not None and self._thread is None:
            self._held = None
            self._end("failed", reason)

    def _end(self, outcome: str, message: str) -> None:
        """Close the run: `running_changed(False)`, then `task_finished` and the specific signal (`failed` / `cancelled`)."""
        self.running_changed.emit(False)
        self.task_finished.emit(TASK_ID, outcome, message)
        if outcome == "failed":
            self.failed.emit(message)
        elif outcome == "cancelled":
            self.cancelled.emit()

    def shutdown(self) -> None:
        """Application is quitting: stop the thread and wait briefly, so it
        never emits into a widget Qt is tearing down (same reason
        `ImageRenderer.stop` is hooked to `aboutToQuit`)."""
        self._cancel_event.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=5.0)

    def _on_finished(self, outcome: object, error: object) -> None:
        thread, self._thread = self._thread, None
        pending, self._pending = self._pending, None
        if thread is not None:
            thread.join(timeout=1.0)
        if self._abandoned is not None:
            self._end("failed", self._abandoned)
            return
        if isinstance(error, Cancelled):
            self._end("cancelled", "")
            return
        if isinstance(error, AutoLandmarkError):
            self._end("failed", str(error))
            return
        if error is not None:
            logger.error("Automatic chromatic landmark detection crashed", exc_info=error)
            self._end("failed", f"Unexpected error: {error}")
            return
        assert isinstance(outcome, tuple) and pending is not None
        self._held = (outcome, pending)
        self._release_held()

    def _release_held(self) -> None:
        """Install the held result, unless an undo batch (a drag) is still open: then `undo_manager.changed` brings us back."""
        if self._held is None or undo_manager.batch_open or undo_manager.replaying:
            return
        (result, stability, stability_error), pending = self._held
        self._held = None
        assert isinstance(result, AutoLandmarkResult)
        try:
            self._apply(result, pending)
        except ValueError as exc:
            self._end("failed", str(exc))
            return
        message = (
            f"{result.kept_count}/{result.requested_count} landmarks kept, "
            f"{len(result.wavelengths_nm)}/{pending['total_wavelengths']} wavelengths tracked"
            + ("" if stability is None else f"; {_stability_sentence(stability)}")
            + (f"; stability check failed: {stability_error}" if stability_error else "")
        )
        self.running_changed.emit(False)
        self.task_finished.emit(TASK_ID, "completed", message)
        self.completed.emit(
            AutoDetectSummary(
                kept_count=result.kept_count,
                requested_count=result.requested_count,
                tracked_wavelength_count=len(result.wavelengths_nm),
                total_wavelength_count=pending["total_wavelengths"],
                loo_mean_px=result.loo_mean_px,
                loo_max_px=result.loo_max_px,
                feature_diameter_px=result.feature_diameter_px,
                dropped=result.dropped,
                spread_fraction=result.spread_fraction,
                stability=stability,
                stability_error=stability_error,
            )
        )

    def _apply(self, result: AutoLandmarkResult, pending: dict) -> None:
        cube = pending["cube_index"]
        observations = [
            ChromaticLandmarkObservation(
                landmark_id=landmark + 1,
                spectral_cube_index=cube,
                wavelength_nm=float(wavelength),
                x_px=float(result.positions_px[index, landmark, 0]),
                y_px=float(result.positions_px[index, landmark, 1]),
            )
            for index, wavelength in enumerate(result.wavelengths_nm)
            for landmark in range(result.kept_count)
        ]
        self._chromatic.apply_automatic_result(
            sample_image_count=pending["sample_image_count"],
            reference_key=(cube, pending["reference_wavelength_nm"]),
            observations=observations,
            image_keys=pending["image_keys"],
            model_keys=pending["model_keys"],
        )
