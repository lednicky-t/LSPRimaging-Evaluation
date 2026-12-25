"""``DatasetModule`` - the Dataset stage owner (sketch §7 "Dataset", §10).

Owns the current :class:`~lspr_imaging_app.dataset.model.ImageDataset` and
acquisition metadata. Emits ``dataset_loaded``/``dataset_cleared`` (and ``metadata_changed`` when only the metadata
of the loaded dataset is replaced); exposes a
read-only query interface. No other module may read dataset state any other
way (CLAUDE.md, "Module boundaries").

The state-owner itself, the one piece of the Dataset
stage beyond the `dataset/io.py`/`model.py` port
(those are the pure IO/dataclass layer this module wraps, not this
`QObject`). Found while auditing every package for leftover
`NotImplementedError` stubs during an unrelated MaskModule/ChromaticModule
session - not previously flagged in any prior build-log entry's "still
open" list, so recorded here rather than assumed already done.

**The four-method query surface (`current_image`/`wavelengths`/
`spectral_cubes`/`acquisition_metadata`) is deliberately narrower than the
raw `ImageDataset` dataclass** - confirmed sufficient, not just assumed,
by checking every `dataset/io.py` pure function a caller would actually
need: `dataset_load_plane_roi` already accepts an optional pre-looked-up
`record` parameter specifically to avoid re-deriving it from the full
dataset, and `dataset_load_plane`/`dataset_plane_shape` need nothing from
`ImageDataset` beyond the one `ImageRecord` a lookup already resolves to.
So `current_image()` alone is enough for a caller to reach every one of
those functions without this module ever handing out the raw dataset
object - matching its own "no other module may read dataset state any
other way" rule instead of quietly working around it.

**Real correction: "sufficient" turned out to mean "enough to
reach the loading functions," not "enough to actually load pixels."**
Found while wiring the former `AnalysisEngine` to real data: none of the four query
methods return actual pixel data, and every `dataset/io.py` loading
function needs the full `ImageDataset` as a parameter - which this module
still correctly never hands out. Added a fifth method, `load_plane()`,
that does the loading *internally* (reusing `current_image()`'s own record
resolution rather than re-deriving it) and returns pixels only - the "no
other module reads dataset state any other way" rule is unchanged, this
is one more narrow read, not a loosening of it.

**Second correction, same cause**: `wavelengths()` is
dataset-*global*, and the former `AnalysisEngine` needed per-cube wavelengths (the scan plan still does) - driving
a per-cube loop off the global union would ask for planes a cube may not
have. Added `wavelengths_for_cube()` as a sixth query rather than letting
the engine iterate the global list and swallow the resulting `KeyError`s.

**`clear_dataset()` is deliberately minimal** - it clears only this
module's own `_dataset` reference and emits `dataset_cleared`, unlike the
old app's `DatasetController.clear_dataset` (`gui/dataset_controller.py`),
which resets a dozen *other* pieces of window state in the same method
(record maps, mask state, sensorgram caches, image caches, UI widgets).
That single method touching everything is exactly the entanglement
pattern this rewrite exists to undo (see
`docs/rewrite_feature_inventory_2026-09.md`) - here, every other module
that holds dataset-derived state is expected to subscribe to
`dataset_cleared` and reset *itself*, not have this module reach into it.
No subscriber exists yet (the panel layer isn't built), so this is
currently unverified end-to-end - flagged for whoever wires the first
subscriber, not assumed correct.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
from lspr_core import ImagingAcquisitionMetadata
from PyQt6.QtCore import QObject, pyqtSignal

from ..analysis.worker import AnalysisWorker
from ..applog.events import log_event, timed
from ..diagnostics import instrumented
from ..storage.workspace import save_acquisition_metadata_sidecar
from ..export_stats import ExportStats
from ..plane_reader import load_image_array_uncached
from ..progress import Cancelled
from .io import (
    dataset_record_map,
    DatasetLoadChoice,
    acquisition_metadata_sidecar_path,
    dataset_get_record,
    load_dataset,
    load_image_array,
    load_image_shape,
    dataset_file_stats,
    dataset_pixel_grid,
    ome_zarr_chunk_shape,
)
from ..pixel_grid import PixelGrid
from .ome_zarr_export import export_ome_zarr_dataset
from .model import (
    CubeIntervalStats,
    ImageDataset,
    ImageRecord,
    compact_dataset_image_timings,
    cube_interval_stats,
    mean_cube_sweep_seconds,
    mean_frame_interval_seconds,
    rehydrated_acquisition_metadata,
)

logger = logging.getLogger(__name__)

EXPORT_TASK_ID = "zarr_export"
EXPORT_TASK_LABEL = "Export to OME-Zarr"
LOAD_TASK_ID = "dataset_load"
LOAD_TASK_LABEL = "Open dataset"


@dataclass(frozen=True)
class ChunkGridPreview:
    """The export chunk grid to draw on the Image panel: lines at ``offset + k * chunk`` in raw pixels."""

    enabled: bool = False
    chunk_w: int = 64
    chunk_h: int = 64
    offset_x: int = 0
    offset_y: int = 0
    processed: bool = False
    """True: the grid lies in processed space (the export applies rotation/flip/crop), so it is drawn
    straight on the displayed image; False: in raw pixels, mapped onto the displayed image (tilted under rotation)."""


class DatasetModule(QObject):
    """Owns dataset load/convert and acquisition metadata."""

    dataset_loaded = pyqtSignal(object)  # ImageDataset
    metadata_changed = pyqtSignal(object)  # ImageDataset: the loaded dataset's acquisition metadata was replaced (Import metadata); NOT a new dataset
    dataset_cleared = pyqtSignal()
    # Both belong with load_dataset_from_folder() - see that
    # method's docstring.
    dataset_load_failed = pyqtSignal(str)
    dataset_choice_needed = pyqtSignal(object)  # DatasetLoadChoice
    # Belongs with export_to_ome_zarr() - see that method's
    # docstring.
    export_progress = pyqtSignal(int, str)  # percent, message
    export_finished = pyqtSignal(object)  # Path
    # What the export did (`dataset/export_stats.py`: time, images, bytes, workers), emitted just BEFORE `export_finished` from the
    # same thread, so a receiver of both sees the numbers first.
    export_stats_ready = pyqtSignal(object)  # ExportStats
    export_failed = pyqtSignal(str)  # also covers a cancelled export - see
    # export_to_ome_zarr's docstring for why there's no separate signal
    # The status bar's task indicator (with the move of the export to the Image panel's OME-Zarr tab):
    # same shapes as the other tasks (CLAUDE.md "Heavy work reports progress"); `export_*` above stay for the tab.
    task_progress = pyqtSignal(str, str, float, str)  # task_id, label, fraction 0..1, message
    task_finished = pyqtSignal(str, str, str)  # task_id, outcome, message; once per run
    # For the chunk-grid preview toggle
    # (the Image panel's OME-Zarr tab, `panels/image/export_tab.py`): lives here, not on the section
    # itself, because `ImagePanel` (the only thing that can draw it) may
    # only read state from a module, never from a sibling panel - see
    # module docstring's "no other module may read dataset state any other
    # way" rule. Cosmetic-only, like `MaskModule.cosmetic_changed` - it
    # never touches `_dataset` itself.
    chunk_grid_preview_changed = pyqtSignal()
    # The View tab's grid of the loaded OME-Zarr's own chunks, cosmetic like the export preview above.
    # Independent of it: both grids can be shown at once.
    source_chunk_grid_changed = pyqtSignal()
    # The size / date of the loaded dataset's files are known (they are counted on a background thread, an OME-Zarr walk
    # took ~3.5 s on the GUI thread). Carries the dataset they belong to; emitted on the GUI thread.
    file_stats_ready = pyqtSignal(object)  # ImageDataset
    _file_stats_done = pyqtSignal(object, object)  # (dataset, stats | None): thread -> GUI thread hand-off

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._dataset: ImageDataset | None = None
        # t = 0 of the experimental time (`_time_anchor_ms`); computed once, reset whenever the dataset or its metadata changes.
        self._time_anchor_ms_value: int | None = None
        self._time_anchor_known = False
        # (dataset, metadata, record count, mean frame interval s, mean cube sweep s): `mean_frame_interval_seconds` / `mean_cube_sweep_seconds`
        self._mean_interval_cache: tuple[ImageDataset, object, int, float | None, float | None] | None = None
        self._value_step_cache: tuple[ImageDataset, int] | None = None  # `value_step`: (dataset, step)
        self._chunk_grid_preview = ChunkGridPreview()
        self._source_chunk_grid_visible = False
        self._file_stats_cache: tuple[ImageDataset, tuple[int, float | None]] | None = None
        self._file_stats_wanted: ImageDataset | None = None  # the dataset whose count is running or finished; None after a clear
        self._file_stats_started = False  # the count of `_file_stats_wanted` has been started (it may be held back, see `hold_file_stats_walk`)
        self._file_stats_hold = False
        # (recall(folder) -> stats | None, remember(folder, stats)): the last count of each dataset, kept by the app between launches
        self._file_stats_memory: tuple[Callable[[str], tuple[int, float | None] | None], Callable[[str, tuple[int, float | None]], None]] | None = None
        self._file_stats_done.connect(self._on_file_stats_done)
        self._worker = AnalysisWorker()
        # Separate from `_worker` (load) rather than shared - a load and an
        # export are independent operations with no reason to serialize
        # against each other's `AnalysisWorker.submit`'s "only one task at a
        # time" contract, matching the former `AnalysisEngine`'s own two-worker pattern
        # (`_worker`/`_derived_worker`) for the same reason.
        self._export_worker = AnalysisWorker()

    # -- query interface --------------------------------------------------

    def current_image(self, cube_index: int, wavelength: float) -> ImageRecord:
        """Resolve one (cube, wavelength) pair to an :class:`ImageRecord`.

        Raises `RuntimeError` if no dataset is loaded at all (a caller
        asking before any load is a caller bug, not a normal "not found"),
        or `KeyError` if a dataset is loaded but has no record at this
        exact key - the same message shape `dataset.io.dataset_load_plane`
        already raises for the identical underlying miss."""
        if self._dataset is None:
            raise RuntimeError("No dataset is loaded.")
        record = dataset_get_record(self._dataset, int(cube_index), float(wavelength))
        if record is None:
            raise KeyError(f"No record found for spectral_cube_index={cube_index}, wavelength={wavelength}")
        return record

    def record_map(self) -> dict[tuple[int, float], ImageRecord]:
        """``(cube, wavelength) -> record`` for every image, built in one pass. For a caller that looks up many frames:
        ``current_image`` searches the record list for each call, which is quadratic over a whole dataset."""
        if self._dataset is None:
            raise RuntimeError("No dataset is loaded.")
        return dataset_record_map(self._dataset)

    def load_plane(self, cube_index: int, wavelength: float) -> np.ndarray:
        """Load the full (cube_index, wavelength) plane's pixel data -
        the pixel-loading counterpart to `current_image()`'s metadata-only
        lookup (see module docstring's "real correction"
        note). Same `RuntimeError`/`KeyError` semantics as `current_image`,
        since this calls it directly rather than re-deriving the record via
        `dataset.io.dataset_load_plane` (which would redundantly repeat the
        same lookup internally).

        The returned array is read-only (`dataset.io.load_image_array`'s
        own caching contract - see that function's docstring) - safe for
        every existing caller in this codebase, which all only ever read
        from a loaded image, never mutate it in place; a caller that
        genuinely needs to mutate the result must copy it first."""
        record = self.current_image(cube_index, wavelength)
        return load_image_array(str(record.path))

    def value_step(self) -> int:
        """The camera's value step: the largest step every stored pixel value is a multiple of. 16 for a 12-bit camera writing
        16-bit files (the 12-bit number times 16), 1 for a full 16-bit camera, float data, or no dataset. Read once per dataset
        from its middle image as stored (integers, not the float32 copy the display reads; `io._zarr_export_worker.value_step`,
        the same test the OME-Zarr export uses) and remembered.
        May read a plane from disk the first time: call it off the GUI thread (the Histogram asks on its worker)."""
        dataset = self._dataset
        if dataset is None or not dataset.records:
            return 1
        cached = self._value_step_cache
        if cached is not None and cached[0] is dataset:
            return cached[1]
        from ..io._zarr_export_worker import value_step  # not needed at import
        from .io import _load_image_array_native  # the stored integers (the cached reader gives float32)

        record = dataset.records[len(dataset.records) // 2]  # the middle image: the first may be a dark or blank frame
        try:
            step = value_step(_load_image_array_native(str(record.path)))
        except Exception:  # noqa: BLE001 - an unreadable image only means "no step known"
            logger.warning("Could not read %s to find the camera value step", record.path, exc_info=True)
            return 1
        self._value_step_cache = (dataset, step)
        return step

    def load_plane_uncached(self, cube_index: int, wavelength: float) -> np.ndarray:
        """`load_plane`, but the plane is not kept in the shared read cache and the array is the caller's own.
        For a task that reads thousands of planes once each (the Mask tab's transient scan): going through the cache would
        evict the frames the Image panel is showing. Safe to call from a worker thread."""
        record = self.current_image(cube_index, wavelength)
        return load_image_array_uncached(str(record.path))

    def dataset_file_stats(self, dataset: ImageDataset | None = None) -> tuple[int, float | None] | None:
        """(total bytes, oldest file mtime) of `dataset` (default: the loaded one), or **None while they are not known yet**
        (and without a dataset). Never blocks: the first ask starts the count on a plain `threading.Thread` and `file_stats_ready`
        (carrying the dataset) is emitted when it is in; every ask after that returns the cached value. Counted once per dataset
        (the Dataset summary and the menu bar's info row both ask on every load or metadata import).

        Never on the calling (GUI) thread: that took 3.3-3.7 s for an OME-Zarr of 8905 files
        (`docs/startup_gui_thread_audit_2026-10-24.md`). Plain thread, not `QThreadPool`: the work is `os.scandir` only, but it
        is dataset-adjacent (CLAUDE.md invariant).

        The count of a big OME-Zarr takes ~21 s even alone (89 GB in 71,720 files in 146,042 folders: the file system
        lists the folders one by one), so until it is in, the answer is **the count of the last time this dataset was opened**
        (`set_file_stats_memory`), if there is one; the new count replaces it when it arrives. During start-up the count itself
        is held back (`hold_file_stats_walk`) so it does not compete with the loading."""
        target = dataset if dataset is not None else self._dataset
        if target is None:
            return None
        if self._file_stats_cache is not None and self._file_stats_cache[0] is target:
            return self._file_stats_cache[1]
        if self._file_stats_wanted is not target:  # not counting it yet (a count of another dataset is dropped when it ends)
            self._file_stats_wanted = target
            self._file_stats_started = False
        self._start_file_stats_walk()
        if self._file_stats_memory is not None:
            return self._file_stats_memory[0](str(target.folder))
        return None

    def set_file_stats_memory(
        self,
        recall: Callable[[str], tuple[int, float | None] | None],
        remember: Callable[[str, tuple[int, float | None]], None],
    ) -> None:
        """Where the last count of each dataset folder is kept between launches (the app's saved UI state; this module does not know
        where). `recall(folder)` returns it or None; `remember(folder, stats)` is called with every finished count (GUI thread)."""
        self._file_stats_memory = (recall, remember)

    def hold_file_stats_walk(self, hold: bool) -> None:
        """Hold the count back (True) while the app is starting up, or let it run (False; it starts now if one is waiting).
        Asking for the size while held answers with the remembered count, or None."""
        self._file_stats_hold = bool(hold)
        if not hold:
            self._start_file_stats_walk()

    def _start_file_stats_walk(self) -> None:
        target = self._file_stats_wanted
        if target is None or self._file_stats_started or self._file_stats_hold:
            return
        self._file_stats_started = True

        def count() -> None:
            started = time.perf_counter()
            try:
                stats: tuple[int, float | None] | None = dataset_file_stats(target)
            except Exception:  # nothing may escape a thread silently; a size is only displayed
                logger.exception("Counting the dataset's files failed")
                stats = (0, None)
            log_event(logger, "dataset.file_stats", logging.INFO, ms=round((time.perf_counter() - started) * 1000))
            self._file_stats_done.emit(target, stats)

        threading.Thread(target=count, name="dataset-file-stats", daemon=True).start()

    def _on_file_stats_done(self, dataset: object, stats: object) -> None:
        if dataset is not self._file_stats_wanted or not isinstance(stats, tuple):
            return  # the dataset was cleared or replaced while counting
        self._file_stats_cache = (dataset, stats)  # type: ignore[assignment]
        if self._file_stats_memory is not None and stats[0] > 0:  # a failed count (0 bytes) must not overwrite a good one
            self._file_stats_memory[1](str(dataset.folder), stats)  # type: ignore[attr-defined]
        self.file_stats_ready.emit(dataset)

    def timed_image_count(self) -> int:
        """How many images have an acquisition time recorded (0 without metadata). Does not compact the timings: the
        Experimental plan section counts `metadata.image_timings` itself and compaction empties that list."""
        metadata = None if self._dataset is None else self._dataset.acquisition_metadata
        if metadata is None:
            return 0
        if metadata.image_timings:
            return len(metadata.image_timings)
        return len(compact_dataset_image_timings(self._dataset))

    def comment_event_count(self) -> int:
        """How many comment / pump-plan step events the loaded acquisition metadata holds (0 without any)."""
        metadata = None if self._dataset is None else self._dataset.acquisition_metadata
        return 0 if metadata is None else len(metadata.comment_events)

    def raw_plane_shape(self) -> tuple[int, int] | None:
        """The raw (height, width) every frame in the loaded dataset shares -
        an assumption already made elsewhere in this app (e.g. chunked
        OME-Zarr export assumes one shape for the whole dataset). `None` if
        no dataset is loaded. Reads only one image's header
        (`dataset.io.load_image_shape`), never a full plane, unlike
        `load_plane` - added for `RoiGeometrySync`, which needs a raw shape
        to remap ROI positions/masks on a rotation/flip/crop edit but has no
        reason to hold a whole frame in memory to get it."""
        if self._dataset is None or not self._dataset.records:
            return None
        return load_image_shape(str(self._dataset.records[0].path))

    def pixel_grid(self) -> PixelGrid | None:
        """The window of the stored planes the app reads (`pixel_grid.py`): an OME-Zarr export's measured pixels, without the padding that
        aligns its chunks with the ROIs; the whole plane otherwise. A session records it (`SessionState.pixel_grid`). None: no dataset."""
        return dataset_pixel_grid(self._dataset)

    def wavelengths(self) -> tuple[float, ...]:
        """Every distinct wavelength in the loaded dataset, sorted - an
        empty tuple (not an error) if no dataset is loaded, since unlike
        `current_image` there's no specific key being asked for that could
        be "missing".

        **`0.0`, if present, is not a spectral wavelength** - see
        `wavelengths_for_cube`'s docstring below for the canonical
        statement of why."""
        if self._dataset is None:
            return ()
        return tuple(self._dataset.wavelengths_nm)

    def wavelengths_for_cube(self, cube_index: int) -> tuple[float, ...]:
        """The wavelengths *one* cube actually has records for, sorted -
        empty tuple if no dataset is loaded (or if that cube has no records
        at all), same "no specific key was asked for" reasoning as
        `wavelengths()`.

        **Use this, not `wavelengths()`, for anything that then loads a
        plane**.
        `wavelengths()` is the union across every cube, so feeding it to a
        per-cube loop would ask for a (cube, wavelength) pair that may not
        exist - `load_plane` would raise `KeyError` for a cube that is
        merely short one wavelength, which a partially-failed acquisition
        makes an ordinary occurrence rather than a corrupt-data case.

        **`0.0`, if present, is the dataset's dark/background frame (LED
        off, no illumination), not a spectral sample point** - a real,
        ordinarily-acquired image (so it belongs in this list, gets a real
        `ImageRecord`, and is a genuine, selectable index everywhere this
        list feeds a UI control), but its job is estimating the sensor's
        own dark-current offset for subtraction from the real wavelengths'
        pixel values, not contributing a point to a spectrum. Confirmed,
        not assumed - the stable app already has a real, working consumer
        of exactly this convention: `gui/analysis_worker_mixin.py`'s
        `dark_frame_pixel_impact()` (`dark_mask = wavelengths == 0.0`) uses
        the 0 nm entry to simulate dark-current subtraction and measure its
        effect on a computed formula value (e.g. absorbance); `docs/
        row_banding_artifact_analysis_2026-09.md` independently refers to
        the same thing as "`WL0`, LED off". **Any code that treats "all
        wavelengths" as spectral data (a fit, a spectrum plot, an average
        across wavelength) must exclude `0.0` explicitly, via
        `dataset.model.is_dark_frame_wavelength`** - it is real data, just
        not spectral data, and nothing in this query surface filters it out
        automatically. Each caller does it: the scan plan takes an
        `is_spectral` filter (frame roles, `selection/frame_roles_module.py`),
        and reference scoring, the chromatic tab and the array actions call
        `is_dark_frame_wavelength` themselves, so a dark frame never becomes
        a point in a stored spectrum, fit, or metric. (Until cut-over phase 2e
        the former `AnalysisEngine` was the enforcement point; fixed
        here - see the build log for the gap this closed.)"""
        if self._dataset is None:
            return ()
        return tuple(self._dataset.wavelengths_for_cube(int(cube_index)))

    def spectral_cubes(self) -> tuple[int, ...]:
        """Every distinct spectral cube index in the loaded dataset,
        sorted - empty tuple if no dataset is loaded."""
        if self._dataset is None:
            return ()
        return tuple(self._dataset.spectral_cube_indices)

    def acquisition_metadata(self) -> ImagingAcquisitionMetadata | None:
        """The loaded dataset's acquisition metadata - `None` if no dataset
        is loaded, or if the loaded dataset never had an acquisition
        sidecar (a plain image-stack folder with no metadata). Returned as
        currently stored, potentially already timing-compacted (see
        `dataset.model.CompactImageTimings`) - a caller that specifically
        needs per-frame timing data should go through
        `dataset.model.compact_dataset_image_timings`, not read `image_
        timings` off whatever this returns directly."""
        if self._dataset is None:
            return None
        return self._dataset.acquisition_metadata

    def dataset_home(self) -> Path | None:
        """Where this dataset's own derived state is saved (`ImageDataset.
        home`) - `None` if no dataset is loaded. Added as a
        narrow, legitimate query need: a file dialog's starting directory
        and the acquisition-metadata sidecar's path both need it, and
        neither is "dataset state" in the sense the module-boundary rule
        exists to protect (it's just a folder path, not pixel/record
        data) - unlike `current_image`/`load_plane`, exposing it doesn't
        let a caller work around any other query."""
        if self._dataset is None:
            return None
        return self._dataset.home

    def rehydrated_acquisition_metadata(self) -> ImagingAcquisitionMetadata | None:
        """The loaded dataset's acquisition metadata with `image_timings`
        expanded back to real per-frame entries (`dataset.model.
        rehydrated_acquisition_metadata`) - `None` under the same
        conditions as `acquisition_metadata()`.

        For two real callers that need real per-frame
        data, not `acquisition_metadata()`'s possibly-already-compacted
        version: exporting metadata to a standalone file (a compacted
        export would silently lose per-image timestamps), and looking up
        one specific frame's timing (`ImagingAcquisitionMetadata.
        timing_for`) for a live comment/step preview - see
        `panels/workflow/dataset_experimental_plan.py`."""
        if self._dataset is None:
            return None
        return rehydrated_acquisition_metadata(self._dataset)

    def cube_interval_stats(self) -> CubeIntervalStats | None:
        """Mean/min/max/std of the dataset's time between consecutive
        cubes' start times, in seconds - see `dataset.model.
        cube_interval_stats`'s docstring for the full reasoning behind
        "cube interval" as the term, "earliest frame" as a cube's fixed
        time definition, and mean-with-spread over a single median. `None`
        if no dataset is loaded, the dataset has no acquisition timing, or
        fewer than two cubes have timing recorded.

        Goes through `compact_dataset_image_timings` (lazy, idempotent -
        see that function's own docstring), matching `rehydrated_
        acquisition_metadata`'s pattern above rather than reading
        `_dataset.compact_image_timings` directly."""
        if self._dataset is None:
            return None
        return cube_interval_stats(compact_dataset_image_timings(self._dataset))

    def cube_start_seconds(self, cube_index: int) -> float | None:
        """Seconds from the acquisition start to the cube's *first* frame -
        the Time-mode label of a cube (ported from the stable app's
        `AnalysisController._cube_timestamp_ms_by_cube_index` "first" rule
        and `_sensorgram_time_anchor_ms`). t = 0 is the recorded
        `started_at_utc` if parseable, else the earliest recorded frame.
        `None` if there is no dataset, no timing data, or no timing for this
        cube - the caller then falls back to the plain cube number."""
        if self._dataset is None or self._dataset.acquisition_metadata is None:
            return None
        compact = compact_dataset_image_timings(self._dataset)
        cube_ms = compact.earliest_ms_by_cube.get(int(cube_index))
        anchor_ms = self._time_anchor_ms()
        if cube_ms is None or anchor_ms is None:
            return None
        return (cube_ms - anchor_ms) / 1000.0

    def cube_start_unix_ms(self, cube_index: int) -> int | None:
        """The instant of the cube's *first* frame in unix milliseconds: the clock of the notes and of the experiment steps
        (`cube_start_seconds` is the same instant counted from t = 0). `None` without a dataset, timing data, or a timing for this cube."""
        if self._dataset is None or self._dataset.acquisition_metadata is None:
            return None
        return compact_dataset_image_timings(self._dataset).earliest_ms_by_cube.get(int(cube_index))

    def data_end_unix_ms(self) -> int | None:
        """Just after the last recorded frame **of a cube this dataset has** (unix ms, exclusive end): where a step that runs to the end of the data ends. `None` without
        timing. The metadata can list more cubes than the dataset holds (a cut-down copy keeps the whole run's record), and those are not data here."""
        if self._dataset is None or self._dataset.acquisition_metadata is None:
            return None
        latest = compact_dataset_image_timings(self._dataset).latest_ms_by_cube
        ends = [latest[cube] for cube in self._dataset.spectral_cube_indices if cube in latest]
        return max(ends) + 1 if ends else None

    def cube_spans_unix_ms(self, cubes: Sequence[int]) -> tuple[np.ndarray, np.ndarray]:
        """The first and the last frame of each cube in unix milliseconds (same clock as `cube_start_unix_ms`), two `float64` arrays in the order of `cubes`.
        NaN where a cube has no timing (or there is no dataset / timing at all). A cube is a run of frames; a step boundary can fall inside it."""
        first = np.full(len(cubes), np.nan)
        last = np.full(len(cubes), np.nan)
        if self._dataset is None or self._dataset.acquisition_metadata is None:
            return first, last
        compact = compact_dataset_image_timings(self._dataset)
        for i, cube in enumerate(cubes):
            start = compact.earliest_ms_by_cube.get(int(cube))
            if start is not None:
                first[i] = start
                last[i] = compact.latest_ms_by_cube.get(int(cube), start)
        return first, last

    def frame_start_seconds(self, cube_index: int, wavelength: float) -> float | None:
        """Seconds from the acquisition start to *this frame* - the experimental time of one image (a cube's own
        time, `cube_start_seconds`, is only its first frame's). Same t = 0 as the cube time. `None` when the
        frame has no timing (or there is no dataset / acquisition metadata): the caller then shows no time."""
        if self._dataset is None or self._dataset.acquisition_metadata is None:
            return None
        frame_ms = compact_dataset_image_timings(self._dataset).per_frame_ms.get((int(cube_index), float(wavelength)))
        anchor_ms = self._time_anchor_ms()
        if frame_ms is None or anchor_ms is None:
            return None
        return (frame_ms - anchor_ms) / 1000.0

    def frame_times_unix_ms(self) -> dict[tuple[int, float], int]:
        """``(cube, wavelength) -> acquisition time`` in absolute Unix milliseconds for every timed frame; empty without a dataset or
        without acquisition timing. A copy: the caller may keep it (the analysis scan stores it with its results)."""
        if self._dataset is None or self._dataset.acquisition_metadata is None:
            return {}
        return dict(compact_dataset_image_timings(self._dataset).per_frame_ms)

    def _time_anchor_ms(self) -> int | None:
        """t = 0 of the experimental time, in unix ms: the recorded `started_at_utc` if parseable, else the
        earliest recorded frame; `None` without any timing. Computed once (and reset by `load_dataset`,
        `set_acquisition_metadata` and `clear_dataset`): it runs on every slideshow step, and the earliest-frame
        fallback scans every frame."""
        if self._time_anchor_known:
            return self._time_anchor_ms_value
        anchor_ms: int | None = None
        if self._dataset is not None and self._dataset.acquisition_metadata is not None:
            compact = compact_dataset_image_timings(self._dataset)
            started = self._dataset.acquisition_metadata.started_at_utc
            if started:
                try:
                    anchor_ms = int(datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp() * 1000)
                except ValueError:
                    anchor_ms = None
            if anchor_ms is None and compact.per_frame_ms:
                anchor_ms = min(compact.per_frame_ms.values())
        self._time_anchor_ms_value, self._time_anchor_known = anchor_ms, True
        return anchor_ms

    def mean_frame_interval_seconds(self) -> float | None:
        """Average time between two consecutive images of one cube, in seconds
        (what "1x" means in the Image panel's slideshow, Wavelengths mode). `None` without
        acquisition timing (math: `dataset.model.mean_frame_interval_seconds`)."""
        return self._interval_timings()[0]

    def mean_cube_sweep_seconds(self) -> float | None:
        """Average time one cube's wavelengths take, in seconds (what "1x" means in the slideshow's cube modes). `None` without
        acquisition timing (math: `dataset.model.mean_cube_sweep_seconds`)."""
        return self._interval_timings()[1]

    def _interval_timings(self) -> tuple[float | None, float | None]:
        if self._dataset is None or self._dataset.acquisition_metadata is None:
            return None, None
        # Once per dataset (testing10): the slideshow asks on every step, and the sum over all 8478 frames' timings
        # was 4 % of the GUI thread while playing. The key is the dataset object, its metadata object and its record count.
        dataset, metadata, count = self._dataset, self._dataset.acquisition_metadata, len(self._dataset.records)
        cached = self._mean_interval_cache
        if cached is not None and cached[0] is dataset and cached[1] is metadata and cached[2] == count:
            return cached[3], cached[4]
        per_frame_ms = compact_dataset_image_timings(dataset).per_frame_ms
        frame, sweep = mean_frame_interval_seconds(per_frame_ms), mean_cube_sweep_seconds(per_frame_ms)
        self._mean_interval_cache = (dataset, metadata, count, frame, sweep)
        return frame, sweep

    def frame_comment(self, cube_index: int, wavelength: float) -> tuple[bool, str | None]:
        """`(linked, comment)` for one frame. `linked` is False when the frame
        cannot be tied to the experiment record at all (no acquisition
        metadata, or no timing for this frame); `comment` is then None. With
        `linked` True, `comment` is the comment active at the frame's
        acquisition time, or None if none was recorded yet."""
        if self._dataset is None or self._dataset.acquisition_metadata is None:
            return (False, None)
        compact = compact_dataset_image_timings(self._dataset)
        timing_ms = compact.per_frame_ms.get((int(cube_index), float(wavelength)))
        if timing_ms is None:
            return (False, None)
        return (True, self._dataset.acquisition_metadata.comment_at(timing_ms))

    # -- commands -----------------------------------------------------------

    def is_loading(self) -> bool:
        return self._worker.is_running()

    @instrumented("DatasetModule.load_dataset_from_folder")
    def load_dataset_from_folder(self, folder: Path) -> None:
        """Scan `folder` (`dataset.io.load_dataset` - auto-detects
        TIFF-stack vs OME-Zarr, searches one level deep) on a background
        thread, then load the result. Emits exactly one of:

        - `dataset_loaded` (via `load_dataset()`) - a single candidate was
          found and is now loaded.
        - `dataset_choice_needed` - more than one candidate was found under
          `folder`; the caller must resolve it (a GUI layer, since this
          needs to prompt the user - see `panels/workflow/dataset_summary.py`
          for the reference implementation) and call `load_dataset()` with
          the chosen one itself.
        - `dataset_load_failed` - the folder doesn't exist, holds no
          recognizable dataset, or any other error.
        - none of these when the user cancels (`cancel_load`); the status bar's
          "Open dataset" task (`task_progress` / `task_finished`)
          then ends as "cancelled".

        Raises `RuntimeError` if a load is already in flight - matches
        `AnalysisWorker.submit`'s own "only one task at a time" contract,
        surfaced here instead of letting it escape from a background thread.

        **Plain `threading.Thread` via `AnalysisWorker`, deliberately not
        `QThreadPool`** (ported from the stable app's
        `DatasetController.load_dataset_from_folder`, which does use a
        `QThreadPool`-based `FunctionWorker` there - not copied here on
        purpose). `dataset.io.load_dataset` probes for OME-Zarr candidates,
        and `analysis/worker.py` documents a since-learned, non-negotiable
        invariant in this rewrite: never let a `QThreadPool` worker touch,
        even indirectly, an OME-Zarr read (root-caused to a native
        `STATUS_HEAP_CORRUPTION` crash). `AnalysisWorker` already exists for
        exactly this reason - reused here rather than duplicated."""
        if self._worker.is_running():
            raise RuntimeError("A dataset is already loading.")
        cancel_event = self._worker.cancel_event

        def task() -> None:
            # The status bar's task indicator (CLAUDE.md "Heavy work reports progress"): which step is under way, so a slow
            # disk shows where the time goes instead of a silent wait (a 71,685-file folder looked frozen).
            def report(fraction: float, message: str) -> None:
                self.task_progress.emit(LOAD_TASK_ID, LOAD_TASK_LABEL, fraction, message)

            report(0.0, f"starting ({folder.name})")
            try:
                with timed(logger, "dataset.scan", logging.INFO, folder=folder.name):
                    # Not `throttled`: about ten reports per load, and the last one before a slow step must not be dropped.
                    result = load_dataset(folder, progress=report, cancelled=cancel_event.is_set)
            except Cancelled:
                self.task_finished.emit(LOAD_TASK_ID, "cancelled", "")
                return
            except Exception as exc:  # noqa: BLE001 - reported via signal, not re-raised
                self.task_finished.emit(LOAD_TASK_ID, "failed", str(exc))
                self.dataset_load_failed.emit(str(exc))
                return
            if isinstance(result, DatasetLoadChoice):
                self.task_finished.emit(LOAD_TASK_ID, "completed", f"found {len(result.candidates)} datasets - choose one")
                self.dataset_choice_needed.emit(result)
            else:
                self.task_finished.emit(LOAD_TASK_ID, "completed", " ".join([f"{len(result.records):,} images", *result.load_notes]))
                self.load_dataset(result)

        self._worker.submit(task)

    def cancel_load(self) -> None:
        """Ask a running `load_dataset_from_folder` to stop (the status bar's Cancel). It ends at the load's next step
        (`io.load_dataset` checks at every progress report), finishes the "Open dataset" task as cancelled, and emits neither
        `dataset_loaded` nor `dataset_load_failed`. Does nothing when no load is running."""
        if self._worker.is_running():
            self._worker.cancel()

    @instrumented("DatasetModule.export_to_ome_zarr")
    def export_to_ome_zarr(self, destination: Path, **kwargs: object) -> None:
        """Export the currently loaded dataset to `destination` as OME-Zarr
        (`dataset.ome_zarr_export.export_ome_zarr_dataset` - accepts the same keyword
        options: `chunk_size_px`, `compression_enabled`, `shard_mode`, ...)
        on a background thread. Emits `export_progress` repeatedly, then
        exactly one of `export_finished` (the actual destination path,
        which may differ from `destination` - see
        `export_ome_zarr_dataset`'s own normalization) or `export_failed`.

        Raises `RuntimeError` immediately (not via a signal) if no dataset
        is loaded, or if an export is already running - both are caller
        bugs (the UI should disable the control), not normal outcomes.

        **No separate "cancelled" signal.** `export_ome_zarr_dataset`
        itself raises `RuntimeError("OME-Zarr export cancelled.")` when
        `cancel_export()`'s event fires - that already reaches
        `export_failed` through the same path as any other failure, and
        reads correctly there ("failed: ... cancelled"), so a second signal
        would only duplicate it.

        Same `AnalysisWorker`-not-`QThreadPool` reasoning as
        `load_dataset_from_folder` - this writes zarr chunks directly."""
        if self._dataset is None:
            raise RuntimeError("No dataset is loaded.")
        if self._export_worker.is_running():
            raise RuntimeError("An export is already running.")
        dataset = self._dataset
        cancel_event = self._export_worker.cancel_event

        def progress(percent: int, message: str) -> None:
            self.export_progress.emit(percent, message)
            self.task_progress.emit(EXPORT_TASK_ID, EXPORT_TASK_LABEL, max(0.0, min(1.0, percent / 100.0)), message)

        def task() -> None:
            self.task_progress.emit(EXPORT_TASK_ID, EXPORT_TASK_LABEL, 0.0, "Starting export...")
            stats = ExportStats()
            started = time.perf_counter()

            def log_stages(outcome: str) -> None:
                """Where the workers' time went, for every export that wrote something, also a cancelled or failed one:
                the log of a run nobody let finish is the only record of why it was slow."""
                seconds = time.perf_counter() - started
                if stats.planes > 0:
                    log_event(
                        logger, "dataset.export_stages", logging.INFO, outcome=outcome, seconds=round(seconds, 1), planes=stats.planes,
                        planes_per_s=round(stats.planes / seconds, 2) if seconds > 0 else 0.0,
                        shard_mode=kwargs.get("shard_mode"), compression=bool(kwargs.get("compression_enabled")),
                        **{key: round(value, 1) for key, value in stats.stage_ms_per_image().items()},
                    )

            try:
                result = export_ome_zarr_dataset(
                    dataset,
                    destination,
                    progress_callback=progress,
                    cancel_event=cancel_event,
                    export_stats=stats,
                    **kwargs,
                )
            except Exception as exc:  # reported via signal, not re-raised
                log_stages("cancelled" if cancel_event.is_set() else "failed")
                if cancel_event.is_set():
                    self.task_finished.emit(EXPORT_TASK_ID, "cancelled", "")
                else:
                    logger.error("The OME-Zarr export failed", exc_info=exc)
                    self.task_finished.emit(EXPORT_TASK_ID, "failed", str(exc))
                self.export_failed.emit(str(exc))
                return
            stats.seconds = time.perf_counter() - started
            log_event(
                logger, "dataset.export_done", logging.INFO, seconds=round(stats.seconds, 1), planes=stats.planes,
                mb_written=round(stats.bytes_written / 1e6, 1), planes_per_s=round(stats.planes_per_second, 1), workers=stats.workers, worker_mode=stats.worker_mode,
            )
            log_stages("completed")
            self.export_stats_ready.emit(stats)
            self.task_finished.emit(EXPORT_TASK_ID, "completed", f"written to {Path(result).name} in {stats.headline()}")
            self.export_finished.emit(result)

        self._export_worker.submit(task)

    def cancel_export(self) -> None:
        self._export_worker.cancel()

    @instrumented("DatasetModule.load_dataset")
    def load_dataset(self, dataset: ImageDataset) -> None:
        """Load `dataset` and emit `dataset_loaded`, unconditionally
        replacing any previously-loaded dataset - matches the old app's own
        load flow (a fresh load always fully replaces `window._state.
        dataset`, no "merge" concept). No no-op check: a reload is a
        real, deliberate user action even when the newly-scanned content
        happens to be identical to what was already loaded."""
        self._dataset = dataset
        self._time_anchor_known = False
        self._log_loaded(dataset)
        self.dataset_loaded.emit(dataset)

    @staticmethod
    def _log_loaded(dataset: ImageDataset) -> None:
        """The `dataset.loaded` log event. Logging must never be able to break a load, so every
        field is read defensively (a test double or a half-built dataset just gets fewer fields)."""
        try:
            log_event(
                logger, "dataset.loaded", logging.INFO,
                folder=Path(str(getattr(dataset, "home", ""))).name, format=getattr(dataset, "source_format", None),
                planes=len(getattr(dataset, "records", ())), cubes=len(getattr(dataset, "spectral_cube_indices", ())),
                wavelengths=len(getattr(dataset, "wavelengths_nm", ())),
            )
        except Exception:  # noqa: BLE001 - diagnostics only
            logger.debug("dataset.loaded event could not be built", exc_info=True)

    @instrumented("DatasetModule.set_acquisition_metadata")
    def set_acquisition_metadata(self, metadata: ImagingAcquisitionMetadata) -> None:
        """Replace the loaded dataset's acquisition metadata - the command
        an explicit "Import metadata" action needs
        (previously the only way metadata got attached was automatically,
        inside `dataset.io.load_dataset`, at load time - see that
        function's docstring). Raises `RuntimeError` if no dataset is
        loaded (matches `current_image`'s "asking before any load is a
        caller bug" convention).

        Also saves the `analysis/acquisition_metadata.json` sidecar
        (matching the stable app's `MetadataController.import_metadata`),
        so an explicit import survives the next load - a failed sidecar
        write is logged, not raised, matching the source's own
        non-fatal-warning treatment of the same failure.

        Emits `metadata_changed`, **not** `dataset_loaded` (`docs/session_save_load_audit_2026-12-17.md` B2, maintainer D5).
        Until then it re-emitted `dataset_loaded`, so everything that reacts to a newly opened dataset ran again for the same one: the
        session was read back from disk (undo history lost) and a running scan was stopped. What depends on the metadata (the plan, the
        times, the recording order, the info displays) listens to both signals."""
        if self._dataset is None:
            raise RuntimeError("No dataset is loaded.")
        self._dataset.acquisition_metadata = metadata
        self._time_anchor_known = False
        try:
            save_acquisition_metadata_sidecar(acquisition_metadata_sidecar_path(self._dataset.home), metadata)
        except OSError:
            logger.exception("Could not save the acquisition-metadata sidecar for %s", self._dataset.home)
        self.metadata_changed.emit(self._dataset)

    @instrumented("DatasetModule.clear_dataset")
    def clear_dataset(self) -> None:
        """Clear the current dataset and emit `dataset_cleared` - a no-op
        (no signal) if nothing is loaded, matching this codebase's
        no-op-skip convention elsewhere. See module docstring for why this
        deliberately does nothing beyond dropping this module's own
        reference."""
        if self._dataset is None:
            return
        self._dataset = None
        self._time_anchor_known = False
        self._mean_interval_cache = None
        self._file_stats_cache = None
        self._file_stats_wanted = None
        self._file_stats_started = False
        self.dataset_cleared.emit()

    # -- chunk-grid preview (Export section <-> Image panel) ----------------

    def chunk_grid_preview(self) -> ChunkGridPreview:
        """The Export section's chunk-grid preview overlay. `ImagePanel` reads this to decide whether/how to draw the
        grid; it never reads the Export section's widgets directly. The grid is in raw pixels, or in processed space
        when the export applies rotation/flip/crop (`ChunkGridPreview.processed`)."""
        return self._chunk_grid_preview

    def set_chunk_grid_preview(
        self, enabled: bool, chunk_w: int, chunk_h: int, offset_x: int = 0, offset_y: int = 0, processed: bool = False
    ) -> None:
        """Set by the Export section on toggle, and again on every chunk-size or grid-position change while the
        preview is on. No-op-skip if nothing actually changed, matching this module's other setters."""
        preview = ChunkGridPreview(bool(enabled), int(chunk_w), int(chunk_h), int(offset_x), int(offset_y), bool(processed))
        if preview == self._chunk_grid_preview:
            return
        self._chunk_grid_preview = preview
        self.chunk_grid_preview_changed.emit()

    # -- the loaded OME-Zarr's own chunk grid (View tab <-> Image panel) ----

    def source_chunk_shape(self) -> tuple[int, int] | None:
        """(height, width) of the loaded OME-Zarr's chunks; None for a TIFF stack (no chunks) or no dataset."""
        return ome_zarr_chunk_shape(self._dataset)

    def source_chunk_origin(self) -> tuple[int, int]:
        """(x, y) in raw pixels of a corner of the loaded OME-Zarr's chunk grid: the chunks start at the stored plane's (0, 0), which lies
        left of / above the image when the export was padded (`pixel_grid`). (0, 0) without a dataset."""
        grid = self.pixel_grid()
        return (0, 0) if grid is None else (-grid.x, -grid.y)

    def source_chunk_grid_visible(self) -> bool:
        """The View tab's toggle. Stays True across a TIFF load (nothing to draw then) so the remembered choice survives."""
        return self._source_chunk_grid_visible

    def set_source_chunk_grid_visible(self, visible: bool) -> None:
        visible = bool(visible)
        if visible == self._source_chunk_grid_visible:
            return
        self._source_chunk_grid_visible = visible
        self.source_chunk_grid_changed.emit()
