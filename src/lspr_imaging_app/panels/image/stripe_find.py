"""Stripes (2026-12-18): a 2D array of sample and reference rectangles on a striped sample, found from the image, with a live preview on the canvas.

Screen purpose: the ROIs tab's "Array" section has a third button, **Stripes**. It opens a pop-out (`StripePanel`, a child widget of the Image panel just under the
button, like Array and Find*). The image decides where the stripes and gaps are; the user sets the columns (width, gap), the height rule, which gaps are the
reference ROIs and the numbering. The canvas shows what would be made (blue = sample ROIs, the reference ROI colour = reference ROIs, grey = bands left out).
Apply makes everything (`RoiToolbox.place_stripe_array`, one undo step); Cancel or the button again closes it and makes nothing.

Region: the area selection's bounding box, if there is one (brought to the reference frame ROIs are stored in), else the whole image.

Design: `docs/stripe_roi_pattern_design_2026-12-18.md`. This file wires the pieces and owns no ROI state; the maths is `roi/stripe_finder.py`, the threads are
`roi/stripe_find_task.py`, the ROI command is `RoiToolbox.place_stripe_array`.

Work is split in two (Find*'s pattern): **loading** the image (slow, cached by cube, wavelength and image settings) and **finding** the stripes (~0.2 s) on every
settings change. Both run off the GUI thread; the old picture stays until the new one is ready.

The image: **the reference wavelength of the cube on screen**, processed as the Image panel shows it (Find*'s rule); positions are therefore in the reference frame.
The outlines are drawn through the chromatic affine of the frame on screen.
"""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtWidgets import QToolButton, QVBoxLayout, QWidget

from lspr_ui import get_active_theme

from ...dataset.model import is_dark_frame_wavelength
from ...image_tools.background.module import BackgroundModule
from ...image_tools.chromatic.affine import apply_affine_to_points, invert_affine_matrix
from ...image_tools.chromatic.warp import warp_boolean_mask_affine
from ...image_tools.corrections.module import CorrectionsModule
from ...image_tools.geometry.module import GeometryModule
from ...roi import RoiToolbox
from ...roi.copy_notes import no_reference_note
from ...roi.display_style import DEFAULT_REFERENCE_COLOR
from ...roi.overlay_geometry import CELL_OFFSET, rectangle_points
from ...roi.stripe_find_task import StripeFindTask
from ...roi.stripe_finder import REFERENCE, SAMPLE, SPARE, StripeResult, StripeSettings
from ...selection import AreaSelectionModule, SelectionModule
from ...storage.ui_state_keys import STRIPE_KEYS, read
from ..ui_state import UiStateStore
from .array import PopupFrame
from .array_ghosts import preview_alphas
from .general_group import style_general_icon_button
from .popout_placer import PopoutPlacer
from .sample_circles_item import SampleCirclesItem
from .stripe_icon import stripe_array_icon
from .stripe_panel import StripePanel

GHOST_Z = 25
GHOST_WIDTH = 1.5
SETTINGS_DELAY_MS = 30
REGION_DELAY_MS = 150
Region = tuple[int, int, int, int]


class StripeFindController(QObject):
    status = pyqtSignal(str)  # one line for the status bar
    opened_changed = pyqtSignal(bool)

    def __init__(
        self,
        *,
        plot: pg.PlotItem,
        toolbox: RoiToolbox,
        selection: SelectionModule,
        area_selection: AreaSelectionModule,
        image_shape: Callable[[], tuple[int, int] | None],
        chromatic: CorrectionsModule,  # the transforms (chromatic + position correction)
        geometry: GeometryModule,
        background: BackgroundModule,
        task: StripeFindTask,
        current_frame: Callable[[], tuple[int, float]],
        resolve_reference: Callable[[], tuple[int, float] | None],
        load_plane: Callable[[int, float], np.ndarray],
        has_dataset: Callable[[], bool],
        host: QWidget,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._toolbox, self._selection, self._area_selection, self._image_shape = toolbox, selection, area_selection, image_shape
        self._chromatic, self._geometry, self._background, self._task = chromatic, geometry, background, task
        self._current_frame, self._resolve_reference, self._load_plane, self._has_dataset = current_frame, resolve_reference, load_plane, has_dataset
        self._store: UiStateStore | None = None
        self._open = False

        self.button = QToolButton(host)
        self.button.setCheckable(True)
        self.button.setText("Stripes")
        self.button.setToolTip(
            "Stripes: sample and reference ROIs on a striped sample. The image decides where the stripes (samples) and the gaps between them (reference ROIs) are; "
            "you set the columns along the stripes. Draw an area selection first to limit the search to it. Apply makes the ROIs as one undo step."
        )
        style_general_icon_button(self.button)
        self.button.toggled.connect(self._on_button_toggled)

        self.popup = PopupFrame(host)  # a child of the Image panel, like the Array and Find* pop-outs
        self.popup.setObjectName("StripePopup")
        self.popup.hide()
        self.panel = StripePanel(self.popup)
        layout = QVBoxLayout(self.popup)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.panel)
        self._placer = PopoutPlacer(self.popup, self.panel, self.button, host, self)
        self.panel.cancel_requested.connect(self.close)
        self.panel.apply_requested.connect(self.apply)
        self.panel.settings_changed.connect(self._on_settings_changed)
        self.panel.advanced_toggled.connect(lambda _opened: (self._placer.fit(), self._save()))
        self.panel.opacity_changed.connect(self._on_opacity)
        self.panel.content_resized.connect(lambda: self._open and self._placer.fit())

        self._ghosts = SampleCirclesItem(GHOST_WIDTH)
        self._ghosts.setZValue(GHOST_Z)
        self._ghosts.set_style(*preview_alphas(self.panel.opacity()))
        plot.addItem(self._ghosts)
        self._ghosts.setVisible(False)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._recompute)
        area_selection.selection_changed.connect(self._on_region_changed)
        task.loaded.connect(self._on_loaded)
        task.found.connect(self._on_found)

        self._image: np.ndarray | None = None
        self._image_key: object = None
        self._wanted_key: object = None
        self._loading_key: object = None
        self._region_cache: tuple[tuple, Region | None] | None = None
        self._serial = 0
        self._pending = False
        self._problem = True
        self._result: StripeResult | None = None
        self.refresh_theme()

    # -- open / close ---------------------------------------------------------------------------------------------

    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        if not self._open:
            self._open = True
            self.popup.show()
        self._placer.set_active(True)
        self._placer.fit()
        self.popup.raise_()
        self._set_button_checked(True)
        self._ghosts.setVisible(True)
        self._recompute()
        self.opened_changed.emit(True)

    def close(self) -> None:
        """Close without making anything (Cancel, or the Stripes button again). A load still running is cancelled; the loaded image is let go."""
        if not self._open:
            return
        self._open = False
        self._placer.set_active(False)
        self._timer.stop()
        self._task.cancel()
        self.popup.hide()
        self._ghosts.clear()
        self._ghosts.setVisible(False)
        self._set_button_checked(False)
        self._pending = False
        self._image, self._image_key, self._result = None, None, None  # a frame-sized array is not kept while nobody needs it
        self.opened_changed.emit(False)

    def _on_button_toggled(self, checked: bool) -> None:
        self.open() if checked else self.close()

    def _set_button_checked(self, checked: bool) -> None:
        blocked = self.button.blockSignals(True)
        self.button.setChecked(checked)
        self.button.blockSignals(blocked)

    def _on_opacity(self, opacity: float) -> None:
        self._ghosts.set_style(*preview_alphas(opacity))
        self._save()

    # -- what triggers a new picture ------------------------------------------------------------------------------

    def on_frame(self) -> None:
        """The frame on screen changed (wavelength, cube, chromatic shift): redraw there; a new cube means a new image."""
        if self._open:
            self._schedule(REGION_DELAY_MS)

    def _on_region_changed(self, *_args: object) -> None:
        self._region_cache = None
        self._schedule(REGION_DELAY_MS)

    def _on_settings_changed(self) -> None:
        self._save()
        self._schedule(SETTINGS_DELAY_MS)

    def _schedule(self, delay_ms: int) -> None:
        if self._open:
            self._timer.start(delay_ms)

    def ghost_count(self, color: str | None = None) -> int:
        """How many outlines are drawn (tests)."""
        return self._ghosts.circle_count(color)

    # -- region -----------------------------------------------------------------------------------------------------

    def _region(self) -> Region | None:
        """The area selection's bounding box in the reference frame (inclusive pixel indices), or ``None`` for the whole image."""
        shape = self._image_shape()
        plane = None if shape is None else self._area_selection.selected_mask(shape)
        if plane is None or not plane.any():
            return None
        affine = np.asarray(self._chromatic.affine_for(self._current_frame()), dtype=np.float64)
        key = (id(plane), plane.shape, affine.tobytes())  # (`selected_mask` hands out one shared array until the selection changes; the cache is dropped then too)
        if self._region_cache is not None and self._region_cache[0] == key:
            return self._region_cache[1]
        if not np.array_equal(affine[:2, :3], np.eye(2, 3)):  # the selection is of the frame on screen; ROIs are stored in the reference frame
            plane = warp_boolean_mask_affine(plane, invert_affine_matrix(affine), output_shape=plane.shape)
        rows, cols = np.flatnonzero(plane.any(axis=1)), np.flatnonzero(plane.any(axis=0))
        region = None if len(rows) == 0 else (int(cols[0]), int(rows[0]), int(cols[-1]), int(rows[-1]))
        self._region_cache = (key, region)
        return region

    # -- load and find ---------------------------------------------------------------------------------------------

    def _recompute(self) -> None:
        self._timer.stop()
        if not self._open:
            return
        if not self._has_dataset():
            self._show_problem("No dataset loaded.", quiet=True)
            return
        reference = self._resolve_reference()
        if reference is None:
            self._show_problem("Choose a reference frame first (the Set reference or Find reference button beside the Cube and Wavelength sliders).")
            return
        cube, wavelength = int(self._selection.current_cube()), float(reference[1])
        if is_dark_frame_wavelength(wavelength):
            self._show_problem("The reference wavelength is the dark frame (0 nm). Choose a spectral wavelength as reference.")
            return
        region = self._region()
        self.panel.set_info(
            f"Region: {'area selection' if region is not None else 'whole image'}  ·  {wavelength:g} nm",
            "The stripes are searched in the area selection's bounding box (draw one to limit the search), else in the whole image, on the reference wavelength "
            "of the cube on screen.",
        )
        key = (cube, wavelength, repr(self._geometry.settings()), repr(self._background.settings()))
        self._wanted_key = key
        if self._image is not None and self._image_key == key:
            self._find(region)
            return
        if self._task.is_loading() and self._loading_key == key:
            return  # this very load is already running: its answer finds the stripes
        self._loading_key = key
        self._pending = True
        self.panel.set_apply_enabled(False)
        self.panel.set_message("Loading the image...")
        self._task.load(key, cube_index=cube, wavelength_nm=wavelength, geometry=self._geometry.settings(), background=self._background.settings(),
                        load_plane=self._load_plane)

    def _on_loaded(self, key: object, image: object, error: str) -> None:
        if key == self._loading_key:
            self._loading_key = None
        if not self._open or key != self._wanted_key:
            return  # a newer load is on its way (or the pop-out was closed)
        if error or image is None:
            self._image = None
            self._show_problem(error or "The image could not be loaded.")
            return
        self._image, self._image_key = np.asarray(image), key
        self._find(self._region())

    def _find(self, region: Region | None) -> None:
        assert self._image is not None
        self._serial += 1
        self._pending = True
        self.panel.set_apply_enabled(False)
        self._task.find(self._serial, self._image, self.panel.settings(), region)

    def _on_found(self, serial: int, result: object, error: str) -> None:
        if not self._open or serial != self._serial:
            return
        self._pending = False
        if error or result is None:
            self._show_problem(error or "No stripe found.")
            return
        assert isinstance(result, StripeResult)
        self._result = result
        self._draw(result)
        self.panel.set_result(result)
        notes = list(result.warnings)
        notes[:0] = _link_notes(result, self.panel.settings())
        self.panel.set_message(" ".join(notes))
        total = result.sample_count + result.reference_count
        self.panel.set_count(f"{total} new ROIs")
        self.panel.set_apply_enabled(result.sample_count > 0)
        self._problem = result.sample_count == 0

    def _draw(self, result: StripeResult) -> None:
        matrix = np.asarray(self._chromatic.affine_for(self._current_frame()), dtype=np.float64)
        theme = get_active_theme()
        groups = [(result.sample_boxes.reshape(-1, 4), theme.accent_blue), (result.reference_boxes.reshape(-1, 4), DEFAULT_REFERENCE_COLOR)]
        left_out = _left_out_boxes(result)
        if len(left_out):
            groups.append((left_out, theme.text_dim))
        xs_all, ys_all, colours = [], [], []
        for boxes, colour in groups:
            if len(boxes) == 0:
                continue
            centres = apply_affine_to_points(boxes[:, :2], matrix) + CELL_OFFSET
            xs, ys = rectangle_points(centres, boxes[:, 2], boxes[:, 3], np.zeros(len(boxes)), matrix)
            xs_all.append(xs)
            ys_all.append(ys)
            colours += [colour] * len(boxes)
        if xs_all:
            self._ghosts.set_circles(np.vstack(xs_all), np.vstack(ys_all), colours)
        else:
            self._ghosts.clear()

    def _show_problem(self, text: str, *, quiet: bool = False) -> None:
        """Nothing can be made right now: no outlines (a stale picture would mislead), the reason in the pop-out, Apply off."""
        self._ghosts.clear()
        self._result = None
        self._pending = False
        self.panel.set_result(None)
        self.panel.set_message(text, problem=not quiet)
        self.panel.set_count("")
        self.panel.set_apply_enabled(False)
        self._problem = True

    # -- apply ------------------------------------------------------------------------------------------------------

    def apply(self) -> None:
        """Make the ROIs of what is shown (one undo step), say what was made, close the pop-out."""
        result = self._result
        if result is None or self._pending or self._problem:
            self.status.emit("Stripes: nothing made" + (" yet: the search is still running." if self._pending else ". " + self.panel.message()))
            return
        try:
            new = self._toolbox.place_stripe_array(result, self.panel.numbering_spec())
        except (ValueError, KeyError) as error:
            text = str(error).strip("'\"")
            self.panel.set_message(text, problem=True)
            self.status.emit(f"Stripes: nothing made. {text}")
            return
        self.status.emit(
            f"Stripes: added {result.sample_count} sample and {result.reference_count} reference ROIs ({result.stripe_count} stripes × {result.column_count} columns; "
            "Ctrl+Z undoes it)." + no_reference_note(self._toolbox, new)
        )
        self.close()

    # -- remembering ----------------------------------------------------------------------------------------------

    def bind_ui_state(self, store: UiStateStore) -> None:
        """Put the settings back as last left, then save each later change."""
        v = {name: read(store, key) for name, key in STRIPE_KEYS.items()}
        defaults = StripeSettings()
        try:
            settings = StripeSettings(
                orientation=str(v["orientation"]), sample_dark=bool(v["sample_dark"]), column_width_px=int(v["column_width"]), column_gap_px=int(v["column_gap"]),  # type: ignore[arg-type]
                edge_margin_px=float(v["edge_margin"]), height_mode=str(v["height_mode"]), sample_height_px=int(v["sample_height"]),  # type: ignore[arg-type]
                reference_height_px=int(v["reference_height"]), skip_edge_stripes=bool(v["skip_edge"]), align_columns=bool(v["align"]),  # type: ignore[arg-type]
                references=str(v["references"]), link_radius_px=float(v["link_radius"]), link_max=int(v["link_max"]),  # type: ignore[arg-type]
                height_tolerance=float(v["height_tol"]), level_tolerance=float(v["level_tol"]),  # type: ignore[arg-type]
                use_cut_bands=bool(v["use_cut"]), cut_min_share=float(v["cut_share"]),  # type: ignore[arg-type]
            )
            settings.validate()
        except ValueError:
            settings = defaults  # a saved value from elsewhere that the finder cannot use: start from the defaults
        self.panel.set_settings(settings)
        try:
            self.panel.numbering.set_numbering(str(v["number_by"]), float(v["number_x"]), float(v["number_y"]))  # type: ignore[arg-type]
        except ValueError:
            pass
        self.panel.set_advanced_open(bool(v["advanced"]))
        self.panel.set_opacity(float(v["opacity"]))  # type: ignore[arg-type]
        self._ghosts.set_style(*preview_alphas(self.panel.opacity()))
        self._store = store

    def _save(self) -> None:
        if self._store is None:
            return
        s, p = self.panel.settings(), self.panel
        start = p.numbering.start()
        values = {
            "orientation": s.orientation, "sample_dark": s.sample_dark, "column_width": s.column_width_px, "column_gap": s.column_gap_px, "edge_margin": s.edge_margin_px,
            "height_mode": s.height_mode, "sample_height": s.sample_height_px, "reference_height": s.reference_height_px, "skip_edge": s.skip_edge_stripes,
            "align": s.align_columns, "references": s.references, "link_radius": s.link_radius_px, "link_max": s.link_max, "height_tol": s.height_tolerance, "level_tol": s.level_tolerance, "use_cut": s.use_cut_bands, "cut_share": s.cut_min_share,
            "advanced": p.is_advanced_open(),
            "number_by": p.numbering.by(), "number_x": start[0], "number_y": start[1], "opacity": p.opacity(),
        }
        for name, value in values.items():
            self._store.set(STRIPE_KEYS[name].key, value)

    # -- look -------------------------------------------------------------------------------------------------------

    def refresh_theme(self) -> None:
        style_general_icon_button(self.button)
        theme = get_active_theme()
        self.button.setIcon(stripe_array_icon(theme.text_primary, theme.accent_blue))
        self.popup.update()
        self.panel.refresh_theme()
        if self._result is not None and self._open:
            self._draw(self._result)


def _link_notes(result: StripeResult, settings: StripeSettings) -> list[str]:
    """What to know about the links before Apply: sample ROIs that get fewer reference ROIs than the choice asks for (none within the radius, or a
    neighbouring gap that is not used)."""
    if settings.references == "none":
        return []
    cells = [cell for row in result.links for cell in row]
    if settings.references == "radius":
        lone = sum(1 for cell in cells if not cell)
        return [f"{lone} sample ROI{'s' if lone != 1 else ''} ha{'ve' if lone != 1 else 's'} no reference ROI within {settings.link_radius_px:g} px: make the "
                "radius larger."] if lone else []
    want = 2 if settings.references == "both" else 1
    lone = sum(1 for cell in cells if len(cell) < want)
    return [f"{lone} sample ROI{'s' if lone != 1 else ''} next to a gap that is not used get{'s' if lone == 1 else ''} fewer reference ROIs."] if lone else []


def _left_out_boxes(result: StripeResult) -> np.ndarray:
    """``(n, 4)`` boxes of the bands that are not used (odd, cut, skipped edge stripes), across the whole region: the grey outlines."""
    x0, y0, x1, y1 = result.region
    horizontal = result.orientation == "horizontal"
    low, high = (y0 - 0.5, y1 + 0.5) if horizontal else (x0 - 0.5, x1 + 0.5)
    boxes = []
    for band in result.bands:
        if band.status in (SAMPLE, REFERENCE, SPARE):
            continue
        start = band.start if math.isfinite(band.start) else low
        end = band.end if math.isfinite(band.end) else high
        if end - start <= 0:
            continue
        across = ((start + end) / 2.0, end - start)
        if horizontal:
            boxes.append(((x0 + x1) / 2.0, across[0], x1 - x0 + 1.0, across[1]))
        else:
            boxes.append((across[0], (y0 + y1) / 2.0, across[1], y1 - y0 + 1.0))
    return np.asarray(boxes, dtype=np.float64).reshape(-1, 4)
