"""Runs the stripe finder (`stripe_finder`) off the GUI thread: loading the image, then finding the stripes on every settings change.

Two jobs, like `array_find_task`:

- `load(...)`: the reference-wavelength image of the cube on screen, processed as the Image panel shows it (an OME-Zarr read plus geometry and
  background). A `ThreadedTask` run: progress (`task_progress`, joined to the status-bar `TaskIndicator` by the app shell), Cancel, exactly one
  `task_finished`. A new load replaces a running one (that one ends as cancelled; its late result is ignored).
- `find(...)`: `find_stripes` on the loaded image (~0.2 s on a 1300 x 900 frame), on every settings change: a `NewestRequestRunner` (only the newest
  request runs next; results carry the request's serial so a late one is recognised).

The image handed to `find` is shared between requests and never written to.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal

from ..image_tools.background.model import BackgroundSettings
from ..image_tools.geometry.model import GeometrySettings
from ..image_tools.preprocess import apply_preprocessing
from ..newest_request import NewestRequestRunner
from ..progress import Cancelled
from ..threaded_task import ThreadedTask
from .stripe_finder import StripeError, StripeSettings, find_stripes

TASK_ID = "roi_stripe_find"
TASK_LABEL = "Stripes"


class StripeFindTask(ThreadedTask):
    loaded = pyqtSignal(object, object, str)  # key, the processed image or None, error text ("" when it worked)
    found = pyqtSignal(int, object, str)  # serial, `StripeResult` or None, error text

    task_id = TASK_ID
    task_label = TASK_LABEL
    thread_name = "roi-stripe-load"
    crash_log = "Stripes: loading the image failed"

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._key: object = None
        self._finds = NewestRequestRunner("roi-stripe-find", "Stripe finder crashed", (StripeError,), self)
        self._finds.done.connect(self.found)

    def is_loading(self) -> bool:
        return self.is_running()

    def is_finding(self) -> bool:
        return self._finds.is_busy()

    def load(
        self,
        key: object,
        *,
        cube_index: int,
        wavelength_nm: float,
        geometry: GeometrySettings,
        background: BackgroundSettings,
        load_plane: Callable[[int, float], np.ndarray],
    ) -> None:
        """Start loading; a load already running is cancelled first (it reports ``cancelled``, its result is dropped)."""
        self._supersede_run()
        self._key = key
        self._begin_run()
        cancelled = self._cancel_event.is_set
        report = self._emit_progress

        def compute() -> np.ndarray:
            report(0.0, "Stripes: loading the image...")
            plane = load_plane(int(cube_index), float(wavelength_nm))
            if cancelled():
                raise Cancelled()
            image = apply_preprocessing(plane, geometry, background)
            if cancelled():
                raise Cancelled()
            return image

        self._start_thread(compute)

    def find(self, serial: int, image: np.ndarray, settings: StripeSettings, region: tuple[int, int, int, int] | None) -> None:
        """Find the stripes of ``image`` under ``settings`` inside ``region``; the newest request wins."""
        self._finds.request(serial, lambda: find_stripes(image, settings, region=region))

    def cancel(self) -> None:
        super().cancel()
        self._finds.drop_pending()

    def shutdown(self) -> None:
        """The application is quitting: stop the threads and wait briefly, so they never emit into a widget Qt is tearing down."""
        super().shutdown()
        self._finds.shutdown()

    # -- ThreadedTask hooks ------------------------------------------------------------------------------------------------

    def _on_result(self, result: object) -> tuple[str, object]:
        self.loaded.emit(self._key, result, "")
        return "image loaded", result

    def _failure_message(self, error: BaseException) -> str:
        return f"Could not load the image: {error}"

    def _report(self, outcome: str, message: str) -> None:
        super()._report(outcome, message)
        if outcome == "failed":
            self.loaded.emit(self._key, None, message)
