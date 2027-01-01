"""``ScanResultsModule``: the scan file of the active session, in memory, and which of its cubes are out of date.

What the display panels (Spectra now, Sensorgram later) read. It owns two facts and nothing else:

* ``stored()``: the scan **as the display should see it** (or None): the :class:`~.display_scan.DisplayScan` of ``analysis/scan.h5``, one row
  per sample ROI with its reference side replaced by its effective reference, linked reference ROIs pooled by pixel (``reference_pairing.pair_scan``;
  plan ``docs/roi_shapes_and_linking_plan_2026-11-18.md`` phase 1.2), holding only what the displays read for every cube (the spread and pixel
  counts of a cube are read when it is shown). The file is never held in memory: its header (axes, cell hashes, records) is read on a plain thread
  when the session opens and again when a scan finishes, then the view is built **from the file, block by block** on a thread of its own
  (`display_scan.build_display_scan`: ~13 s for the 1.6 GB LbL file, 1,973 cubes x 3,754 ROIs, set by the read; the blocks are paired beside it). The view is made again the same way when
  :meth:`request_pairing` is called (a link, an unlink, a role change, a restored session): nothing is scanned, and the old view stays until
  the new one is ready. The GUI thread never reads the file. The arrays are shared, read-only. The file's cell hashes, as read with the numbers,
  are what the staleness check compares with (``_file``).
* ``stale_cubes(roi_ids)``: the dataset cubes whose stored cells are *not* current for the app as it is now, or None while that is not known.
  **Kept per ROI**: a display asks about the ROIs it shows (a sample's linked references count with it), so one ROI that is out
  of date does not mark the others; without ``roi_ids`` the answer is for any ROI. A
  check (``scan_fingerprint.cell_hashes`` of the current inputs against the hashes in the file) is started after a change that can alter
  a stored number (geometry, mask, chromatic, background, ROIs, frame roles; the owner calls :meth:`request_check` from those signals) and
  after a load. After a load it starts at once from the header, while the view is built (it needs only the cell hashes); its answer is
  held until the view is shown, and is thrown away and asked again when the view's cell hashes are not the header's (a scan wrote
  between the two reads). It is debounced, runs off the GUI thread (a snapshot of the app's inputs is taken on the GUI thread, ~0.1 s; decoding the
  masks and hashing happen on the thread, ~2-3 s on the real dataset) and never starts while a scan is running (a finished scan reloads
  the file and checks again). A check never changes the file.

Formula, fit and metric changes do not call :meth:`request_check`: they never make a stored cell stale (``scan_fingerprint``).

The module is the only owner of this state, as the CLAUDE.md module rule asks; panels connect to ``results_changed`` / ``staleness_changed``
and read through the query methods.
"""

from __future__ import annotations

import logging
import threading
import time
import copy
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from pathlib import Path

import numpy as np
from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ..applog.events import log_event
from ..domain.roi_links import is_reference
from ..domain.roi_model import AreaRoi
from ..domain.roi_links import SOURCE_LINKED
from ..progress import Cancelled
from .display_scan import DisplayScan, build_display_scan
from .frame_cache_warmer import FrameCacheWarmer
from .scan_identity import ids_with_changed_identity
from .spectral_passband import Passbands, correction_axis
from .scan_check_process import CheckProcess, StoredHashes, check_staleness
from .scan_jobs import ScanSnapshot, ScanSource, take_snapshot
from .scan_store import RoiStaleness, ScanFileChanged, ScanFileError, ScanHeader, read_scan_header

logger = logging.getLogger(__name__)

GATE_RETRY_MS = 200  # how soon a check held back by the start gate asks again (`ScanResultsModule.set_start_gate`)
RENUMBER_PAIRING_DELAY_MS = 600  # after the last delete / renumbering: pair once (`ScanResultsModule.request_pairing_after_renumbering`)
CHECK_DELAY_MS = 1500  # after the last change: a drag of a ROI or a slider makes dozens of signals


class ScanResultsModule(QObject):
    results_changed = pyqtSignal()  # a different DisplayScan (or none) is in place; a panel redraws and drops what it cached
    staleness_changed = pyqtSignal()  # stale_cubes() / is_checking() / the message changed; cosmetic for the data, panels redraw

    _loaded = pyqtSignal(int, object, object)  # generation, ScanHeader | None, error text | None (from the loader thread)
    _paired_ready = pyqtSignal(int, object, object)  # pairing generation, DisplayScan | None, error text | None (from the thread that builds the view)
    _checked = pyqtSignal(int, object, object)  # generation, (stale set, reason) | None, error text | None

    def __init__(
        self,
        source_factory: Callable[[], ScanSource],
        scan_running: Callable[[], bool] = lambda: False,
        parent: QObject | None = None,
        rois: Callable[[], Sequence[AreaRoi]] | None = None,
    ) -> None:
        """``rois``: the session's ROIs as they are now (roles and links), asked on the GUI thread; None = no pairing (every ROI is a sample with its own
        reference), which is what a caller that has no ROI toolbox, such as a test, wants."""
        super().__init__(parent)
        self._source_factory = source_factory
        self._scan_running = scan_running
        self._rois_source = rois
        self._path: Path | None = None
        self._file: ScanHeader | None = None  # the file's header and cell hashes: the staleness check compares with these
        self._paired: DisplayScan | None = None  # what the display sees (see the module docstring); None until the first view of a loaded file is built
        self._passbands: Passbands | None = None  # the spectral correction (spectral_passband.py): the measured LCTF bands and the mode the user picked
        self._spectral_mode = "none"
        self._shown: tuple[DisplayScan, str, DisplayScan] | None = None  # (paired scan, correction key, what the display sees): kept so the same object is handed out until one of them changes
        self._pair_generation = 0  # bumped by every pairing request and every invalidate: a pairing from an older one is dropped
        self._publish_after_pairing = False  # a new file waits for its pairing before the panels hear of it (kept across a pairing that is replaced)
        self._pending_check: tuple[object, object] | None = None  # (result, error) of a check of a new file that finished before its view: shown with the view
        self._stale: frozenset[int] | None = None
        self._stale_rois: RoiStaleness | None = None  # `_stale` ROI by ROI; meaningful only while `_stale` is not None
        self._links: dict[int, tuple[int, ...]] = {}  # sample ROI -> its linked reference ROIs, as of the last pairing
        self._reason = ""
        self._message = ""
        self._loading = False
        self._checking = False
        self._generation = 0  # bumped by every set_scan_file / invalidate: a load or check from an older one is dropped
        self._recheck = False  # a change arrived while a check was running
        self._paused = False  # `set_paused`: the user's Live / Paused choice. No check starts; one runs when live again if one was wanted
        self._displays_hidden = False  # `set_displays_hidden`: nothing that shows the check's answer is on screen. A second, separate reason to hold,
        # so the user's choice above is never overwritten (it is "remembered" by not being touched)
        self._check_wanted = False
        self._threads: list[threading.Thread] = []
        self._check_process: CheckProcess | None = None  # None: the check runs on its thread (tests); the app sets one (`use_check_process`)
        self._loaded_emitted_at = 0.0  # perf_counter when the loader thread handed the file over (for the "how long did the GUI thread take to get to it" figure)
        self._loaded_applied_at = 0.0  # ... when the GUI thread applied it
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(CHECK_DELAY_MS)
        self._timer.timeout.connect(self._start_check)
        self._renumber_timer = QTimer(self)  # `request_pairing_after_renumbering`: a burst of deletes is paired once
        self._renumber_timer.setSingleShot(True)
        self._renumber_timer.setInterval(RENUMBER_PAIRING_DELAY_MS)
        self._renumber_timer.timeout.connect(self.request_pairing)
        self._start_gate: Callable[[], bool] | None = None  # `set_start_gate`
        self._warmer: FrameCacheWarmer | None = None  # `set_frame_warmer`
        self._gate_timer = QTimer(self)  # asks the gate again shortly (not `_timer`: its interval is the debounce)
        self._gate_timer.setSingleShot(True)
        self._gate_timer.setInterval(GATE_RETRY_MS)
        self._gate_timer.timeout.connect(self._start_check)
        self._loaded.connect(self._on_loaded)
        self._checked.connect(self._on_checked)
        self._paired_ready.connect(self._on_paired)

    # -- query interface -----------------------------------------------------------------------------------------------------

    def stored(self) -> DisplayScan | None:
        """The scan as the display sees it: one row per sample ROI, each with its effective reference (module docstring). None: no scan, or the file
        is still being read and paired.

        Under a spectral correction this is a copy of the view that carries the correction (``DisplayScan.spectral``); the arrays are shared. It is the same
        object until the view, the table or the mode changes, so the caches that key on its identity stay valid exactly that long."""
        if self._paired is None:
            return None
        base = self._paired
        if self._passbands is None or self._spectral_mode == "none":
            return base
        axis = correction_axis(self._passbands, base.wavelength_nm, self._spectral_mode)
        if self._shown is not None and self._shown[0] is base and self._shown[1] == axis.key:
            return self._shown[2]
        shown = replace(base, spectral=axis)
        self._shown = (base, axis.key, shown)  # holds `base`, so its identity cannot be reused while this is cached
        return shown

    def set_spectral_correction(self, passbands: Passbands | None, mode: str) -> None:
        """The spectral correction the display applies: the derived bands (None: no table) and the mode (``spectral_passband.MODES``). A change that alters what ``stored()``
        returns publishes ``results_changed`` (every panel redraws and every cache of fitted traces is dropped); nothing is scanned and the file is untouched."""
        mode = str(mode).strip().lower()

        def in_force(bands: Passbands | None, picked: str) -> tuple[str, str, str]:  # what the display would show: no correction at all is one state whatever the table
            return ("", "", "none") if bands is None or picked == "none" else (bands.sha256, bands.camera_sha256, picked)

        before = in_force(self._passbands, self._spectral_mode)
        self._passbands, self._spectral_mode = passbands, mode
        if before != in_force(passbands, mode) and self._paired is not None:
            self.results_changed.emit()

    def spectral_correction(self) -> tuple[Passbands | None, str]:
        """The bands and the mode as set (what the Spectra panel's "i" text describes)."""
        return self._passbands, self._spectral_mode

    def reference_note(self, roi_id: int) -> str:
        """Why a sample ROI has no reference numbers ("No reference: ..."; a linked reference that is not in the file yet), or ''."""
        return self._paired.problems.get(int(roi_id), "") if self._paired is not None else ""

    def reference_notes(self) -> dict[int, str]:
        """``reference_note`` for every ROI that has one, as a plain dict (safe to hand to a worker)."""
        return dict(self._paired.problems) if self._paired is not None else {}

    def path(self) -> Path | None:
        return self._path

    def stale_cubes(self, roi_ids: Collection[int] | None = None) -> frozenset[int] | None:
        """Dataset cubes where the results of any of ``roi_ids`` (None: any ROI) are not current; None = not known (no file, loading, or the
        first check has not finished)."""
        if self._stale is None or roi_ids is None or self._stale_rois is None:
            return self._stale
        return self._stale_rois.cubes(self._with_references(roi_ids))

    def is_cube_current(self, cube: int, roi_ids: Collection[int] | None = None) -> bool | None:
        """True / False when known, None when not. ``roi_ids``: the ROIs asked about (None: any)."""
        if self._file is None or self._stale is None:
            return None
        return int(cube) not in self.stale_cubes(roi_ids)

    def stale_rois(self, cube: int, roi_ids: Collection[int]) -> tuple[int, ...]:
        """Those of ``roi_ids`` whose results in ``cube`` are known to be out of date (a sample also through its linked reference ROIs): the
        same as asking :meth:`is_cube_current` about each one alone, in one pass."""
        ids = [int(i) for i in roi_ids]
        if self._file is None or self._stale is None:
            return ()
        if self._stale_rois is None:
            return tuple(ids) if int(cube) in self._stale else ()
        asked = {i: self._with_references((i,)) for i in ids}
        bad = self._stale_rois.out_of_date_in(cube, set().union(*asked.values()))
        return tuple(i for i in ids if not asked[i].isdisjoint(bad))

    def _with_references(self, roi_ids: Collection[int]) -> set[int]:
        """``roi_ids`` and the reference ROIs they are linked to: a sample's numbers are made from theirs."""
        wanted = {int(i) for i in roi_ids}
        return wanted.union(*(self._links.get(i, ()) for i in wanted))

    def stale_reason(self) -> str:
        """Why the whole file is stale ('the ROIs changed ...'), or '' when only some cubes are."""
        return self._reason

    def message(self) -> str:
        """A line for the panel: what is wrong with the file (cannot be read), or ''."""
        return self._message

    def is_loading(self) -> bool:
        return self._loading

    def is_checking(self) -> bool:
        return self._checking

    # -- commands --------------------------------------------------------------------------------------------------------------

    def set_scan_file(self, path: Path | None) -> None:
        """The active session's scan file (None: no dataset or no session). Drops what was held and loads the new file if it exists."""
        self.invalidate()
        self._path = path
        self.reload()

    def invalidate(self) -> None:
        """Drop the file and everything derived from it (dataset cleared, session switched)."""
        self._generation += 1
        self._timer.stop()
        self._loading = self._checking = self._recheck = self._check_wanted = False
        self._pair_generation += 1  # a pairing still running is dropped when it arrives
        self._publish_after_pairing = False
        self._pending_check = None
        had = self._file is not None
        self._file, self._paired, self._stale, self._reason, self._message = None, None, None, "", ""
        if had:
            self.results_changed.emit()

    def reload(self) -> None:
        """Read the file again (a scan just wrote it). Runs on plain threads; the old view stays until the new one is built."""
        path = self._path
        if path is None or not path.exists():
            if self._file is not None:
                self._pair_generation += 1
                self._publish_after_pairing = False
                self._file, self._paired, self._stale, self._reason = None, None, None, ""
                self.results_changed.emit()
            return
        self._generation += 1
        generation = self._generation
        self._loading = True
        self._pair_generation += 1  # a pairing of the old file is dropped
        self._checking = self._recheck = False  # a check of the old file is dropped when it arrives (older generation)
        self._pending_check = None
        self._start_thread(lambda: self._load(generation, path), "scan-results-load")

    def request_check(self) -> None:
        """Something that can alter a stored number changed: look again at what is out of date, after a short pause."""
        if self._file is None:
            return
        if self._held():
            self._check_wanted = True
            return
        self._timer.start()

    def set_start_gate(self, should_wait: Callable[[], bool] | None) -> None:
        """``should_wait()`` is asked just before a check starts (GUI thread); True postpones it by ``GATE_RETRY_MS`` and asks again. The app passes the
        "image first" rule (`panels/image_first.py`, which caps the wait): the check's snapshot of the app's inputs runs on the GUI thread (1.9-8.2 s on
        the 71,685-frame dataset) and its threads compete with the Image panel's reads of the planes next to the shown one (1.2-2 s each instead of 50 ms
        in a launch log, `docs/startup_and_close_2026-11-28.md`). None: never wait (tests)."""
        self._start_gate = should_wait

    def set_frame_warmer(self, warmer: FrameCacheWarmer | None) -> None:
        """Before a check's snapshot, fill the snapshot's frame-table cache in short steps (``frame_cache_warmer.py``) instead of reading 71,685 frames
        in one 1.2-3.3 s freeze of the GUI thread. None: the snapshot reads everything at once (tests)."""
        self._warmer = warmer

    def _held(self) -> bool:
        """No check may start now: the user paused the analysis displays, or none of the displays that show the answer is on screen."""
        return self._paused or self._displays_hidden

    def check_is_waiting(self) -> bool:
        """A check is wanted but held back (paused or nothing on screen to show it): ``stale_cubes()`` is as of the last check, and one runs
        when the hold ends. For code that waits for the first check (the start-up tracker) and must not wait for one that will not come."""
        return self._check_wanted and self._held()

    def set_paused(self, paused: bool) -> None:
        """Paused (the analysis displays are paused): no check starts, a wanted one waits; live again: it runs once. A running check finishes."""
        paused = bool(paused)
        if paused == self._paused:
            return
        was_held = self._held()
        self._paused = paused
        self._hold_changed(was_held)

    def set_displays_hidden(self, hidden: bool) -> None:
        """Nothing that shows the check's answer is on screen (the Spectra and Sensorgram docks are closed, behind another tab or the window is
        minimised): no check starts, since nobody could see it, and the freeze it costs (the snapshot of the app's inputs is on the GUI thread) buys
        nothing. One runs when a display is shown again. Independent of :meth:`set_paused`: the user's Live / Paused choice is not changed by it
        and holds again when the displays come back."""
        hidden = bool(hidden)
        if hidden == self._displays_hidden:
            return
        was_held = self._held()
        self._displays_hidden = hidden
        self._hold_changed(was_held)

    def _hold_changed(self, was_held: bool) -> None:
        now_held = self._held()
        if now_held == was_held:
            return
        if now_held:
            if self._timer.isActive():
                self._timer.stop()
                self._check_wanted = True
        elif self._check_wanted:
            self._check_wanted = False
            self._timer.start()

    def use_check_process(self, process: CheckProcess | None) -> None:
        """Run the staleness check in this worker process instead of on the check thread (`scan_check_process.py`; the app's ``main()`` only).
        It is started now, off the GUI thread, so the first check after the launch does not wait for its imports."""
        self._check_process = process
        if process is not None:
            threading.Thread(target=process.warm_up, name="scan-check-process-warmup", daemon=True).start()

    def shutdown(self) -> None:
        self._generation += 1
        self._timer.stop()
        if self._check_process is not None:
            self._check_process.shutdown()  # (a check waiting for it falls back to its thread and its answer is dropped: generation)
        for thread in self._threads:
            thread.join(timeout=3.0)

    # -- loading ----------------------------------------------------------------------------------------------------------------

    def _start_thread(self, work: Callable[[], None], name: str) -> None:
        self._threads = [t for t in self._threads if t.is_alive()]
        thread = threading.Thread(target=work, name=name, daemon=True)
        self._threads.append(thread)
        thread.start()

    def _load(self, generation: int, path: Path) -> None:
        """The loader thread: the file's header (axes, cell hashes, records; no numbers). The view is built after it (`_pair`)."""
        started, cpu_started = time.perf_counter(), time.thread_time()
        try:
            header = read_scan_header(path)
        except ScanFileError as exc:
            self._loaded.emit(generation, None, str(exc))
            return
        except BaseException as exc:  # nothing may escape a thread silently
            logger.exception("Reading the scan file failed")
            self._loaded.emit(generation, None, f"Could not read {path.name}: {exc}")
            return
        # cpu_ms far below ms = the thread waited (disk, or the interpreter lock held by another thread), not computed
        log_event(logger, "analysis.scan_loaded", logging.INFO, file=path.name, cubes=len(header.cube_indices), rois=len(header.roi_ids),
                  ms=round((time.perf_counter() - started) * 1000), cpu_ms=round((time.thread_time() - cpu_started) * 1000))
        self._loaded_emitted_at = time.perf_counter()
        self._loaded.emit(generation, header, None)

    def _on_loaded(self, generation: int, header: object, error: object) -> None:
        if generation != self._generation:
            return  # the session changed meanwhile
        self._loaded_applied_at = time.perf_counter()
        self._message = str(error) if error else ""
        self._file = header if isinstance(header, ScanHeader) else None
        self._stale = None  # unknown until the check below has run against this file
        self._reason = ""
        if self._file is None:
            self._loading = False
            self._paired = None
            self._publish_after_pairing = False
            self.results_changed.emit()
            self.staleness_changed.emit()
            return
        self._publish_after_pairing = True
        self._pending_check = None
        self._pair()  # publishes (results_changed, staleness_changed) when the view is in place
        # The check needs only the header's cell hashes: it runs while the view is built (each ~45 s on the LbL session), its answer held
        # until the view is shown (`_on_checked`), so that out-of-date marks never describe numbers not yet shown.
        self._start_check()

    # -- pairing samples with their references -------------------------------------------------------------------------------------

    def request_pairing(self) -> None:
        """The roles or links of the ROIs changed (a link, an unlink, a role change, a session restored): make the display's view of the scan again,
        reading the file block by block (`display_scan`). Nothing is scanned; the old view stays until the new one is built. Without a loaded file there
        is nothing to do: the view is made when one arrives."""
        if self._file is not None:
            self._pair()

    def request_pairing_after_renumbering(self) -> None:
        """ROIs were deleted or renumbered (`RoiToolbox.roi_ids_renumbered`): the file still holds the old numbers until the next Update, so the view is made
        again to leave out every ROI whose number now names another ROI (`scan_identity`, `reference_pairing.pair_scan`). Debounced: deleting several ROIs in a
        row builds it once."""
        if self._file is not None:
            self._renumber_timer.start()

    def _snapshot_rois(self) -> list[AreaRoi]:
        """The ROIs as they are now, copied (GUI thread: the toolbox hands out live objects, and the view is built on another thread)."""
        return [copy.copy(roi) for roi in self._rois_source()] if self._rois_source is not None else []

    def _pair(self) -> None:
        header = self._file
        rois = self._snapshot_rois()
        self._links = {int(r.area_roi_id): tuple(int(i) for i in r.reference_roi_ids) for r in rois if r.reference_roi_ids and not is_reference(r)}
        self._pair_generation += 1
        generation = self._pair_generation
        self._start_thread(lambda: self._pair_work(generation, header, rois), "scan-results-pair")

    def _pair_work(self, generation: int, header: ScanHeader, rois: list[AreaRoi]) -> None:
        """The thread that builds the view: stops between two blocks when a newer request has replaced this one (another file, another pairing)."""
        started, cpu_started = time.perf_counter(), time.thread_time()
        stages: dict[str, float] = {}
        try:
            changed = ids_with_changed_identity(header, rois)
            display = build_display_scan(header, rois, changed, cancelled=lambda: generation != self._pair_generation, stages=stages)
        except Cancelled:
            return  # replaced by a newer request, which publishes its own view
        except ScanFileChanged as exc:  # a scan replaced the file meanwhile: it reads the file again when it has finished
            self._paired_ready.emit(generation, None, f"{exc}; it is read again when the scan has finished.")
            return
        except ScanFileError as exc:
            self._paired_ready.emit(generation, None, str(exc))
            return
        except BaseException as exc:  # nothing may escape a thread silently
            logger.exception("Reading the scan results failed")
            self._paired_ready.emit(generation, None, f"Could not read the scan results: {exc}")
            return
        # read_ms: this thread reading the file's blocks; pair_ms: the pairing threads' time added up (runs beside the reading); wait_ms: this
        # thread waiting for the pairing (above ~0 = the pairing, not the reading, sets the time); cpu_ms far below ms = it waited (disk, lock)
        log_event(logger, "analysis.scan_paired", logging.INFO, rois=len(rois), rows=len(display.roi_ids), renumbered=len(changed),
                  linked=sum(1 for s in display.sources.values() if s == SOURCE_LINKED), ms=round((time.perf_counter() - started) * 1000),
                  cpu_ms=round((time.thread_time() - cpu_started) * 1000), **{k: round(v) for k, v in stages.items()},
                  view_mb=round(sum(a.nbytes for a in (display.mean, display.has_pixels, display.sample_pixels, display.mask_touched, display.cell_hash)) / 1e6))
        self._paired_ready.emit(generation, display, None)

    def _on_paired(self, generation: int, paired: object, error: object) -> None:
        if generation != self._pair_generation:
            return  # another pairing was asked for, or the file changed meanwhile
        self._loading = False
        same_cells = True  # the view's cells are the ones the check compared (or will compare)
        if isinstance(paired, DisplayScan):
            self._paired = paired
            same_cells = self._file is not None and np.array_equal(self._file.cell_hash, paired.file.cell_hash)
            self._file = paired.file  # the cell hashes as read with the numbers shown
            if self._publish_after_pairing:  # a new file: its message starts empty (a rebuild after a link keeps what the check said)
                self._message = ""
        else:  # said, never hidden: the panels show the message instead of numbers made without the pairing
            self._paired = None
            self._message = str(error or "Could not pair the samples with their references.")
        self.results_changed.emit()
        if self._publish_after_pairing:
            self._publish_after_pairing = False
            pending, self._pending_check = self._pending_check, None
            if pending is not None and same_cells:
                self._apply_check(*pending)
            else:
                self.staleness_changed.emit()
            if not same_cells and self._file is not None:  # a scan wrote cells between the header and the view: compare the view's
                QTimer.singleShot(0, self._start_check)  # (not self._timer.start(0): that would change the debounce interval for good)

    # -- staleness check ----------------------------------------------------------------------------------------------------------

    def _start_check(self) -> None:
        if self._file is None or self._path is None:
            return
        if self._held():
            self._check_wanted = True
            return
        if self._checking:
            self._recheck = True
            return
        if self._scan_running():
            return  # the scan reloads the file and asks again when it is done
        if self._start_gate is not None and self._start_gate():
            self._gate_timer.start()  # the image comes first; ask again shortly (a call meanwhile finds the timer running and does the same)
            return
        t_start = time.perf_counter()
        try:
            source = self._source_factory()
            if self._warmer is not None and source.frame_cache is not None and not self._warmer.is_filled_for(source):
                self._warmer.warm(self._start_check)  # the tables are read in short steps; this check starts again when they are there
                return
            snapshot = take_snapshot(source)  # GUI thread: reads the modules; ~0.1 s on the 71,685-frame dataset (4.1 s, then 1.1-3.5 s, before two fixes)
        except (ValueError, RuntimeError) as exc:  # no dataset, no ROIs...: nothing to compare
            self._stale, self._reason = None, ""
            self._message = str(exc)
            self.staleness_changed.emit()
            return
        stored, generation = self._file, self._generation
        self._checking = True
        self.staleness_changed.emit()
        # GUI-thread part of a check, for the log: how long after the file was applied the check got its turn, and what the snapshot cost
        waits = {
            "handover_ms": round((self._loaded_applied_at - self._loaded_emitted_at) * 1000) if self._loaded_applied_at >= self._loaded_emitted_at > 0 else None,
            "start_wait_ms": round((t_start - self._loaded_applied_at) * 1000) if self._loaded_applied_at else None,
            "snapshot_ms": round((time.perf_counter() - t_start) * 1000),
        }
        self._loaded_applied_at = 0.0  # a later check (a ROI edit) is not "after the load"
        self._start_thread(lambda: self._check(generation, stored, snapshot, waits), "scan-results-check")

    def _check(self, generation: int, stored: ScanHeader, snapshot: ScanSnapshot, waits: dict[str, int | None] | None = None) -> None:
        """The check thread: in the worker process when the app gave one (`use_check_process`: the work then never holds the window's
        interpreter lock), else here. Same function, same answer either way (`scan_check_process.check_staleness`)."""
        started, cpu_started = time.perf_counter(), time.thread_time()
        process = self._check_process
        try:
            hashes = StoredHashes.of(stored)
            if process is not None:
                outcome, where = process.run(snapshot, hashes)
            else:
                outcome, where = check_staleness(snapshot, hashes), "thread"
        except ValueError as exc:  # e.g. no ROIs: the whole file is out of date for the current setup
            self._checked.emit(generation, None, str(exc))
            return
        except BaseException as exc:
            logger.exception("Checking the scan file failed")
            self._checked.emit(generation, None, f"Could not check the scan: {exc}")
            return
        result = (outcome.stale, outcome.reason, outcome.rois)
        # plan_ms / hash_ms / compare_ms: the check's own parts (where it ran); ms: all of it as this thread saw it (with the trip to the process).
        # app_cpu_ms: what this thread itself computed (with a process: the packing). cpu_ms: the check's own computing, where it ran.
        log_event(logger, "analysis.scan_checked", logging.INFO, stale_cubes=len(result[0]), cubes=len(stored.cube_indices),
                  reason=result[1] or "-", where=where, ms=round((time.perf_counter() - started) * 1000), cpu_ms=outcome.cpu_ms,
                  app_cpu_ms=round((time.thread_time() - cpu_started) * 1000),
                  plan_ms=outcome.plan_ms, hash_ms=outcome.hash_ms, compare_ms=outcome.compare_ms, hashed_cubes=outcome.hashed_cubes,
                  **(waits or {}))
        self._checked.emit(generation, result, None)

    def _on_checked(self, generation: int, result: object, error: object) -> None:
        if generation != self._generation:
            return
        self._checking = False
        if self._publish_after_pairing:  # a new file whose view is still being built: the answer is shown with the view (`_on_paired`)
            self._pending_check = (result, error)
        else:
            self._apply_check(result, error)
        if self._recheck:
            self._recheck = False
            self._timer.start()

    def _apply_check(self, result: object, error: object) -> None:
        if result is not None:
            self._stale, self._reason, self._stale_rois = result
            self._message = ""
        else:
            self._stale, self._reason = None, ""
            self._message = str(error or "")
        self.staleness_changed.emit()
