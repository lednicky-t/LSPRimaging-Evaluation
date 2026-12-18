"""Runs the stripe finder (`stripe_finder`) off the GUI thread: loading the image, then finding the stripes on every settings change.

Two jobs, like `array_find_task` (whose shape this follows):

- `load(...)`: the reference-wavelength image of the cube on screen, processed as the Image panel shows it (an OME-Zarr read plus geometry and
  background). Reports progress (`task_progress`, joined to the status-bar `TaskIndicator` by the app shell), can be cancelled, and ends with exactly one
  `task_finished`.
- `find(...)`: `find_stripes` on the loaded image (~0.2 s on a 1300 x 900 frame). Run on every settings change, so a request that arrives while one runs
  waits and only the **newest** is run next; results carry the serial of the request so a late one is recognised and dropped.

A plain `threading.Thread`, never `QThreadPool` (the plane is an OME-Zarr read). The image handed to `find` is shared between requests and never written to.
Every result reaches the GUI thread through a queued signal.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal

from ..image_tools.background.model import BackgroundSettings
from ..image_tools.geometry.model import GeometrySettings
from ..image_tools.preprocess import apply_preprocessing
from ..progress import Cancelled
from .stripe_finder import StripeError, StripeSettings, find_stripes

logger = logging.getLogger(__name__)

TASK_ID = "roi_stripe_find"
TASK_LABEL = "Stripes"


class StripeFindTask(QObject):
    task_progress = pyqtSignal(str, str, float, str)  # task_id, label, fraction 0..1, message
    task_finished = pyqtSignal(str, str, str)  # task_id, "completed" | "failed" | "cancelled", message
    loaded = pyqtSignal(object, object, str)  # key, the processed image or None, error text ("" when it worked)
    found = pyqtSignal(int, object, str)  # serial, `StripeResult` or None, error text

    _load_done = pyqtSignal(object, object, object)  # thread -> GUI thread: (key, image, error)
    _find_done = pyqtSignal(int, object, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._load_thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._find_thread: threading.Thread | None = None
        self._pending_find: tuple[int, np.ndarray, StripeSettings, tuple[int, int, int, int] | None] | None = None
        self._load_done.connect(self._on_load_done)
        self._find_done.connect(self._on_find_done)

    def is_loading(self) -> bool:
        return self._load_thread is not None

    def is_finding(self) -> bool:
        return self._find_thread is not None or self._pending_find is not None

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
        """Start loading; a load already running is cancelled first (its result is dropped, it reports ``cancelled``)."""
        if self._load_thread is not None:
            self._cancel.set()
            self._load_thread.join(timeout=5.0)
            self._finish_load_state()
        self._cancel = threading.Event()
        cancel = self._cancel

        def work() -> None:
            image: np.ndarray | None = None
            error: BaseException | None = None
            try:
                self.task_progress.emit(TASK_ID, TASK_LABEL, 0.0, "Stripes: loading the image...")
                plane = load_plane(int(cube_index), float(wavelength_nm))
                if cancel.is_set():
                    raise Cancelled()
                image = apply_preprocessing(plane, geometry, background)
                if cancel.is_set():
                    raise Cancelled()
            except BaseException as exc:  # noqa: BLE001 - nothing may escape a thread silently
                error = exc
            self._load_done.emit(key, image, error)

        self._load_thread = threading.Thread(target=work, name="roi-stripe-load", daemon=True)
        self._load_thread.start()

    def find(self, serial: int, image: np.ndarray, settings: StripeSettings, region: tuple[int, int, int, int] | None) -> None:
        """Find the stripes of ``image`` under ``settings`` inside ``region``; the newest request wins."""
        self._pending_find = (serial, image, settings, region)
        if self._find_thread is None:
            self._start_pending_find()

    def cancel(self) -> None:
        self._cancel.set()
        self._pending_find = None

    def shutdown(self) -> None:
        """The application is quitting: stop the threads and wait briefly, so they never emit into a widget Qt is tearing down."""
        self.cancel()
        for thread in (self._load_thread, self._find_thread):
            if thread is not None:
                thread.join(timeout=5.0)

    # -- internals ----------------------------------------------------------------------------

    def _start_pending_find(self) -> None:
        pending, self._pending_find = self._pending_find, None
        if pending is None:
            return
        serial, image, settings, region = pending

        def work() -> None:
            result = None
            error: BaseException | None = None
            try:
                result = find_stripes(image, settings, region=region)
            except BaseException as exc:  # noqa: BLE001
                error = exc
            self._find_done.emit(serial, result, error)

        self._find_thread = threading.Thread(target=work, name="roi-stripe-find", daemon=True)
        self._find_thread.start()

    def _finish_load_state(self) -> None:
        thread, self._load_thread = self._load_thread, None
        if thread is not None:
            thread.join(timeout=1.0)

    def _on_load_done(self, key: object, image: object, error: object) -> None:
        self._finish_load_state()
        if isinstance(error, Cancelled):
            self.task_finished.emit(TASK_ID, "cancelled", "")
            return
        if error is not None:
            logger.error("Stripes: loading the image failed", exc_info=error)
            self.task_finished.emit(TASK_ID, "failed", f"Unexpected error: {error}")
            self.loaded.emit(key, None, f"Could not load the image: {error}")
            return
        self.task_finished.emit(TASK_ID, "completed", "image loaded")
        self.loaded.emit(key, image, "")

    def _on_find_done(self, serial: int, result: object, error: object) -> None:
        thread, self._find_thread = self._find_thread, None
        if thread is not None:
            thread.join(timeout=1.0)
        if self._pending_find is not None:
            self._start_pending_find()  # a newer request arrived meanwhile: this answer is already out of date, but cheap to show; the next follows
        if isinstance(error, StripeError):
            self.found.emit(serial, None, str(error))
        elif error is not None:
            logger.error("Stripe finder crashed", exc_info=error)
            self.found.emit(serial, None, f"Unexpected error: {error}")
        else:
            self.found.emit(serial, result, "")
