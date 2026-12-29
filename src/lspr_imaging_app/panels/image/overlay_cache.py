"""One cached picture of the whole ROI overlay per overlay *state* (testing10 analysis).

**The problem.** While the slideshow plays, the image under the overlay changes every frame, so Qt repaints every overlay
item every frame: circles, rings, labels, group labels. Measured on the maintainer's data (160 ROIs): +26 ms of the
view's paint, i.e. ~25 ms of every ~65 ms cycle, plus 5-8 ms to re-draw the geometry when chromatic correction moves the
ROIs. But the overlay itself rarely changes: it depends on the wavelength (the chromatic shift) and not on the cube, so
the same 27 overlay states repeat for every cube.

**The mechanism.** The overlay items are children of two empty *layer* items (one in data coordinates, one in screen
coordinates; the label items live in screen space). A pass-through `QGraphicsEffect` on each layer renders the layer, with
its children, into a pixmap the first time a state is shown and keeps it; afterwards a repaint is one blit per layer.
`OverlayLayers.begin(epoch, state)` tells the caller whether a picture for this state already exists, so it can skip
re-drawing the items altogether.

**What is a state, what invalidates.** `state` = what changes from frame to frame (cube if ROIs have a timeline, the
chromatic affine). `epoch` = everything else that changes how the overlay looks (ROI revision, selection, style, labels,
group-label settings, line width, detection ring sizes): when it changes, every cached picture is dropped. The view
(zoom / pan / widget size / pixel ratio) is part of the key inside the effect, read live, so a pan or resize can never show a
picture made for another view. A picture is only kept once the epoch has been stable for a frame (a drag that changes it
at every step caches nothing), or, at rest, once a forced re-draw has held for `SETTLE_MS` (`settle_later`; otherwise every repaint at rest
after a ROI click or edit painted the whole overlay again). While the view moves every step paints the items directly; `on_view_motion` tells the
overlay when that starts and ends, so it can draw lighter meanwhile (the ROI outlines 1 px: `RoiOverlay._on_view_motion`).

**Memory policy.** A byte budget (default 256 MB; 0 switches the cache off). Chosen in Edit -> Preferences ("ROI overlay cache",
saved with the other UI state); ``LSPR_OVERLAY_CACHE_MB`` overrides the saved value at start-up (for comparing runs). Pictures are
**admitted until the budget is full and never evicted**: playback visits the states in a cycle, and a least-recently-used
cache smaller than the cycle gets *no* hits at all (measured: 11 of 27 pictures with LRU = 0 hits and slower than no
cache). A full budget therefore gives a partial hit rate, not a loss.

**Not pixel-identical to direct painting**: anti-aliased edges are blended into a transparent layer first and composited
afterwards (`tests/integration/test_lspri_rewrite_overlay_layer_cache.py` measures the difference). Cached pictures sit on
the device pixel grid like any Qt item cache. Measured with the app theme and real fonts: circles, rings and the
ROI labels come out identical (0/255); the **group label text** has about 23 % less ink (looks lighter) and sits about 1 px
to the left and 0.6 px higher. Accepted by the maintainer as cosmetic (for Play, and at rest, where
`settle_later` caches too: "the faster way"). Why: text drawn into the transparent layer cannot be blended against the picture
under it, so its anti-aliased edges come out weaker. If it ever matters: draw the group labels outside
the cached layer (they then repaint every frame, which gives back part of the saving above).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Hashable, Iterator, Mapping
from contextlib import contextmanager

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QImage, QPainter, QPixmap, QTransform
from PyQt6.QtWidgets import QGraphicsEffect, QGraphicsItem

logger = logging.getLogger(__name__)

ENV_BUDGET_MB = "LSPR_OVERLAY_CACHE_MB"
DEFAULT_BUDGET_MB = 256
BUDGET_CHOICES_MB = (0, 128, 256, 512, 1024)  # the Preferences dialog's choices
USELESS_AFTER_MISSES = 60  # this many misses in a row without one hit: the states do not repeat, stop making pictures
SETTLE_MS = 250
"""After a forced re-draw (a ROI click or edit, a style change), the overlay is cached again once it has held this long (`settle_later`).
Long enough that a drag, which re-draws at every mouse step, never makes a picture; short enough to be on before the next look."""
_LAYER_SCREEN_Z = 900.0  # the label items' own z values (900, 901) are relative to their parent: same stacking as before


def environment_budget_mb(environ: Mapping[str, str] | None = None) -> float | None:
    """``LSPR_OVERLAY_CACHE_MB`` as a number of megabytes (>= 0), or None if it is not set (or not a number: reported)."""
    environ = os.environ if environ is None else environ
    raw = environ.get(ENV_BUDGET_MB, "").strip()
    if not raw:
        return None
    try:
        megabytes = float(raw)
    except ValueError:
        megabytes = -1.0
    if megabytes >= 0.0 and megabytes == megabytes and megabytes != float("inf"):
        return megabytes
    logger.warning("%s=%r is not a number of megabytes (>= 0): ignored", ENV_BUDGET_MB, raw)
    return None


def budget_bytes_from_environment(environ: Mapping[str, str] | None = None) -> int:
    """The cache budget in bytes: ``LSPR_OVERLAY_CACHE_MB`` if it is a number >= 0, else the default. 0 = cache off."""
    megabytes = environment_budget_mb(environ)
    return int((DEFAULT_BUDGET_MB if megabytes is None else megabytes) * 1024 * 1024)


class _Budget:
    def __init__(self, limit_bytes: int) -> None:
        self.limit = int(limit_bytes)
        self.used = 0

    def fits(self, size: int) -> bool:
        return self.used + size <= self.limit


class _Layer(pg.GraphicsObject):
    """An item that only holds the overlay items of one coordinate space; it paints nothing itself.

    Its bounding rectangle is the visible view (in its own coordinates), and it clips its children to it: the effect then
    needs only that cheap rectangle (testing12 profile: walking the children's bounding rectangles at every call was 8.7 %
    of the GUI thread) and the pictures are exactly view-sized."""

    def __init__(self, view_box: pg.ViewBox, *, screen_space: bool) -> None:
        super().__init__()
        self._vb = view_box
        self._screen_space = screen_space
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemClipsChildrenToShape, True)

    def boundingRect(self) -> QRectF:
        # Screen space: the whole view box (the label items paint anywhere in it). Data space: the visible part of the data.
        return QRectF(self._vb.boundingRect()) if self._screen_space else QRectF(self._vb.viewRect())

    def viewTransformChanged(self) -> None:
        self.prepareGeometryChange()  # the visible rectangle moved with the view
        super().viewTransformChanged()

    def paint(self, *_args: object) -> None:
        return None


TILE_PX = 32  # the cached picture is drawn as the tiles of this many device pixels that hold anything (`_Entry.tile`)
WHOLE_ABOVE = 0.6  # more than this share of tiles in use: one plain draw is cheaper than the pieces


class _Entry:
    """One cached picture. Drawn in device pixels (world scale 1 / pixel ratio, a ratio-1 picture), which is pixel-identical to
    `drawPixmap(offset, picture)` (checked by `tests/integration/test_lspri_play_paint_savings.py`).

    **Only the tiles that hold anything are drawn** (`tile()` on the first hit): the overlay is the size of the view but
    ROI outlines cover a small part of it, and blending the whole picture over the image was ~5 ms of every Play frame at 4K
    (`docs/play_diagnosis_2026-11-11.md` section 10). `QPainter.drawPixmapFragments` draws all of them in one call; runs of
    neighbouring tiles in a row are one piece. A fully transparent tile changes nothing under it, so skipping it is exact."""

    __slots__ = ("picture", "origin", "ratio", "size", "fragments", "tiled")

    def __init__(self, pixmap: QPixmap, offset: QPoint, size: int) -> None:
        self.ratio = float(pixmap.devicePixelRatio()) or 1.0
        self.picture = pixmap
        self.origin = QPointF(offset.x() * self.ratio, offset.y() * self.ratio)  # where it goes, in device pixels
        self.size = size
        self.fragments: list | None = None  # None: draw the whole picture
        self.tiled = False

    def tile(self) -> None:
        """Find the tiles in use once and keep the picture at ratio 1 (the device-pixel form both draws use)."""
        self.tiled = True
        image = self.picture.toImage()
        if image.format() != QImage.Format.Format_ARGB32_Premultiplied:
            image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(1.0)
        width, height = image.width(), image.height()
        if width < 1 or height < 1:
            return
        bits = image.constBits()
        bits.setsize(image.sizeInBytes())
        rows = np.frombuffer(bits, np.uint8).reshape(height, image.bytesPerLine())
        alpha = rows[:, 3 : 4 * width : 4]  # premultiplied ARGB32 in memory: B, G, R, A
        tiles_y, tiles_x = -(-height // TILE_PX), -(-width // TILE_PX)
        padded = np.zeros((tiles_y * TILE_PX, tiles_x * TILE_PX), np.uint8)
        padded[:height, :width] = alpha
        used = padded.reshape(tiles_y, TILE_PX, tiles_x, TILE_PX).max(axis=(1, 3)) > 0
        flat = QPixmap.fromImage(image)
        self.picture = flat
        if used.mean() > WHOLE_ABOVE:
            return
        fragments = []
        ox, oy = self.origin.x(), self.origin.y()
        for ty in range(tiles_y):
            row = used[ty]
            tx = 0
            while tx < tiles_x:
                if not row[tx]:
                    tx += 1
                    continue
                start = tx
                while tx < tiles_x and row[tx]:
                    tx += 1
                sx, sy = start * TILE_PX, ty * TILE_PX
                sw, sh = min(tx * TILE_PX, width) - sx, min(TILE_PX, height - sy)
                fragments.append(QPainter.PixmapFragment.create(QPointF(ox + sx + sw / 2, oy + sy + sh / 2), QRectF(sx, sy, sw, sh)))
        self.fragments = fragments

    def draw(self, painter) -> None:
        painter.save()
        painter.setWorldTransform(QTransform())  # the picture is in device coordinates
        if not self.tiled:
            painter.drawPixmap(self.origin / self.ratio, self.picture)
        else:
            painter.scale(1.0 / self.ratio, 1.0 / self.ratio)
            if self.fragments is None:
                painter.drawPixmap(self.origin, self.picture)
            elif self.fragments:
                painter.drawPixmapFragments(self.fragments, self.picture)
        painter.restore()


class LayerCacheEffect(QGraphicsEffect):
    """Pass-through effect that keeps one device-coordinate picture of its item (and children) per `state`."""

    def __init__(
        self, view_box: pg.ViewBox, budget: _Budget, items_current: Callable[[], bool], view_moving: Callable[[], bool] = lambda: False
    ) -> None:
        super().__init__()
        self._vb = view_box
        self._budget = budget
        self._items_current = items_current  # do the layer's items hold the overlay of `state` right now?
        self._view_moving = view_moving  # is the view being panned / zoomed right now? (a picture kept then is for one step only)
        self.state: Hashable | None = None  # which overlay state the next paint shows (None: just pass through)
        self.admit = False  # may a picture that is not cached yet be kept?
        self._entries: dict[Hashable, _Entry] = {}
        self._entries_view: Hashable | None = None
        self._full = False  # the budget could not take another picture: later misses are painted directly, not rendered first

    # -- the view the pictures are valid for -------------------------------------------------------

    def _view_key(self) -> Hashable:
        view_range = self._vb.viewRange()
        widget = self._vb.getViewWidget()
        ratio = widget.devicePixelRatioF() if widget is not None else 1.0
        return (
            tuple(round(float(value), 4) for axis in view_range for value in axis),
            round(self._vb.width()), round(self._vb.height()), round(float(ratio), 3),
        )

    def _forget_other_views(self) -> None:
        view = self._view_key()
        if view != self._entries_view:
            self.clear()
            self._entries_view = view

    # -- cache ---------------------------------------------------------------------------------------

    def has(self, state: Hashable) -> bool:
        self._forget_other_views()
        return state in self._entries

    @property
    def count(self) -> int:
        return len(self._entries)

    def clear(self) -> None:
        for entry in self._entries.values():
            self._budget.used -= entry.size
        self._entries.clear()
        self._full = False

    def draw(self, painter) -> None:
        state = self.state
        if state is None:
            self.drawSource(painter)
            return
        self._forget_other_views()
        entry = self._entries.get(state)
        if entry is None:
            # A picture is made from the items as they are, so it may only be kept when they hold THIS state (after a
            # cache hit they still hold the previous one, e.g. when a zoom repaints before the panel refreshed them).
            if not self.admit or self._full or not self._items_current() or self._view_moving():
                self.drawSource(painter)  # not kept: paint as if there were no effect
                return
            pixmap, offset = self.sourcePixmap(Qt.CoordinateSystem.DeviceCoordinates)
            size = pixmap.width() * pixmap.height() * 4
            entry = _Entry(pixmap, offset, size)
            if self._budget.fits(size):
                self._entries[state] = entry
                self._budget.used += size
            else:
                self._full = True  # this one is only blitted; from now on misses skip the offscreen render
        elif not entry.tiled:
            entry.tile()  # on the first hit: a picture shown once only is not worth looking at
        entry.draw(painter)


class OverlayLayers:
    """The two layers (data space, screen space), their effects and the hit / miss bookkeeping."""

    def __init__(self, plot: pg.PlotItem, *, budget_bytes: int | None = None) -> None:
        view_box = plot.vb
        limit = budget_bytes_from_environment() if budget_bytes is None else int(budget_bytes)
        self._budget = _Budget(limit)
        self.enabled = limit > 0
        self.data = _Layer(view_box, screen_space=False)
        self.data.setParentItem(view_box.childGroup)  # next to the image items, as the overlay items used to be
        self.screen = _Layer(view_box, screen_space=True)
        self.screen.setParentItem(view_box)
        self.screen.setZValue(_LAYER_SCREEN_Z)
        self._effects = (
            LayerCacheEffect(view_box, self._budget, self.items_current, lambda: self._view_moving),
            LayerCacheEffect(view_box, self._budget, self.items_current, lambda: self._view_moving),
        )
        self.data.setGraphicsEffect(self._effects[0])
        self.screen.setGraphicsEffect(self._effects[1])
        for effect in self._effects:
            effect.setEnabled(False)  # until `begin` says a state is being shown
        self._epoch: Hashable | None = None
        self._stable = 0
        self.hits = 0
        self.misses = 0
        self._epoch_hits = 0  # since the epoch last changed
        self._epoch_misses = 0
        self._paused = False  # the states of this epoch do not repeat: no pictures are made until the epoch changes
        self.items_state: Hashable | None = None  # the state the items were last drawn for (None: unknown)
        self._shown_state: Hashable | None = None  # the state `begin` announced
        self._refresher: Callable[[], None] | None = None
        # `settle_later`: the (epoch, state) the items were just forcibly drawn for, cached once it has held for `SETTLE_MS`.
        self._settle_pending: tuple[Hashable, Hashable] | None = None
        # Both timers are children of the data layer: Qt stops and deletes them with it (a parentless one fired after the panel was
        # gone, at close or in a test, and touched deleted effects).
        self._settle_timer = QTimer(self.data)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.setInterval(SETTLE_MS)
        self._settle_timer.timeout.connect(self._settle)
        # While the view moves (pan, zoom, resize) no picture is kept: each would be for one step only (`_on_view_changed`).
        self._view_moving = False
        # Told when the view starts / stops moving, for drawing lighter meanwhile (`on_view_motion`); never inside `drawn_plainly` (a figure export).
        self._motion_listeners: list[Callable[[bool], None]] = []
        self._motion_told = False  # what the listeners were last told
        self._plain_depth = 0  # how many `drawn_plainly` scopes are open
        self._view_timer = QTimer(self.data)
        self._view_timer.setSingleShot(True)
        self._view_timer.setInterval(SETTLE_MS)
        self._view_timer.timeout.connect(self._view_settled)
        view_box.sigRangeChanged.connect(self._on_view_changed)

    # -- parenting -----------------------------------------------------------------------------

    def adopt_data(self, item: QGraphicsItem) -> None:
        """Make `item` (in data coordinates) a child of the data layer, after the items adopted before it."""
        item.setParentItem(self.data)

    def adopt_screen(self, item: QGraphicsItem) -> None:
        item.setParentItem(self.screen)

    # -- size ---------------------------------------------------------------------------------------

    @property
    def budget_megabytes(self) -> float:
        return self._budget.limit / (1024 * 1024)

    def set_budget_bytes(self, limit_bytes: int) -> None:
        """Change the memory budget at run time (Edit -> Preferences). 0 switches the cache off; a budget below what is
        already used drops the pictures. The caller re-draws the overlay items afterwards (they may be out of date
        relative to what the dropped pictures showed)."""
        self._budget.limit = max(int(limit_bytes), 0)
        self.enabled = self._budget.limit > 0
        if not self.enabled:
            self.invalidate()
        elif self._budget.used > self._budget.limit:
            self.clear()

    def status_text(self) -> str:
        """One line for the Preferences dialog: what the cache holds right now."""
        if not self.enabled:
            return "Off: the overlay is painted directly"
        if self._paused:
            return "Paused: the overlay never repeated between frames (nothing worth keeping)"
        if self.cached_states == 0:
            return f"On (up to {self.budget_megabytes:.0f} MB): nothing cached yet"
        return f"{self.cached_states} wavelengths cached: {self.cached_megabytes:.0f} of {self.budget_megabytes:.0f} MB"

    # -- what the items hold -----------------------------------------------------------------------

    def mark_drawn(self, state: Hashable) -> None:
        """The caller has just drawn the items for `state`."""
        self.items_state = state

    def items_current(self) -> bool:
        return self._shown_state is not None and self.items_state == self._shown_state

    def set_refresher(self, refresher: Callable[[], None] | None) -> None:
        """`refresher()` must draw the items for the state being shown now and call `mark_drawn`. It is called when the
        view changes (zoom, pan, resize) while the items still hold an earlier state: a skipped re-draw after a cache hit
        must not show up as a wrong overlay in the repaint that follows."""
        self._refresher = refresher

    def _on_view_changed(self, *_args: object) -> None:
        if self.enabled and self._refresher is not None and self._shown_state is not None and not self.items_current():
            self._refresher()
        # The pictures are keyed by the exact view, so one made during a pan or zoom is only good for that one step: making it cost an
        # offscreen render of both layers per step (1000 ROIs, 4K: pan step 99 -> 124 ms; audit finding 4). Paint directly
        # until the view has held for `SETTLE_MS`; the next paint after that makes the picture.
        self._view_moving = True
        self._view_timer.start()
        self._tell_motion()

    def _view_settled(self) -> None:
        self._view_moving = False
        self._tell_motion()  # before the next paint, which then makes the picture from the items as they look at rest

    @property
    def view_moving(self) -> bool:
        return self._view_moving

    def on_view_motion(self, listener: Callable[[bool], None]) -> None:
        """`listener(True)` when the view starts moving (pan, zoom, resize), `listener(False)` once it has held for `SETTLE_MS`. Meanwhile every step paints
        the items directly (no picture), so a listener may make them cheaper to paint, provided the look at rest is unchanged: no picture is ever made
        while the listeners have been told True. Inside `drawn_plainly` (a figure export) they are told False, whatever the view does."""
        self._motion_listeners.append(listener)

    @property
    def lighter_for_motion(self) -> bool:
        """What the motion listeners were last told: the items may be drawn lighter now."""
        return self._motion_told

    def _tell_motion(self) -> None:
        moving = self._view_moving and self._plain_depth == 0
        if moving != self._motion_told:
            self._motion_told = moving
            for listener in self._motion_listeners:
                listener(moving)

    # -- per frame -------------------------------------------------------------------------------

    def begin(self, epoch: Hashable, state: Hashable) -> bool:
        """Announce the overlay state about to be shown. True: pictures for it exist, the items need not be re-drawn.
        False: the caller re-draws them; the pictures are made (and kept, if the epoch is stable) at the next paint."""
        self._cancel_settle()  # a frame step announces its own state
        if not self.enabled:
            return False
        self._shown_state = state
        if epoch != self._epoch:
            self.clear()
            self._epoch = epoch
            self._stable = 0
            self._epoch_hits = self._epoch_misses = 0
            self._paused = False
        else:
            self._stable += 1
        if self._paused:
            for effect in self._effects:
                effect.state = None
                effect.setEnabled(False)
            self.misses += 1
            return False
        for effect in self._effects:
            effect.state = state
            effect.admit = self._stable >= 1
            effect.setEnabled(True)
        hit = all(effect.has(state) for effect in self._effects)
        if hit:
            self.hits += 1
            self._epoch_hits += 1
        else:
            self.misses += 1
            self._epoch_misses += 1
            if self._epoch_hits == 0 and self._epoch_misses >= USELESS_AFTER_MISSES:
                # Many frames and not one repeated: pictures that are never used again only cost memory and a render each.
                self._paused = True
                self.clear()
        return hit

    def repeat(self, epoch: Hashable, state: Hashable) -> None:
        """The caller shows the same overlay as at its last frame and skipped `begin` (Play through cubes at one wavelength: the
        overlay never changes). Without this the picture was never kept: `begin` ran once, before the epoch had held for a frame,
        so all 160 ROIs and their labels were painted again at every frame (~25 % of the GUI thread, py-spy).
        A repeat of the announced state says the epoch held: the picture may be kept now. A state the cache was not told about
        (after `invalidate`, i.e. a forced redraw) is announced first, and is kept from the repeat after."""
        if not self.enabled or self._paused:
            return
        if epoch != self._epoch or state != self._shown_state:
            self.begin(epoch, state)
            return
        for effect in self._effects:
            effect.admit = True

    def clear(self) -> None:
        for effect in self._effects:
            effect.clear()

    @property
    def paused(self) -> bool:
        return self._paused

    def settle_later(self, epoch: Hashable, state: Hashable) -> None:
        """The caller has just forcibly re-drawn the items for (`epoch`, `state`) after an `invalidate` (a ROI click or edit, a style change).
        If nothing else changes the overlay for `SETTLE_MS`, cache it again: without this the cache stayed off until two frame steps, so at
        rest every repaint (marching ants, cursor readout, brush ring) painted every circle, ring and label again (1000 ROIs: 54 ms instead of
        4 ms per repaint, `docs/image_panel_perf_audit_2026-12-16.md` finding 1). Another forced re-draw restarts the wait; `invalidate`
        and `begin` cancel it."""
        if not self.enabled:
            return
        self._settle_pending = (epoch, state)
        self._settle_timer.start()

    def _cancel_settle(self) -> None:
        self._settle_pending = None
        self._settle_timer.stop()

    def _settle(self) -> None:
        pending, self._settle_pending = self._settle_pending, None
        # Only if the items still hold that state and no frame step has announced one since (both would have cancelled the wait;
        # checked again because a picture made from items that hold something else would show the wrong overlay).
        if pending is None or not self.enabled or self._epoch is not None or self.items_state != pending[1]:
            return
        epoch, state = pending
        self.begin(epoch, state)  # announces the state; the effects are switched on (which repaints the view)
        if self._paused:
            return
        self._stable = max(self._stable, 1)
        for effect in self._effects:
            effect.admit = True  # the overlay has held: the next paint makes the picture and keeps it

    @property
    def settle_pending(self) -> bool:
        return self._settle_pending is not None

    @contextmanager
    def drawn_plainly(self) -> Iterator[None]:
        """For a figure export: inside the ``with`` the overlay is painted from its items, never from a kept picture. A kept picture
        is in the device pixels of the screen view (``_Entry.draw`` resets the transform), so an export at another size would place it wrongly and an
        SVG would hold it as a bitmap. The items are first brought up to the state on screen (after a cache hit they may hold an earlier one), and drawn
        as at rest even while the view moves (`on_view_motion`: an export that resizes the view would otherwise get the lighter look). The
        effects are switched back on as they were, and nothing in the cache changes."""
        if self.enabled and self._shown_state is not None and not self.items_current() and self._refresher is not None:
            self._refresher()
        self._plain_depth += 1
        self._tell_motion()
        was_on = [effect.isEnabled() for effect in self._effects]
        for effect in self._effects:
            effect.setEnabled(False)
        try:
            yield
        finally:
            for effect, on in zip(self._effects, was_on, strict=True):
                effect.setEnabled(on)
            self._plain_depth -= 1
            self._tell_motion()

    def forget_pictures(self) -> None:
        """An item changed how it looks in place, for the same state (the labels' place or size, labels muted by the Reorder preview): drop the
        pictures, keep caching. The next paint makes a new picture from the items as they are now."""
        self.clear()

    def invalidate(self) -> None:
        """The overlay is being changed or hidden by something other than a frame step: drop everything and paint plainly
        until the next `begin` (or until a forced re-draw has settled: `settle_later`)."""
        self._cancel_settle()
        self._epoch = None
        self._stable = 0
        self._shown_state = None
        self.items_state = None
        self.clear()
        for effect in self._effects:
            effect.state = None
            effect.setEnabled(False)

    # -- diagnostics -----------------------------------------------------------------------------

    @property
    def cached_states(self) -> int:
        return max(effect.count for effect in self._effects)

    @property
    def cached_megabytes(self) -> float:
        return self._budget.used / (1024 * 1024)
