"""``HistogramPanel`` (sketch §7 "Display panels" > Histogram, §10).

Self-sufficient per the maintainer's own description: pulls "current
displayed image" from :class:`~lspr_imaging_app.panels.image.panel.ImagePanel`
(one narrow read - `image_rendered`/`image_cleared`), computes and plots its
own histogram, and drives its own Highlight-range selection through
:class:`~lspr_imaging_app.selection.HighlightRangeModule`.

**Why this only ever subscribes to `ImagePanel`'s two signals, and nothing
from Mask/ROI Toolbox/Chromatic/Geometry directly**: those four are still
read here (`resolve_mask_source`, `affine_for`, `.settings()`, `.rois()`),
but only as *queries* at redraw time, never as signal subscriptions - because
`ImagePanel` already re-renders (and therefore re-emits `image_rendered`) on
every change any of them can make (`ImagePanel._connect_modules`: geometry,
mask, chromatic, and ROI changes all schedule a redraw there). Subscribing
to them a second time here would just be redundant bookkeeping for the same
event `ImagePanel` already turns into a signal this panel already listens to.

**Highlight range is shared state, not Histogram-owned** (maintainer's
explicit direction, 2026-09-29 - see `HighlightRangeModule`'s own
docstring): dragging the region calls `HighlightRangeModule.set_range`, and
this panel reacts to `range_changed` the same way a fresh drag would,
exactly like `ImagePanel`'s ROI-drag -> `RoiToolbox.request_move` ->
`geometry_changed` -> redraw one-way flow. Mask and ROI Toolbox read the
same module directly and need no reference to this panel at all - see
`HighlightRangeModule`'s docstring for why that shape was chosen over
Histogram-specific pub/sub.

**Percent-vs-counts and linear-vs-log are independent controls**, each set
from `HistogramPlotSettingsDialog` (opened via the plot's corner gear icon)
- a deliberate improvement over the stable app, where log mode silently
forced counts too. The Highlight-range min/max fields live as a floating
readout on the plot itself (`HighlightRangeReadout`), not in this panel;
this panel only supplies the dialog's initial values and reacts to its
changes, the same query/command shape it uses for everything else.

Deferred work (Mask/ROI-detection wiring, the "wand" auto-range button,
Image<->Histogram cursor sync, the maybe-Residual curve) is tracked in
`docs/rewrite_build_log_2026-09.md`'s "Still open" note, not duplicated
here.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from PyQt6.QtCore import QSignalBlocker, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget

from ...analysis.worker import AnalysisWorker
from ...applog.events import emit_timing, timed
from ...image_tools import GeometryModule, MaskModule
from ...image_tools.corrections.module import CorrectionsModule
from ...image_tools.preprocess import resolve_external_mask
from ...roi import RoiToolbox
from ...selection import HighlightRangeModule, SelectionModule
from ..image.lock_layer import BORDER_COLOR as LOCK_COLOR
from ..image.panel import ImagePanel
from ..image.selection_palette import PAST
from ...storage.ui_state_keys import HISTOGRAM_CURSOR_READOUT, HISTOGRAM_CURVE_STYLES, HISTOGRAM_SHOW_EVERYTHING, read
from ..ui_state import UiStateStore
from ..visibility_gate import HiddenPanelGate
from . import compute
from .plot import HistogramPlot
from .roi_masks import RoiMaskProvider
from .settings_dialog import Y_MODES, HistogramPlotSettingsDialog

logger = logging.getLogger(__name__)

# 0: only merges the triggers of one pass of the event loop (a new frame and its ROI masks). The pace is set by the
# worker instead ("update when ready", 2026-12-17): see `_schedule_redraw`.
_REDRAW_COALESCE_MS = 0
_JOIN_SECONDS = 5.0


@dataclass(frozen=True)
class _RedrawJob:
    """One redraw handed to the worker thread: everything it reads, captured on the GUI thread.

    The arrays are shared, not copied, because none of them is modified in place anywhere in the app: the frame
    (a new array per rendered frame), the area-selection region (read-only, replaced when it changes), the
    ignore mask (the cached, read-only result of `resolve_external_mask`) and the ROI masks (`RoiMaskProvider`'s
    cached unions, never written after they are built)."""

    generation: int  # `HistogramPanel._generation` when it was made; a job from before a clear is dropped
    frame: tuple[int, float]  # (cube index, wavelength) the image belongs to
    image: np.ndarray
    region: np.ndarray | None
    ignore_mask: np.ndarray | None
    edges: np.ndarray
    bin_width: float
    extra_regions: dict[str, np.ndarray] = field(default_factory=dict)  # "Everything" view: the selection / lock maps, counted besides the frame
    # The ROI curves' masks by curve name (`_roi_masks_for`); `None` = no such ROIs, or still being built
    # in the background (that curve draws empty; `_on_roi_masks_ready` asks for a redraw once they are there).
    roi_masks: dict[str, np.ndarray | None] = field(default_factory=dict)


def _same_inputs(a: _RedrawJob, b: _RedrawJob) -> bool:
    """Whether two jobs read exactly the same things, so they give the same counts: the same frame, bin width and
    generation, and the *same array objects* (`is`, never a value compare: the arrays are never modified in place, and
    the producers hand back the same cached object while nothing changed - the frame from the render thread, the
    selection maps, the resolved ignore mask, the ROI unions). A rebuilt-but-equal array counts as a change: the cost is
    one recount, never a wrong curve."""
    if (a.generation, a.frame, a.bin_width) != (b.generation, b.frame, b.bin_width):
        return False
    if a.image is not b.image or a.region is not b.region or a.ignore_mask is not b.ignore_mask:
        return False
    for mine, theirs in ((a.extra_regions, b.extra_regions), (a.roi_masks, b.roi_masks)):
        if mine.keys() != theirs.keys() or any(mine[name] is not theirs[name] for name in mine):
            return False
    return True


class HistogramPanel(QWidget):
    """Plots a histogram of the currently displayed image and drives the
    shared Highlight-range selection."""

    # Carries the whole settings-dialog state (y_mode, log_y, bin_width_px;
    # line_width_px until 2026-12-16) after any one of them changes - one signal rather than
    # three, since `app_rewrite.py`'s only use for it is writing them all
    # back to `AppSettings` together (2026-09-30, same "app-level setting is
    # one field plus one wiring line" mechanism `AppSettings`'s own
    # docstring describes for `theme`/etc). `y_mode`
    # is one of `settings_dialog.Y_MODES` ("percent"/"counts"/"normalized"),
    # not a bool - widened 2026-09-30 to add the "Normalized (peak = 1)"
    # mode (maintainer's spec: "normalization would be towards highest
    # value"), which needs a third state a percent/counts bool cannot hold.
    display_settings_changed = pyqtSignal(str, bool, int)

    _counts_ready = pyqtSignal(object, object, int)  # (job, RedrawCounts or None, camera value step); from the worker thread

    _Y_LABELS = {"percent": "Pixels (%)", "counts": "Counts", "normalized": "Normalized"}

    def __init__(
        self,
        image_panel: ImagePanel,
        geometry: GeometryModule,
        mask: MaskModule,
        chromatic: CorrectionsModule,  # the transforms (chromatic + position correction)
        roi_toolbox: RoiToolbox,
        highlight_range: HighlightRangeModule,
        parent: QWidget | None = None,
        *,
        initial_y_mode: str = "percent",
        initial_log_y: bool = False,
        initial_bin_width: float = compute.DEFAULT_BIN_WIDTH,
        selection: SelectionModule | None = None,
        value_step: Callable[[], int] | None = None,
    ) -> None:
        """``value_step()``: the loaded dataset's camera value step (`DatasetModule.value_step`; 16 for 12-bit data). Asked on
        the worker thread (it may read a plane once); the bin width is then kept to multiples of it (`compute.snap_bin_width`)."""
        super().__init__(parent)
        self._selection = selection
        self._value_step_of_dataset: Callable[[], int] = value_step if value_step is not None else (lambda: 1)
        self._value_step = 1  # the step the bins follow: the last one the worker reported
        self._image_panel = image_panel
        self._geometry = geometry
        self._mask = mask
        self._chromatic = chromatic
        self._roi_toolbox = roi_toolbox
        self._highlight_range = highlight_range

        self._image: np.ndarray | None = None
        self._frame: tuple[int, float] | None = None
        # The ROI curves need the union of every ROI's masks: cached, and built in the
        # background for many ROIs (roi_masks.py). The masks go to the worker with the frame; the
        # worker counts them too (2026-12-16: they were counted here, on the GUI thread, up to ~12 ms per curve).
        self._roi_masks = RoiMaskProvider(self)
        # Same, for just the ROIs selected in the ROI table (their own cache: a different ROI subset).
        self._selected_masks = RoiMaskProvider(self)
        # The last job drawn and its counts: a Y-mode change only rescales these, no new counting (2026-12-16).
        self._last_drawn: tuple[_RedrawJob, compute.RedrawCounts] | None = None
        # The newest job handed to the worker (or queued) whose result is drawn or still to be drawn: a redraw with
        # exactly its inputs is skipped (`_same_inputs`). Cleared whenever such a result is not drawn after all.
        self._last_submitted: _RedrawJob | None = None
        self._bin_width = float(initial_bin_width)
        self._y_mode = initial_y_mode if initial_y_mode in Y_MODES else "percent"
        self._log_y = bool(initial_log_y)
        self._settings_dialog: HistogramPlotSettingsDialog | None = None
        # Set only by `_on_settings_bin_width_changed`, consumed and cleared
        # by `_redraw` once the (scheduled) redraw it is waiting for
        # actually happens - see `_redraw`'s own comment for why the Y
        # refit can't just happen immediately in the settings handler.
        self._pending_y_refit = False
        # False: the plot narrows to the area selection (while the View ribbon is rolled down). True: the whole frame stays and the
        # selection / lock are extra curves (the icon-row toggle, 2026-11-23; remembered, `restore_ui_state`).
        self._show_everything = False

        self._build_ui()
        # Applied after `_build_ui` constructs `self._plot`, same as the
        # settings dialog's own live-apply handlers below - `_bin_width` and
        # `_y_mode` need no equivalent push, since `_redraw` (called
        # once real data arrives) already reads them fresh every time.
        self._plot.set_log_y(self._log_y)
        self._follow_selection_colors()

        self._gate = HiddenPanelGate(on_shown=self._schedule_redraw)  # no redraw while the dock is hidden
        self._redraw_timer = QTimer(self)
        self._redraw_timer.setSingleShot(True)
        self._redraw_timer.setInterval(_REDRAW_COALESCE_MS)
        self._redraw_timer.timeout.connect(self._redraw)
        # The numbers of a redraw are made on a plain thread (never a QThreadPool: CLAUDE.md), one job at a time;
        # `_counts_ready` brings the result back to the GUI thread.
        self._worker = AnalysisWorker()
        self._in_flight = False  # a job is on the worker and its result not yet delivered
        self._dirty = False  # something changed since the inputs of the job in flight were captured
        self._generation = 0
        self._worker_stopped = False  # set by `_stop_worker` (quit / close): no new job may start after it
        self._counts_ready.connect(self._on_counts_ready)

        self._connect_modules()
        self._update_y_label()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._roi_masks.stop)  # a worker must not outlive the Qt objects it emits into
            app.aboutToQuit.connect(self._selected_masks.stop)
            app.aboutToQuit.connect(self._stop_worker)

    def restore_ui_state(self, store: UiStateStore) -> None:
        """Put the plot's cursor readout toggle back as last left and keep
        saving it (see `panels/ui_state.py`). Called once by the app shell."""
        overlay = self._plot.cursor_overlay()
        overlay.set_enabled(read(store, HISTOGRAM_CURSOR_READOUT) is True)
        overlay.toggled.connect(lambda on: store.set(HISTOGRAM_CURSOR_READOUT.key, bool(on)))
        try:
            saved = json.loads(str(read(store, HISTOGRAM_CURVE_STYLES)))
        except ValueError:
            saved = {}  # a hand-edited settings file: fall back to default styles
        if isinstance(saved, dict):
            self._plot.set_curve_styles(saved)
        self._plot.curve_styles_changed.connect(lambda styles: store.set(HISTOGRAM_CURVE_STYLES.key, json.dumps(styles)))
        self._show_everything = read(store, HISTOGRAM_SHOW_EVERYTHING) is True
        self._plot.set_show_everything(self._show_everything)
        self._schedule_redraw()
        self._plot.show_everything_toggled.connect(lambda on: store.set(HISTOGRAM_SHOW_EVERYTHING.key, bool(on)))

    def _follow_selection_colors(self) -> None:
        """The Selection curve wears the selection's colour on the image (the toolbar's View pop-up changes it); the Lock curve the lock's border."""
        style = self._image_panel.selection_style()
        apply = lambda: self._plot.set_region_colors(style.color(PAST), LOCK_COLOR)  # noqa: E731
        style.changed.connect(apply)
        apply()

    def export_button(self):
        """The plot's export control (figure and data); the app tells it where to save (`PlotExportButton.set_context`)."""
        return self._plot.export_button

    def refresh_theme(self) -> None:
        """A live theme switch (View -> Theme, `app_wiring/theme_menu.py`): the plot's background, curves' readouts and buttons have styles
        set at construction, which the application style sheet does not reach."""
        self._plot.refresh_theme()

    # -- construction ---------------------------------------------------------

    def _build_ui(self) -> None:
        self._plot = HistogramPlot(self)
        self._plot.highlight_dragged.connect(self._on_highlight_dragged)
        self._plot.min_edited.connect(self._on_highlight_min_edited)
        self._plot.max_edited.connect(self._on_highlight_max_edited)
        self._plot.settings_requested.connect(self._show_settings_dialog)
        self._plot.reset_range_requested.connect(self._reset_highlight_range)
        self._plot.y_axis_double_clicked.connect(self._cycle_y_mode)
        self._plot.show_everything_toggled.connect(self._on_show_everything_toggled)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._plot, 1)

    def _connect_modules(self) -> None:
        self._image_panel.image_rendered.connect(self._on_image_rendered)
        self._image_panel.image_cleared.connect(self._on_image_cleared)
        self._highlight_range.range_changed.connect(self._on_highlight_range_changed)
        # Area selection (2026-10-03): the plot narrows to it, but only while the View controls are in front of the person (maintainer's spec: the
        # ribbon's "View" tab was the open one; since 2026-11-22 the View ribbon beside the image is rolled down).
        self._image_panel.area_selection().selection_changed.connect(self._schedule_redraw)
        self._image_panel.view_controls_open_changed.connect(lambda _open: self._schedule_redraw())
        self._image_panel.cursor_value_changed.connect(self._plot.set_value_tick)
        self._roi_toolbox.geometry_changed.connect(self._on_roi_geometry_changed)
        self._roi_masks.ready.connect(self._on_roi_masks_ready)
        self._selected_masks.ready.connect(self._on_roi_masks_ready)
        if self._selection is not None:
            self._selection.roi_selection_changed.connect(lambda _ids: self._schedule_redraw())

    # -- image lifecycle --------------------------------------------------------

    def _on_image_rendered(self, image: np.ndarray, cube_index: int, wavelength_nm: float) -> None:
        self._image = image
        self._frame = (cube_index, wavelength_nm)
        self._schedule_redraw()

    def _on_image_cleared(self) -> None:
        self._image = None
        self._frame = None
        self._last_drawn = None
        self._last_submitted = None
        self._generation += 1  # a result still on its way belongs to the image that is gone
        self._dirty = False
        self._plot.clear()

    # -- redraw -----------------------------------------------------------------

    def set_panel_visible(self, visible: bool) -> None:
        """Connected to the dock's `visibilityChanged`: hidden = no computing or drawing (counting on the worker, drawing on the GUI
        thread, every frame); one catch-up redraw when it is shown again."""
        self._gate.set_visible(visible)

    def _schedule_redraw(self) -> None:
        """Something the plot shows changed. **Update when ready** (2026-12-17, replacing a 100 ms debounce and the
        slideshow's "Calm histogram" option): with the worker free the count starts in this pass of the event loop;
        while it counts, the change is only noted, and the newest state is counted the moment that result arrives
        (`_on_counts_ready`). So the plot follows as fast as it can count and draw, skips the frames it cannot keep
        up with, and never makes the Image panel wait.

        The old debounce restarted on every trigger: while Play sent frames faster than its 100 ms, it never fired, and
        the Histogram stood still until Play stopped (`docs/histogram_update_when_ready_2026-12-17.md`)."""
        if self._gate.defer():
            return
        self._dirty = True
        if self._in_flight:
            return  # counted when the job in flight is delivered
        if not self._redraw_timer.isActive():  # never restarted: a stream of triggers must not hold it off
            self._redraw_timer.start()

    def _redraw(self) -> None:
        if self._gate.defer():  # the timer was already running when the dock was hidden
            return
        with timed(logger, "histogram.redraw"):  # a DEBUG timing: the Log panel's Timings tab lists it
            self._redraw_now()

    def _redraw_now(self) -> None:
        """Start a redraw. The GUI thread only captures what it needs (cheap) and hands the heavy numbers to the
        worker thread (`compute.redraw_counts`); `_on_counts_ready` draws them. Measured 2026-10-14 on a 1.2 MP
        frame: ~26 ms per redraw, of which ~24 ms was this numeric work and ~2-4 ms the plot drawing.

        One job at a time: while one is in flight this only notes the change (`_on_counts_ready` counts the newest state
        when that job is delivered), so the GUI thread never waits for the worker."""
        if self._in_flight:
            self._dirty = True
            return
        self._dirty = False
        if self._image is None or self._frame is None:
            self._plot.clear()
            self._pending_y_refit = False
            self._last_drawn = None
            self._last_submitted = None
            return

        image = self._image
        # Area selection: pixels outside it become NaN, which every count,
        # percentage and normalisation below already drops (same as "no
        # data" pixels) - so the whole plot narrows to the selection with no
        # other change. The highlight range is still seeded from the *whole*
        # frame, so selecting an area never moves the user's range.
        # "Show everything": the frame is not narrowed; the selection and the lock are counted as curves of their own instead.
        region = None if self._show_everything else self._selection_region(image.shape)
        extra_regions = self._extra_regions(image.shape) if self._show_everything else {}
        self._ensure_highlight_range_seeded(lambda: compute.finite_min_max(image))
        ignore_mask = self._resolve_ignore_mask()
        if ignore_mask is not None and ignore_mask.shape != image.shape:
            ignore_mask = None  # a real, if narrow, mismatch case - see _resolve_ignore_mask's caller contract
        job = _RedrawJob(
            self._generation, self._frame, image, region, ignore_mask,
            compute.histogram_edges(self._bin_width), self._bin_width, extra_regions,
            self._roi_masks_for(self._frame, image.shape),
        )
        if self._last_submitted is not None and _same_inputs(job, self._last_submitted):
            # Nothing it reads changed (e.g. a Display-range edit re-rendered the same pixels: the render thread hands
            # back the same array, `ImageRenderer._reuse_if_unchanged`): its counts are drawn or on their way.
            if self._pending_y_refit and self._last_drawn is not None and self._last_drawn[0] is self._last_submitted:
                self._pending_y_refit = False
                self._plot.refit_y()
            return
        self._last_submitted = job
        self._start_job(job)

    def _start_job(self, job: _RedrawJob) -> None:
        if self._worker_stopped:  # the panel is shutting down: a thread started now could emit into a dead widget
            return
        self._worker.join(_JOIN_SECONDS)  # the previous task has already emitted and is just exiting
        self._in_flight = True

        def task() -> None:
            try:
                step = int(self._value_step_of_dataset())  # remembered by the dataset after the first time
            except Exception:  # bins then simply follow the width as set
                logger.exception("Camera value step could not be found")
                step = 1
            started = time.perf_counter()
            try:
                counts = compute.redraw_counts(
                    job.image, job.region, job.ignore_mask, job.edges, job.extra_regions, roi_masks=job.roi_masks
                )
            except Exception:  # a failed redraw leaves the plot as it was
                logger.exception("Histogram computation failed")
                counts = None
            emit_timing(
                logger, "histogram.compute", (time.perf_counter() - started) * 1000.0,
                h=int(job.image.shape[0]), w=int(job.image.shape[1]), selection=job.region is not None,
            )
            self._counts_ready.emit(job, counts, step)

        self._worker.submit(task)

    def _on_counts_ready(self, job: _RedrawJob, counts: "compute.RedrawCounts | None", step: int = 1) -> None:
        """GUI thread: the worker finished `job`. If anything changed meanwhile, the newest state is counted next, started
        first so the worker counts while this result is drawn; then this result is drawn unless the image was cleared
        in the meantime. A camera value step that changes the bin width (a newly loaded 12-bit dataset) drops this result
        and counts again with the rounded width: a curve with the wrong bins is never drawn."""
        self._in_flight = False
        if self._worker_stopped:
            return
        if self._set_value_step(step):
            if self._last_submitted is job:
                self._last_submitted = None
            self._pending_y_refit = True
            self._schedule_redraw()
            return
        drawn = not (counts is None or job.generation != self._generation or self._image is None or self._gate.defer())
        if not drawn and self._last_submitted is job:
            # Not drawn (failed, the image is gone, or hidden meanwhile: one catch-up redraw when shown again), so a
            # redraw with the same inputs must really run.
            self._last_submitted = None
        if self._dirty:
            self._redraw()
        if drawn:
            with timed(logger, "histogram.draw"):
                self._apply_counts(job, counts)

    def _stop_worker(self) -> None:
        """Cancel and wait for the worker (a thread must not emit into a Qt object that is being destroyed).
        After this the panel starts no more jobs (a redraw timer can still fire during shutdown)."""
        self._worker_stopped = True
        self._dirty = False
        self._worker.cancel()
        self._worker.join(_JOIN_SECONDS)

    def _apply_counts(self, job: _RedrawJob, counts: "compute.RedrawCounts") -> None:
        total_pixels, edges = counts.total_pixels, job.edges
        excluded_text = compute.excluded_pixel_text_from_counts(counts.in_domain, total_pixels)
        if job.region is not None:
            selection_text = f"Selection only: {counts.in_domain:,} px".replace(",", " ")
            excluded_text = selection_text if excluded_text is None else f"{selection_text} | {excluded_text}"
        self._plot.set_excluded_text(excluded_text)

        # Normalized mode divides every curve by this one peak (the main
        # plot's), so sub-populations stay comparable to "All pixels".
        reference_peak = compute.peak_count(counts.all_counts)
        all_curve = self._scaled(counts.all_counts, total_pixels, reference_peak)
        self._plot.set_all_pixels(edges, all_curve)
        # Same scale as the All-pixels curve (a share of the whole frame), so a small selection reads small.
        self._plot.set_region_curves(
            edges, {name: self._scaled(c, total_pixels, reference_peak) for name, c in counts.region_counts.items()}
        )

        # `None`: no authored mask for this frame - the curve draws as empty/zero, not "every pixel".
        if counts.ignore_counts is None:
            self._plot.set_ignore_mask(edges, np.zeros(edges.size - 1))
        else:
            self._plot.set_ignore_mask(edges, self._scaled(counts.ignore_counts, total_pixels, reference_peak))

        # The ROI curves, counted by the worker with the rest (`_roi_masks_for`). A curve without counts (no such
        # ROIs, or their masks still being built) draws empty, never the previous frame's curve. The selected-ROI
        # curves are each drawn at their own scale: their tallest bin is set to the All-pixels curve's tallest bin
        # (whatever the Y mode), because their raw counts are far lower than the whole frame's and would otherwise
        # sit flat on the axis.
        empty = np.zeros(edges.size - 1)
        all_curve_peak = compute.peak_count(all_curve)
        roi_counts = counts.roi_counts
        for setter, name in ((self._plot.set_sample, "sample"), (self._plot.set_reference, "reference")):
            curve_counts = roi_counts.get(name)
            setter(edges, empty if curve_counts is None else self._scaled(curve_counts, total_pixels, reference_peak))
        for setter, name in ((self._plot.set_selected_sample, "sel_sample"), (self._plot.set_selected_reference, "sel_reference")):
            curve_counts = roi_counts.get(name)
            setter(edges, empty if curve_counts is None else compute.scaled_to_peak(curve_counts, all_curve_peak))
        self._last_drawn = (job, counts)

        if self._pending_y_refit and job.bin_width == self._bin_width:
            # A bin-size change just redrew the curves with a different
            # number/width of bins - pyqtgraph's own continuous Y auto-range
            # only keeps tracking automatically if nothing has ever disabled
            # it (e.g. the user previously zoomed/panned), so a manual bin
            # change after that point could otherwise leave Y sitting at
            # its old fit against the new curve shape (maintainer's report,
            # 2026-09-30: "when I do autoscale it will [not] fit the plot to
            # area, it is stale"). Doing this here, after the real redraw
            # above, rather than immediately in `_on_settings_bin_width_
            # changed`, is what makes it fit the *new* data - that handler
            # only schedules the redraw, it doesn't perform it.
            # (A result made with the old bin width does not count: the redraw for the new one is behind it.)
            self._pending_y_refit = False
            self._plot.refit_y()

    def _extra_regions(self, image_shape: tuple[int, ...]) -> dict[str, np.ndarray]:
        """The area selection (clipped to the lock) and the lock, each only if there is one: what the "Everything" view adds as curves."""
        area = self._image_panel.area_selection()
        regions = {"selection": area.selected_mask(image_shape), "lock": area.lock_mask(image_shape)}
        return {name: mask for name, mask in regions.items() if mask is not None}

    def _on_show_everything_toggled(self, everything: bool) -> None:
        self._show_everything = bool(everything)
        self._pending_y_refit = True  # the All-pixels curve changes size (selection -> whole frame, or back): fit Y to what comes
        self._schedule_redraw()

    def _selection_region(self, image_shape: tuple[int, ...]) -> np.ndarray | None:
        """The canvas at `image_shape` (the lock if there is one, else the area selection: `AreaSelectionModule.canvas_mask`), or
        `None` when there is none or the View controls are not in front of the person (the View ribbon beside the image is rolled up, 2026-11-22;
        it was "the ribbon's View tab is not the open one"). A lock keeps the histogram on its area while
        selections are made inside it (2026-11-15)."""
        if not self._image_panel.view_controls_open():
            return None
        return self._image_panel.area_selection().canvas_mask(image_shape)

    def _scaled(self, counts: np.ndarray, total_pixels: int, reference_peak: float) -> np.ndarray:
        if self._y_mode == "percent":
            return compute.as_percent(counts, total_pixels)
        if self._y_mode == "normalized":
            return compute.as_normalized(counts, reference_peak)
        return counts

    def _resolve_ignore_mask(self) -> np.ndarray | None:
        assert self._frame is not None
        resolution = self._mask.resolve_mask_source(self._frame)
        if resolution is None:
            return None
        authored_frame, authored_mask, _scope = resolution
        warp_affine = None
        if authored_frame != self._frame:
            warp_affine = self._chromatic.affine_between(authored_frame, self._frame)
        return resolve_external_mask(authored_mask, self._geometry.settings(), warp_affine)

    def _roi_masks_for(self, frame: tuple[int, float], image_shape: tuple[int, ...]) -> dict[str, np.ndarray | None]:
        """The masks of the ROI curves for a job, by curve name: `None` where there are no such ROIs, or where the
        union is still being built in the background (`_on_roi_masks_ready` then asks for a redraw).

        ROI positions are authored in processed/cropped space and rasterize to exactly `image.shape` by construction
        (each mask is built at that shape), so this can never index-mismatch the way `ignore_mask` could. It can still
        be transiently *misaligned* with what's on screen while a preview tool (Crop/Rotate) shows the uncropped frame -
        the same "processed-space coordinates over an uncropped image" case `ImagePanel._draw_overlays` hides its own
        ROI overlay for. Left as a known, narrow, transient cosmetic gap rather than adding an `ActiveToolModule`
        dependency to suppress it exactly - revisit if it turns out to matter in practice."""
        _key, masks = self._request_roi_masks(frame, image_shape)
        _selected_key, selected = self._request_selected_masks(frame, image_shape)
        sample, reference = masks if masks is not None else (None, None)
        selected_sample, selected_reference = selected if selected is not None else (None, None)
        return {"sample": sample, "reference": reference, "sel_sample": selected_sample, "sel_reference": selected_reference}

    def _request_roi_masks(
        self, frame: tuple[int, float], image_shape: tuple[int, ...]
    ) -> tuple[object, tuple[np.ndarray | None, np.ndarray | None] | None]:
        """``(key, masks)``: `masks` is the (sample, reference) pair, ``(None, None)``
        when there are no ROIs, or `None` while a large union is still being built.
        `frame` is the one the drawn image belongs to (not necessarily the current one)."""
        rois = self._roi_toolbox.rois_at(frame[0])
        if not rois:
            return None, (None, None)
        affine = self._chromatic.affine_for(frame)
        detection = self._roi_toolbox.detection_settings()
        return self._roi_masks.request(
            rois,
            image_shape[:2],
            affine,
            detection.default_border(),
        )

    def _request_selected_masks(
        self, frame: tuple[int, float], image_shape: tuple[int, ...]
    ) -> tuple[object, tuple[np.ndarray | None, np.ndarray | None] | None]:
        """Like `_request_roi_masks`, but for only the ROIs selected in the ROI table."""
        if self._selection is None:
            return None, (None, None)
        selected = self._selection.selected_roi_ids()
        rois = [roi for roi in self._roi_toolbox.rois_at(frame[0]) if roi.area_roi_id in selected]
        if not rois:
            return None, (None, None)
        detection = self._roi_toolbox.detection_settings()
        return self._selected_masks.request(
            rois,
            image_shape[:2],
            self._chromatic.affine_for(frame),
            detection.default_border(),
            variant=frozenset(roi.area_roi_id for roi in rois),
        )

    def _on_roi_geometry_changed(self, _change: object) -> None:
        self._roi_masks.invalidate()
        self._selected_masks.invalidate()
        # Redraw on our own (2026-10-21): the ROI curves used to come back because a ROI edit re-rendered the
        # image and `_on_image_rendered` redrew this panel. The Image panel now redraws only its overlay when the
        # pixels cannot have changed, so nothing else would ask for these curves again. The plane counts are
        # recomputed with them - wasted work in principle, but it happens on this panel's worker thread, not the
        # GUI thread, and it keeps one redraw path instead of two.
        self._schedule_redraw()

    def _on_roi_masks_ready(self, _key: object) -> None:
        """A background union (all ROIs, or the selected ones) finished: redraw, so the worker counts the ROI curves
        with the frame. The masks are cached now, so that redraw finds them at once. Only the most recently wanted
        union announces itself (`RoiMaskProvider.ready`), so this does not loop."""
        self._schedule_redraw()

    def closeEvent(self, event) -> None:
        self._roi_masks.stop()
        self._selected_masks.stop()
        self._stop_worker()
        super().closeEvent(event)

    # -- axis controls ------------------------------------------------------

    def _update_y_label(self) -> None:
        self._plot.set_y_label(self._Y_LABELS[self._y_mode])

    # -- highlight range ----------------------------------------------------

    def _ensure_highlight_range_seeded(self, finite_range: "Callable[[], tuple[float, float] | None]") -> None:
        """Seeds the Highlight range to the current frame's own [min, max]
        the first time real data arrives, since the region is hidden (and
        therefore undraggable) until a range exists. Never overwrites an
        existing range; `HighlightRangeModule.clear_range` (wired to
        `dataset_cleared` in `app_rewrite.py`) resets it so the next dataset
        gets its own fresh seed. `finite_range` is a function returning the
        whole frame's finite (min, max), or `None` without finite pixels:
        called only when a seed is actually needed (once per dataset), not on
        every redraw."""
        if self._highlight_range.current_range() is not None:
            return
        bounds = finite_range()
        if bounds is None:
            return
        self._highlight_range.set_range(*bounds)

    def _reset_highlight_range(self) -> None:
        """Icon-row button: the range goes back to the whole frame's own
        [min, max], the same values the first-time seed uses (area selection
        ignored on purpose). One click on the GUI thread, like the seed."""
        if self._image is None:
            return
        bounds = compute.finite_min_max(self._image)
        if bounds is None:
            return
        self._highlight_range.set_range(*bounds)

    def _on_highlight_dragged(self, lo: float, hi: float) -> None:
        self._highlight_range.set_range(lo, hi)

    def _on_highlight_min_edited(self, value: float) -> None:
        self._push_highlight_bound(is_min=True, value=value)

    def _on_highlight_max_edited(self, value: float) -> None:
        self._push_highlight_bound(is_min=False, value=value)

    def _push_highlight_bound(self, *, is_min: bool, value: float) -> None:
        """Push the *other* bound forward if the edited one would cross it,
        rather than calling `HighlightRangeModule.set_range` with a crossed
        pair and relying on its swap-safety - that swap is meant for a
        caller that always passes a coherent (min, max) together (a region
        drag, the wand), not for two independently-edited fields: silently
        swapping here would snap the field the user did *not* touch to a
        value they never entered. Reads the module's own current state for
        "the other bound" rather than a local widget copy - this panel
        keeps none."""
        current = self._highlight_range.current_range()
        lo, hi = current if current is not None else (compute.DEFAULT_INTENSITY_MIN, compute.DEFAULT_INTENSITY_MAX)
        if is_min:
            self._highlight_range.set_range(value, max(hi, value))
        else:
            self._highlight_range.set_range(min(lo, value), value)

    def _on_highlight_range_changed(self, range_: tuple[float, float] | None) -> None:
        self._plot.set_highlight_range(range_)

    # -- settings dialog ------------------------------------------------------

    def _show_settings_dialog(self) -> None:
        if self._settings_dialog is None:
            dialog = HistogramPlotSettingsDialog(
                y_mode=self._y_mode,
                log_y=self._log_y,
                bin_width=int(self._bin_width),
                value_step=self._value_step,
                parent=self,
            )
            dialog.axis_mode_combo.currentIndexChanged.connect(self._on_settings_axis_mode_changed)
            dialog.scale_combo.currentIndexChanged.connect(self._on_settings_scale_changed)
            dialog.bin_spin.valueChanged.connect(self._on_settings_bin_width_changed)
            self._settings_dialog = dialog
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    def _cycle_y_mode(self) -> None:
        """Double-clicking the Y axis (`plot.py`'s `y_axis_double_clicked`)
        steps to the next entry in `Y_MODES`, wrapping around - maintainer's
        spec, 2026-09-30: "can y axis be switchable also by double clicking
        on it." Goes through the same `_apply_y_mode` the settings dialog's
        combo uses, and keeps that combo's own selection in sync if it
        happens to be open at the time, so the two controls can never show
        a different mode from each other."""
        next_index = (Y_MODES.index(self._y_mode) + 1) % len(Y_MODES)
        if self._settings_dialog is not None:
            self._settings_dialog.axis_mode_combo.setCurrentIndex(next_index)  # triggers _on_settings_axis_mode_changed
        else:
            self._apply_y_mode(Y_MODES[next_index])
            self._emit_display_settings_changed()

    def _on_settings_axis_mode_changed(self, index: int) -> None:
        self._apply_y_mode(Y_MODES[index])
        self._emit_display_settings_changed()

    def _apply_y_mode(self, mode: str) -> None:
        self._y_mode = mode
        self._update_y_label()
        # The refit has to see the redrawn curves (the Y scale changes with the mode): `_apply_counts` refits.
        self._pending_y_refit = True
        if self._image is None:  # nothing will be drawn, so fit the empty axes now
            self._pending_y_refit = False
            self._plot.refit_y()
            return
        last = self._last_drawn
        if last is not None and last[0].generation == self._generation and not self._gate.defer():
            # Only the scaling changes, not the counts: draw the last counts again in the new units, at once
            # (2026-12-16; it used to count the whole frame again). A redraw still on its way draws in the new mode too.
            with timed(logger, "histogram.draw"):
                self._apply_counts(*last)
            return
        self._redraw()  # nothing drawn yet (or hidden: the gate keeps one catch-up redraw)

    def _on_settings_scale_changed(self, index: int) -> None:
        self._log_y = index == 1
        self._plot.set_log_y(self._log_y)
        self._emit_display_settings_changed()

    def _on_settings_bin_width_changed(self, value: int) -> None:
        # Coalesced, not immediate: a `QSpinBox` fires `valueChanged` on
        # every step of holding its arrow button or scrolling the mouse
        # wheel over it, same as any other redraw trigger this panel
        # already coalesces through `_schedule_redraw`. `_pending_y_refit`
        # rides along with that same redraw - see `_redraw`'s comment for
        # why the refit has to wait for the redraw it's attached to, rather
        # than happening here immediately (which would just fit Y to the
        # *old* bins, one redraw too early).
        snapped = compute.snap_bin_width(value, self._value_step)
        if snapped != value and self._settings_dialog is not None:
            self._settings_dialog.bin_spin.setValue(int(snapped))  # comes back here with a multiple of the camera step
            return
        self._bin_width = float(snapped)
        self._pending_y_refit = True
        self._schedule_redraw()
        self._emit_display_settings_changed()

    def _set_value_step(self, step: int) -> bool:
        """Follow the loaded dataset's camera value step. True when that changed the bin width (it is then rounded to the
        nearest multiple of the step, at least one step, shown in the settings dialog and saved like a width the user set)."""
        step = max(int(step), 1)
        if step == self._value_step:
            return False
        self._value_step = step
        dialog = self._settings_dialog
        if dialog is not None:
            with QSignalBlocker(dialog.bin_spin):
                dialog.set_value_step(step)
        snapped = compute.snap_bin_width(self._bin_width, step)
        if snapped == self._bin_width:
            return False
        self._bin_width = snapped
        if dialog is not None:
            with QSignalBlocker(dialog.bin_spin):
                dialog.bin_spin.setValue(int(snapped))
        self._emit_display_settings_changed()
        return True

    def _emit_display_settings_changed(self) -> None:
        self.display_settings_changed.emit(
            self._y_mode, self._log_y, int(self._bin_width)
        )
