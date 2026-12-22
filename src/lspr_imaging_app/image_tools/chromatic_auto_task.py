"""Runs automatic landmark detection off the GUI thread and installs the result in `ChromaticModule`.

The pure computation is `auto_landmarks.detect_and_track` (plus the optional stability check over other cubes); this is its
`ThreadedTask` (plain thread, progress, Cancel, one `task_finished` per run, consumed by the Chromatic tab and the status-bar
`TaskIndicator`). Everything the thread needs is snapshotted by value in `start()`; the thread never reads a module.

**Results that cannot be installed as they are** (`docs/corrections_tab_audit_2026-12-16.md` B3-B5):

- A result that arrives while an undo batch is open (a ROI, crop or rotate-line drag holds one from press to release) is **held**
  (`_may_install_now`) and installed when the batch closes: installing opens its own undo step, which cannot nest, and joining the
  drag's step would undo the correction with the drag. Until then the run still counts as running (Run is its Stop; Stop drops it).
- `abandon(reason)` (`ThreadedTask`): the images changed during the run (another dataset or session, a rotate / flip / crop). The
  thread is stopped, a held result is dropped, and the run ends as **failed** with ``reason``, so the user knows to run again.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
from PyQt6.QtCore import QObject

from ..progress import Cancelled
from ..threaded_task import TaskRefused, ThreadedTask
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


class ChromaticAutoDetect(ThreadedTask):
    """`completed` carries an `AutoDetectSummary`."""

    task_id = TASK_ID
    task_label = TASK_LABEL
    thread_name = "chromatic-auto-landmarks"
    crash_log = "Automatic chromatic landmark detection crashed"
    expected_errors = (AutoLandmarkError,)

    def __init__(self, chromatic: ChromaticModule, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._chromatic = chromatic
        self._pending: dict | None = None  # what `_on_result` needs about the run going on
        undo_manager.changed.connect(self._retry_held)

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
        self._begin_run()
        cancelled = self._cancel_event.is_set
        report = self._emit_progress

        def load_other(cube: int, wavelength_nm: float) -> np.ndarray:
            return apply_preprocessing(load_plane(int(cube), float(wavelength_nm)), geometry, background)

        def compute() -> tuple[AutoLandmarkResult, StabilityResult | None, str]:
            # Every cube costs about the same (the sampled wavelengths' image reads), so the bar gives each one an equal share.
            shares = 1 + len(probes)
            result = detect_and_track(
                params,
                load_image,
                progress=lambda fraction, message: report(fraction / shares, message),
                cancelled=cancelled,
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
                        cancelled=cancelled,
                    )
                except Cancelled:
                    raise
                except Exception as exc:  # the check only reports; it must not throw away the reference fit (audit B2)
                    logger.error("The chromatic stability check failed; the reference cube's correction is installed", exc_info=exc)
                    stability_error = f"{type(exc).__name__}: {exc}"
            return result, stability, stability_error

        self._start_thread(compute)

    # -- ThreadedTask hooks ------------------------------------------------------------------------------------------------

    def _may_install_now(self) -> bool:
        """Not while an undo batch (a drag) is open: `undo_manager.changed` calls `_retry_held` when it closes."""
        return not (undo_manager.batch_open or undo_manager.replaying)

    def _on_result(self, outcome: object) -> tuple[str, object]:
        result, stability, stability_error = outcome  # type: ignore[misc]
        pending = self._pending
        assert isinstance(result, AutoLandmarkResult) and pending is not None
        try:
            self._apply(result, pending)
        except ValueError as exc:
            raise TaskRefused(str(exc)) from exc
        message = (
            f"{result.kept_count}/{result.requested_count} landmarks kept, "
            f"{len(result.wavelengths_nm)}/{pending['total_wavelengths']} wavelengths tracked"
            + ("" if stability is None else f"; {_stability_sentence(stability)}")
            + (f"; stability check failed: {stability_error}" if stability_error else "")
        )
        return message, AutoDetectSummary(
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
