"""``LblFitModule``: the LbL fit of every ROI that has step numbers, for the ROI / Groups table's S0 column and the Signal map.

**What it is.** The reader of the fit options (`LblFitSettings` below, the session value: `analysis/lbl_fit.LblFitOptions`) and the owner of one fit per sample ROI (`analysis/lbl_fit.fit_lbl`): the
ROI's step means in the LbL steps (`ExperimentPlanModule.lbl_steps`, cycle 0 first) and their SEMs, exactly the numbers of the table's step columns
(`StepTableModule.roi_numbers`). Nothing is fitted here that the table has not calculated: a ROI without step numbers has no fit.

**When it fits.** Only while something shows the numbers (`set_active`, the table's S0 column), and then by itself: the fit is derived from numbers already calculated,
like the S_bulk column, so a change of the numbers, the LbL steps or the options starts a new run (after a short pause, so a burst of changes runs once). A fit is
tied to the very numbers it was made from (the `RowNumbers` object, the LbL steps and the options): it is never shown for other numbers. Whether it is current is
whether those numbers are (`StepTableModule.roi_numbers`).

**Threads.** The fits run in the trace helper process (`TracePool.run_batches`; ~0.7 ms per ROI, ~1.3 s for 2000 ROIs: never on the GUI thread, app rule), waited for on a
worker thread; without a helper (tests) in that thread. The newest run wins: a superseded run is cancelled and what it returned is dropped. Progress and the result
come back as signals.

**The poor-fit flag** is relative to the median chi2 of the sample ROIs fitted (`mark_poor_fits`), so it is added after every run over all fits held, never per ROI.

**A group** gets the mean of its member ROIs' S0 (with SD and SEM over the members): per-ROI fits averaged, never a fit of the group's averaged curve (LSPRi rule).
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, fields
from typing import TYPE_CHECKING

import numpy as np
from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ..analysis.lbl_fit import FLAG_NOT_LEVELLED, FLAG_POOR_FIT, LblFit, LblFitOptions, fit_many, mark_poor_fits
from ..applog import log_event
from ..undo import FunctionCommand, undo_manager

if TYPE_CHECKING:  # only used in annotations
    from ..analysis.trace_store import TraceStore
    from ..roi import RoiToolbox
    from .experiment_plan_module import ExperimentPlanModule
    from .step_table_module import StepTableModule

logger = logging.getLogger(__name__)

_DEBOUNCE_MS = 200
_BATCH_ROIS = 250  # ROIs per task of the helper process (~0.2 s): progress and cancel at that step
_PROGRESS_MIN_ROIS = 2 * _BATCH_ROIS


@dataclass(frozen=True)
class _Entry:
    numbers: object  # the step table's RowNumbers the fit was made from (kept, so identity means "the same numbers")
    refs: tuple
    options: LblFitOptions
    fit: LblFit


@dataclass(frozen=True)
class GroupS0:
    """A group row's S0: the mean over its member ROIs that have a fit, with the SD and SEM of those members' S0."""

    mean: float
    sd: float
    sem: float
    n_fitted: int
    n_members: int
    current: bool


@dataclass(frozen=True)
class FitSummary:
    """What the column header says: how many sample ROIs have a fit, how many have none, how many carry each flag, and the median chi2 the poor-fit flag is relative to."""

    fitted: int
    no_fit: int
    flags: dict[str, int]
    median_chi2: float
    running: bool


def options_to_dict(options: LblFitOptions) -> dict[str, object]:
    """The options as plain data (the session block, the export record); an infinite limit is written as None (JSON has no infinity)."""
    out: dict[str, object] = {}
    for key, value in asdict(options).items():
        out[key] = None if isinstance(value, float) and math.isinf(value) else value
    return out


def options_from_dict(data: object) -> LblFitOptions:
    """The options from plain data; a missing or unreadable field keeps its default (logged), unknown fields are ignored. Raises nothing."""
    defaults = LblFitOptions()
    if not isinstance(data, dict):
        return defaults
    values: dict[str, object] = {}
    for f in fields(LblFitOptions):
        if f.name not in data:
            continue
        raw, default = data[f.name], getattr(defaults, f.name)
        try:
            if f.name == "last_cycle":
                values[f.name] = None if raw is None else int(raw)
            elif f.name == "a_max":
                values[f.name] = math.inf if raw is None else float(raw)
            elif isinstance(default, bool) or isinstance(default, str):
                values[f.name] = type(default)(raw)
            elif isinstance(default, int):
                values[f.name] = int(raw)
            else:
                values[f.name] = float(raw)
        except (TypeError, ValueError):
            logger.warning("LbL fit option %s=%r could not be read; the default %r is used", f.name, raw, default)
    options = LblFitOptions(**values)  # type: ignore[arg-type]
    if options.problem():
        logger.warning("LbL fit options from the session cannot be used (%s); the defaults are used", options.problem())
        return defaults
    return options


class LblFitSettings(QObject):
    """The LbL fit options as a session value (block "lbl_fit", schema 1.27), on their own so the session can hold them before the fit module exists (that one needs
    the step table). `changed` on every new value, restored or edited (the autosave and the fit module both follow it)."""

    changed = pyqtSignal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._options = LblFitOptions()

    def options(self) -> LblFitOptions:
        return self._options

    def set_options(self, options: LblFitOptions) -> None:
        """New fit options, one Edit > Undo step; raises ValueError when they cannot be used (`LblFitOptions.problem`)."""
        problem = options.problem()
        if problem:
            raise ValueError(problem)
        old = self._options
        if options != old:
            self._apply(options)
            undo_manager.push(FunctionCommand("LbL fit options", undo_fn=lambda: self._apply(old), redo_fn=lambda: self._apply(options), merge_key=self))

    def _apply(self, options: LblFitOptions) -> None:
        self._options = options
        self.changed.emit()

    def state(self) -> dict[str, object] | None:
        """The session block: the options as plain data; None while they are the defaults (the block is then not written)."""
        if self._options == LblFitOptions():
            return None
        return {"options": options_to_dict(self._options)}

    def restore_state(self, state: object) -> None:
        """The session block back (None or unreadable: the defaults)."""
        options = options_from_dict(state.get("options") if isinstance(state, dict) else None)
        if options != self._options:
            self._options = options
            self.changed.emit()


class LblFitModule(QObject):
    fits_changed = pyqtSignal()
    """Fits arrived or were dropped: repaint the S0 column and the Signal map."""
    options_changed = pyqtSignal()
    """The fit options changed (`LblFitSettings.changed`, passed on)."""
    started = pyqtSignal(str)
    progress = pyqtSignal(float, str)
    finished = pyqtSignal(str, str)
    """("completed" | "failed" | "cancelled", message)."""
    _result_ready = pyqtSignal(int, object, object)  # (generation, [(roi id, fit)] | None, error | None) - from the worker thread
    _progress_from_worker = pyqtSignal(int, int, int)  # (generation, batches done, total)

    def __init__(
        self,
        step_table: StepTableModule,
        experiment_plan: ExperimentPlanModule,
        roi_toolbox: RoiToolbox,
        traces: TraceStore | None = None,
        settings: LblFitSettings | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._steps = step_table
        self._plan = experiment_plan
        self._toolbox = roi_toolbox
        self._traces = traces
        self._settings = settings if settings is not None else LblFitSettings(self)
        self._settings.changed.connect(self._on_options_changed)
        self._active = False
        self._wanted: set[str] = set()  # who shows the fits now (`set_active`)
        self._refs_of: tuple[tuple, tuple] | None = None  # (the plan's LbL steps, their refs): `_refs` is asked once per ROI
        self._entries: dict[int, _Entry] = {}
        self._marked: dict[int, LblFit] = {}  # the held fits with the poor-fit flag added over all of them
        self._median = math.nan
        self._generation = 0
        self._cancel: threading.Event | None = None
        self._running_rois = 0
        self._pending: dict[int, tuple] = {}  # roi id -> (numbers, LbL refs, options) the running fit is made from
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(_DEBOUNCE_MS)
        self._timer.timeout.connect(self._refresh)
        self._result_ready.connect(self._on_result)
        self._progress_from_worker.connect(self._on_progress)
        step_table.numbers_changed.connect(self._schedule)
        experiment_plan.steps_changed.connect(lambda _reason: self._schedule())

    # -- options (a session value) -------------------------------------------------------------------------------------------

    @property
    def _options(self) -> LblFitOptions:
        return self._settings.options()

    def options(self) -> LblFitOptions:
        return self._settings.options()

    def settings(self) -> LblFitSettings:
        return self._settings

    def set_options(self, options: LblFitOptions) -> None:
        """New fit options (`LblFitSettings.set_options`; raises ValueError when they cannot be used). Every fit is made again (while active)."""
        self._settings.set_options(options)

    def _on_options_changed(self) -> None:
        self._remark()
        self.options_changed.emit()
        self.fits_changed.emit()  # the held fits were made with other options: none is shown until the new run is in
        self._schedule()

    def record(self) -> dict[str, object]:
        """What produced the S0 numbers, for the record beside an exported table."""
        summary = self.summary()
        return {
            "options": options_to_dict(self._options),
            "lbl_steps": [{"cycle": k, "order": s.order, "note": s.label} for k, s in enumerate(self._plan.lbl_steps())],
            "median_chi2_red": None if not math.isfinite(summary.median_chi2) else summary.median_chi2,
            "what": (
                "per ROI, y = B + A (1 - exp(-n / tau)) fitted to the step means of the LbL steps (weights 1/sem^2 unless 'equal'), n = cycle - origin cycle "
                "(start_cycle - 1); S0 = A / tau, the slope at the origin cycle (trace unit per bilayer). Uncertainties from the fit covariance, raised by "
                "sqrt(reduced chi2) when above 1. Flags: 'not levelled off' (window < levelled_factor x tau), 'at a limit', 'poor fit' (reduced chi2 > "
                "poor_fit_factor x the median over the sample ROIs fitted). A group: the mean of its member ROIs' S0 (analysis/lbl_fit.py)."
            ),
        }

    # -- what the table and the map read -------------------------------------------------------------------------------------

    def set_active(self, active: bool, who: str = "table") -> None:
        """`who` shows the fits now (True) or no longer does (False). The fits run while anything shows them (the ROI table's S0 column: "table"; the LbL plot's
        fitted curves: "plot"); with nothing left no new run starts and a running one is cancelled; what is held stays."""
        wanted = set(self._wanted)
        (wanted.add if active else wanted.discard)(who)
        if wanted == self._wanted:
            return
        self._wanted = wanted
        if bool(wanted) == self._active:
            return
        self._active = bool(wanted)
        if self._active:
            self._schedule()
        elif self._cancel is not None:
            self._cancel.set()

    def is_active(self) -> bool:
        return self._active

    def roi_fit(self, roi_id: int) -> tuple[LblFit, bool] | None:
        """The ROI's fit (poor-fit flag included) and whether it is current; None when the ROI has none yet, or its fit was made from other numbers."""
        roi_id = int(roi_id)
        entry = self._entries.get(roi_id)
        found = self._steps.roi_numbers(roi_id)
        if entry is None or found is None:
            return None
        numbers, current = found
        if entry.numbers is not numbers or entry.refs != self._refs() or entry.options != self._options:
            return None  # made from other numbers: a new run is on its way
        return self._marked.get(roi_id, entry.fit), current

    def group_value(self, members: Sequence[int]) -> GroupS0 | None:
        """A group row's S0 from its sample members' fits; None when no member has one."""
        ids = self._toolbox.sample_ids(members)
        values, current = [], True
        for roi_id in ids:
            found = self.roi_fit(roi_id)
            if found is None:
                current = False
                continue
            fit, fit_current = found
            current = current and fit_current
            if fit.ok:
                values.append(fit.s0)
        if not values:
            return None
        arr = np.asarray(values, dtype=np.float64)
        n = arr.size
        sd = float(arr.std(ddof=1)) if n > 1 else math.nan
        return GroupS0(float(arr.mean()), sd, sd / math.sqrt(n) if n > 1 else math.nan, n, len(ids), current and n == len(ids))

    def summary(self) -> FitSummary:
        """The share of sample ROIs with each flag (for the column header's hover)."""
        flags = {FLAG_NOT_LEVELLED: 0, FLAG_POOR_FIT: 0}
        fitted = no_fit = 0
        for roi_id in self._entries:
            found = self.roi_fit(roi_id)
            if found is None:
                continue
            fit = found[0]
            if not fit.ok:
                no_fit += 1
                continue
            fitted += 1
            for flag in fit.flags:
                flags[flag] = flags.get(flag, 0) + 1
        return FitSummary(fitted, no_fit, flags, self._median, self._cancel is not None)

    def median_chi2(self) -> float:
        return self._median

    # -- fitting ----------------------------------------------------------------------------------------------------------------

    def _refs(self) -> tuple:
        steps = self._plan.lbl_steps()  # (the same tuple while the plan and the series are unchanged)
        if self._refs_of is None or self._refs_of[0] is not steps:
            self._refs_of = (steps, tuple(step.ref for step in steps))
        return self._refs_of[1]

    def _schedule(self, *_args: object) -> None:
        if self._active:
            self._timer.start()

    def _refresh(self) -> None:
        """Fit the sample ROIs whose numbers, LbL steps or options differ from what their fit was made from; drop the fits of ROIs that have no numbers."""
        refs = self._refs()
        held = set()
        series = []
        for roi_id in self._toolbox.sample_ids(self._steps.roi_ids_with_numbers()):
            found = self._steps.roi_numbers(roi_id)
            if found is None:
                continue
            numbers = found[0]
            held.add(int(roi_id))
            entry = self._entries.get(int(roi_id))
            if entry is not None and entry.numbers is numbers and entry.refs == refs and entry.options == self._options:
                continue
            if len(refs) < 2:
                continue
            values = [numbers.value_at(ref) for ref in refs]
            series.append((int(roi_id), numbers, [v.mean for v in values], [v.sem for v in values]))
        dropped = [roi_id for roi_id in self._entries if roi_id not in held or len(refs) < 2]
        for roi_id in dropped:
            del self._entries[roi_id]
        if dropped:
            self._remark()
            self.fits_changed.emit()
        if not series:
            return
        if self._cancel is not None:
            self._cancel.set()  # superseded
        self._generation += 1
        generation, options, cancel = self._generation, self._options, threading.Event()
        self._cancel = cancel
        self._running_rois = len(series)
        self._pending = {roi_id: (numbers, refs, options) for roi_id, numbers, _m, _s in series}
        batches = [([(roi_id, m, s) for roi_id, _n, m, s in series[i : i + _BATCH_ROIS]], options) for i in range(0, len(series), _BATCH_ROIS)]
        self.started.emit(f"fitting the LbL series of {len(series)} ROI{'s' if len(series) != 1 else ''}")
        pool = None if self._traces is None else self._traces.pool()
        threading.Thread(target=self._work, args=(generation, batches, cancel, pool), name="lbl-fit", daemon=True).start()

    def _work(self, generation: int, batches: list, cancel: threading.Event, pool) -> None:
        """Worker thread: the batches in the helper process (or here, without one); the result goes back as a signal."""
        t0 = time.perf_counter()
        try:
            if pool is not None:
                results, cancelled = pool.run_batches(
                    fit_many, batches, cancel.is_set, lambda done, total: self._progress_from_worker.emit(generation, done, total), event="lbl_fit.run",
                )
            else:
                results, cancelled = [], False
                for i, batch in enumerate(batches):
                    if cancel.is_set():
                        cancelled = True
                        break
                    results.append(fit_many(*batch))
                    self._progress_from_worker.emit(generation, i + 1, len(batches))
            fits = [item for batch in results for item in batch]
            log_event(logger, "lbl_fit.done", logging.DEBUG, rois=len(fits), cancelled=bool(cancelled), wall_ms=round((time.perf_counter() - t0) * 1e3, 1))
            self._result_ready.emit(generation, None if cancelled else fits, None)
        except Exception as exc:  # reported to the user (finished "failed") and logged, never swallowed
            logger.exception("LbL fit failed")
            self._result_ready.emit(generation, None, exc)

    def _on_progress(self, generation: int, done: int, total: int) -> None:
        if generation == self._generation and self._running_rois >= _PROGRESS_MIN_ROIS:
            self.progress.emit(done / max(total, 1), f"LbL fit: {min(done * _BATCH_ROIS, self._running_rois)} of {self._running_rois} ROIs")

    def _on_result(self, generation: int, fits: object, error: object) -> None:
        if generation != self._generation:
            return  # superseded: a newer run is on its way
        self._cancel = None
        if error is not None:
            self.finished.emit("failed", f"LbL fit failed: {error}")
            self.fits_changed.emit()
            return
        if fits is None:
            self.finished.emit("cancelled", "LbL fit cancelled")
            self.fits_changed.emit()
            return
        for roi_id, fit in fits:  # type: ignore[union-attr]
            numbers, refs, options = self._pending[roi_id]
            self._entries[roi_id] = _Entry(numbers, refs, options, fit)
        self._remark()
        self.finished.emit("completed", f"LbL fit of {len(fits)} ROI{'s' if len(fits) != 1 else ''} done")  # type: ignore[arg-type]
        self.fits_changed.emit()

    def _remark(self) -> None:
        """The poor-fit flag over all held fits made with the current options and LbL steps."""
        refs = self._refs()
        keys = [roi_id for roi_id, e in self._entries.items() if e.refs == refs and e.options == self._options]
        marked, self._median = mark_poor_fits([self._entries[k].fit for k in keys], self._options)
        self._marked = dict(zip(keys, marked))

    def cancel(self) -> None:
        """Stop the running fit (the status bar's Cancel); what is held stays, and nothing starts again until the numbers, the steps or the options change."""
        if self._cancel is not None:
            self._cancel.set()

    def clear(self) -> None:
        """Another dataset: drop every fit and stop a run."""
        self._generation += 1
        if self._cancel is not None:
            self._cancel.set()
        self._cancel = None
        self._entries, self._marked, self._median = {}, {}, math.nan
        self.fits_changed.emit()
