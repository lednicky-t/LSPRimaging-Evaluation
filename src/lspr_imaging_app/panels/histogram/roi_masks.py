"""The union of every ROI's sample and reference region, for the Histogram
panel's two ROI curves: cached, and computed off the GUI thread when there
are many ROIs (2026-10-07).

Why this exists: the Image panel re-renders on every ROI change **and on every
ROI selection click**, and each render makes the Histogram redraw. Rebuilding
the masks each time cost 0.9 s at 1000 ROIs (after `union_roi_masks` already
cut it from 4.2 s), on the GUI thread, even when nothing about the ROIs had
changed. So:

- A result is cached under (ROI generation, image shape, chromatic affine,
  default ring diameters). Selecting a ROI, stepping through cubes at one
  wavelength, or any cosmetic redraw is then free. The ROI generation is
  bumped by `invalidate()`, which the panel calls on every
  `RoiToolbox.geometry_changed`.
- **Several results are kept** (most recently used first, up to `CACHE_BYTES`;
  2026-12-16). With the chromatic correction on every wavelength has its own
  affine, so a one-entry cache rebuilt the union at every wavelength step
  (`docs/histogram_perf_audit_2026-12-16.md`); now only the first visit does.
- Up to `SYNC_ROI_LIMIT` ROIs are computed inline (a few milliseconds,
  and the curves are right the moment the redraw ends). More than that run
  on a plain `threading.Thread` (never `QThreadPool`: CLAUDE.md), on a
  snapshot of the ROIs - ROI objects are edited in place on the GUI thread,
  so the worker must not read the live ones. **Latest request wins the
  queue**: a newer request replaces whatever was queued, but lets the running
  build finish (its answer is still right and is cached; cancelling it made
  Play with many ROIs cancel every build before it ended, so the curves never
  came). Only `invalidate()` cancels a running build: its answer is wrong.
  `ready(key)` fires on the GUI thread when the masks for the most recently
  wanted key are available.

Not wired to the app-wide `TaskIndicator`: this is not something the user
started, and it is a sub-second-to-two-second background refresh whose result
simply appears in the plot; a progress bar and a Cancel button for it would be
noise. (The cancellation hook the rule asks for is there; progress is not.)
"""

from __future__ import annotations

import copy
import logging
from collections import OrderedDict
from collections.abc import Sequence
from typing import Hashable

import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal

from ...analysis.worker import AnalysisWorker
from ...progress import Cancelled
from ...domain.roi_model import AreaRoi
from ...domain.roi_shapes import Border
from ...roi.rasterize import union_roi_masks

logger = logging.getLogger(__name__)

RoiMasks = tuple[np.ndarray, np.ndarray]
"""``(sample, reference)`` full-image bool planes."""

SYNC_ROI_LIMIT = 40
"""At or below this many ROIs the union is built inline (about 5 ms for 40 circles on 1.2 MP, measured 2026-12-16)."""

CACHE_BYTES = 64 * 1024 * 1024
"""Most the kept unions may take, per provider (the panel has two). One union is two bool planes: 2.4 MB at 1.2 MP
(26 wavelengths kept), 8.4 MB at 2048 x 2048 (7 kept). The most recently used one is always kept, whatever its size."""

_JOIN_SECONDS = 5.0


class RoiMaskProvider(QObject):
    ready = pyqtSignal(object)  # the request key whose masks can now be fetched with `cached(key)`
    _computed = pyqtSignal(object, object)  # (key, masks or None); emitted from the worker thread

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._generation = 0
        self._cache: OrderedDict[Hashable, RoiMasks] = OrderedDict()  # least recently used first
        self._wanted_key: Hashable | None = None
        self._running_key: Hashable | None = None
        self._queued: tuple | None = None
        self._worker = AnalysisWorker()
        # Emitted from the worker thread, received on this object's (GUI) thread: Qt queues it.
        self._computed.connect(self._on_computed)

    # -- cache control --------------------------------------------------------

    def invalidate(self) -> None:
        """The ROIs changed: nothing computed so far can be reused, and a run
        in progress is computing a stale answer."""
        self._generation += 1
        self._cache.clear()
        self._queued = None
        self._wanted_key = None
        if self._worker.is_running():
            self._worker.cancel()

    def cached(self, key: Hashable) -> RoiMasks | None:
        masks = self._cache.get(key)
        if masks is not None:
            self._cache.move_to_end(key)  # most recently used
        return masks

    def _keep(self, key: Hashable, masks: RoiMasks) -> None:
        """Cache `masks`, then drop the least recently used ones until the rest fit in `CACHE_BYTES` (the newest always stays)."""
        self._cache[key] = masks
        self._cache.move_to_end(key)
        total = sum(sample.nbytes + reference.nbytes for sample, reference in self._cache.values())
        while total > CACHE_BYTES and len(self._cache) > 1:
            _old_key, (sample, reference) = self._cache.popitem(last=False)
            total -= sample.nbytes + reference.nbytes

    def stop(self) -> None:
        """Cancel and wait for the worker (a thread must not emit into a Qt
        object that is being destroyed - same rule as `ImageRenderer.stop`)."""
        self._queued = None
        self._worker.cancel()
        self._worker.join(_JOIN_SECONDS)

    # -- requests ---------------------------------------------------------------

    def request(
        self,
        rois: Sequence[AreaRoi],
        image_shape: tuple[int, ...],
        affine_matrix: np.ndarray,
        default_border: Border,
        variant: Hashable = None,
    ) -> tuple[Hashable, RoiMasks | None]:
        """``(key, masks)``. `masks` is `None` when they are still being
        computed in the background; `ready(key)` fires when they arrive.
        `variant` tells apart different ROI subsets under one generation (the
        selected ROIs' ids), since the cache key would otherwise be identical."""
        shape = (int(image_shape[0]), int(image_shape[1]))
        affine = np.array(affine_matrix, dtype=np.float64)
        key = (self._generation, shape, affine.tobytes(), default_border, variant)
        self._wanted_key = key
        hit = self.cached(key)
        if hit is not None:
            return key, hit
        if len(rois) <= SYNC_ROI_LIMIT:
            masks = union_roi_masks(rois, shape, affine, default_border=default_border)
            self._keep(key, masks)
            return key, masks
        if key == self._running_key or (self._queued is not None and self._queued[0] == key):
            return key, None  # already on its way
        job = (key, tuple(copy.copy(roi) for roi in rois), shape, affine, default_border)
        if self._worker.is_running():
            self._queued = job  # replaces any older queued request (latest wins); the running build finishes and is kept
        else:
            self._start(job)
        return key, None

    # -- background job -----------------------------------------------------------

    def _start(self, job: tuple) -> None:
        key, snapshot, shape, affine, default_border = job
        self._worker.join(_JOIN_SECONDS)  # the previous task has emitted and is just exiting
        self._running_key = key
        cancel_event = self._worker.cancel_event

        def task() -> None:
            masks: RoiMasks | None
            try:
                masks = union_roi_masks(
                    snapshot, shape, affine,
                    default_border=default_border,
                    cancelled=cancel_event.is_set,
                )
            except Cancelled:
                masks = None
            except Exception:
                logger.exception("ROI mask union failed")
                masks = None
            self._computed.emit(key, masks)

        self._worker.submit(task)

    def _on_computed(self, key: Hashable, masks: RoiMasks | None) -> None:
        self._running_key = None
        if masks is not None and key[0] == self._generation:  # type: ignore[index]
            self._keep(key, masks)
            if key == self._wanted_key:
                self.ready.emit(key)
        queued, self._queued = self._queued, None
        if queued is not None and queued[0][0] == self._generation:
            self._start(queued)
