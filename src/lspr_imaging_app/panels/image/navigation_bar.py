"""The Image panel's navigation bar: an object that owns its widgets (2026-12-22, maintainability audit F2; it replaces
`navigation_build.py`, which built the same widgets onto the panel's private fields).

What it owns (public attributes): the Cube and wavelength sliders with their titles, the ROI row and the two Mask rows under them,
the slider marks and colours, the slideshow (Play) controller, and the slider ribbon with its drawer. The bar connects its own parts to
each other (a strip click moves its slider, the ribbon's Play starts the slideshow, ...). The panel connects its handlers to the parts'
signals; the bar never calls into the panel, it only takes a few functions (the current frame, the status line, Auto mask).

Display methods (`show_cube_axis`, `show_wavelength_axis`, `show_cube`, `show_wavelength`, `show_cube_unit`) put what the dataset and the
selection say on the sliders and rows; their signals are blocked while they do, so a programmatic change never looks like the user's.
The sliders change the selection only through the panel (`SelectionModule.set_cube` / `set_wavelength`): one-way flow.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from PyQt6.QtCore import QEvent, QObject, Qt, pyqtSignal
from PyQt6.QtGui import QFontMetrics
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from lspr_ui import get_active_theme

from .data_axis_slider import DataAxisSlider
from .mark_colors import cube_color, wavelength_color
from .mask_rows import MaskRows
from .panel_constants import _REDRAW_COALESCE_MS, _slider_axis_title_style
from .range_controls import limit_slider
from .slider_colors import SliderColors
from .slider_marks import SliderMarks
from .slider_ribbon import SliderRibbon, SliderRibbonDrawer
from .slider_skip import cube_index_filter, wavelength_index_filter
from .slideshow import MODE_ALL, MODE_EVENTS, MODE_MASK_STATES, MODE_ROI_STATES, MODE_ROW_MARKS, SlideshowController
from .timeline_strip import TimelineStrip


class NavigationBar(QWidget):
    """The bar under the Image panel's canvas. Built once by the panel; see the module docstring for what it owns."""

    cube_title_double_clicked = pyqtSignal()  # the panel toggles the cube unit (number / start time)
    slider_menu_requested = pyqtSignal(object, object)  # (slider, position): the right-click menu of either slider

    def __init__(
        self,
        dataset: Any,
        selection: Any,
        roi_toolbox: Any,
        frame_roles: Any,
        cube_display: Any,
        mask: Any,
        mask_pointers: Any,
        *,
        current_cube: Callable[[], int],
        current_wavelength: Callable[..., float],
        resolve_reference_frame: Callable[[], tuple[int, float] | None],
        roi_revision: Callable[[], int],
        status: Callable[[str], None],
        auto_mask: Callable[[object], None],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("imageNavigationBar")
        self.refresh_theme()  # before its children arrive: same result, no re-styling of them
        title_style = _slider_axis_title_style(get_active_theme().text_muted)

        # Each axis has its own full-width row (title, slider), so the two read as parallel strips (`docs/image_area_slider_redesign.md`).
        # The current cube, wavelength and time are in the dock title bar.
        self.cube_slider = DataAxisSlider(Qt.Orientation.Horizontal, self)
        self.cube_slider.setEnabled(False)
        self.cube_slider.set_accent_color(cube_color())
        self.cube_title = QLabel(cube_display.axis_title(), self)
        self.cube_title.setStyleSheet(title_style)
        self.cube_title.setToolTip("Double-click to switch between cube number and start time (start time needs per-image timing data).")
        self.cube_title.installEventFilter(self)
        cube_row = _row(self.cube_title, self.cube_slider)

        self.wavelength_slider = DataAxisSlider(Qt.Orientation.Horizontal, self)
        self.wavelength_slider.setEnabled(False)
        self.wavelength_slider.set_accent_color(wavelength_color())
        wavelength_title = QLabel("λ (nm)", self)
        wavelength_title.setStyleSheet(title_style)
        wavelength_title.setToolTip("Wavelength (nm)")
        wavelength_row = _row(wavelength_title, self.wavelength_slider)

        # The ROI row: a thin strip on the Cube axis with a mark wherever the ROI layout changes (`timeline_strip.py`). A click on a mark lands
        # exactly on it; a click or drag on empty row space moves like a drag on the slider above it (Range, Skip). One zoom window for the Cube
        # slider and the ROI row, so their marks stay under their ticks; λ has its own.
        self.roi_strip = TimelineStrip(self)
        self.roi_strip.index_requested.connect(self.cube_slider.setValue)
        self.roi_strip.position_requested.connect(self.cube_slider.request_position)
        self.roi_strip.set_window(self.cube_slider.axis_window())
        roi_title = QLabel("ROIs", self)
        roi_title.setStyleSheet(title_style)
        roi_title.setToolTip("ROI layout. A mark wherever the ROIs change (position or size): > holds from that cube on, a line is that cube only.")
        self.roi_row = QWidget(self)
        self.roi_row.setLayout(_row(roi_title, self.roi_strip))

        # The two Mask rows: one under each slider, sharing its zoom window (`mask_rows.py`).
        self.mask_rows = MaskRows(
            self, mask, dataset, selection, cube_display.label_for,
            cube_window=self.cube_slider.axis_window(),
            wavelength_window=self.wavelength_slider.axis_window(),
            title_style=title_style,
            status=status,
            events=mask_pointers,
            auto_mask=auto_mask,
        )
        self.mask_rows.cube_strip.index_requested.connect(self.cube_slider.setValue)
        self.mask_rows.cube_strip.position_requested.connect(self.cube_slider.request_position)
        self.mask_rows.wavelength_strip.index_requested.connect(self.wavelength_slider.setValue)
        self.mask_rows.wavelength_strip.position_requested.connect(self.wavelength_slider.request_position)

        # All row titles share one width, wide enough for either cube unit, so the sliders start at the same x and never shift.
        title_metrics = QFontMetrics(self.cube_title.font())
        title_width = max(
            self.cube_title.sizeHint().width(),
            wavelength_title.sizeHint().width(),
            *(title_metrics.horizontalAdvance(text) + 4 for text in ("Cube (#)", "Cube (t)")),
        )
        for title in (self.cube_title, wavelength_title, roi_title, *self.mask_rows.titles):
            title.setFixedWidth(title_width)

        for slider in (self.cube_slider, self.wavelength_slider):
            slider.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            slider.customContextMenuRequested.connect(lambda pos, s=slider: self.slider_menu_requested.emit(s, pos))

        navigation = QVBoxLayout()
        navigation.setContentsMargins(0, 0, 0, 0)
        navigation.setSpacing(4)
        navigation.addLayout(cube_row)
        navigation.addWidget(self.roi_row)
        navigation.addWidget(self.mask_rows.cube_row)
        navigation.addLayout(wavelength_row)
        navigation.addWidget(self.mask_rows.wavelength_row)

        # The slider ribbon: frame icon controls, Play, slideshow settings, slider colours.
        self.slider_colors = SliderColors()
        self.slider_ribbon = SliderRibbon(self)
        # What the two sliders mark besides the handle: reference, dark, ignored, the ROI row, the colours, the tick labels.
        self.slider_marks = SliderMarks(
            dataset, selection, roi_toolbox, frame_roles, cube_display,
            cube_slider=self.cube_slider,
            wavelength_slider=self.wavelength_slider,
            roi_row=self.roi_row,
            roi_strip=self.roi_strip,
            slider_colors=self.slider_colors,
            slider_ribbon=self.slider_ribbon,
            menu_parent=self,
            current_cube=current_cube,
            current_wavelength=current_wavelength,
            resolve_reference_frame=resolve_reference_frame,
            roi_revision=roi_revision,
            status=status,
            coalesce_ms=_REDRAW_COALESCE_MS,
        )
        self.cube_slider.axis_window().changed.connect(self.slider_marks.refresh_cube_labels)
        self.wavelength_slider.axis_window().changed.connect(self.slider_marks.refresh_wavelength_labels)
        self.slider_ribbon.slider_colors.set_colors(self.slider_colors)
        self.slideshow = SlideshowController(dataset, selection, frame_roles, self, state_cubes=self.state_cubes_for_mode)
        # The slideshow's Skip settings rule scrolling the sliders by hand too: a drag, the wheel and the keys leave out the ignored / dark
        # frames; a click on a mark of the ROI or Mask row still lands exactly where it was asked.
        self.cube_slider.set_index_filter(cube_index_filter(dataset, selection, self.slideshow))
        self.wavelength_slider.set_index_filter(wavelength_index_filter(dataset, selection, self.slideshow))
        self.slider_ribbon.set_roi_row(True, False)  # the defaults; the panel's `restore_ui_state` puts back what was saved
        self.slider_ribbon.roi_row_toggled.connect(self.slider_marks.on_roi_row_toggled)
        self.slider_ribbon.roi_selected_only_toggled.connect(self.slider_marks.on_roi_selected_only_toggled)
        self.slider_ribbon.play_toggled.connect(self.slideshow.toggle)
        # The wheel over the ROI row hops between its marks, over the Mask row under the Cube slider between all its marks (masks and
        # standing scan pointers), whatever Play steps through. Past the last / first wavelength the wheel goes on into the next / previous
        # cube, as Play does in its "all wavelengths" order.
        self.roi_strip.step_requested.connect(lambda direction: self.slideshow.step(direction, MODE_ROI_STATES))
        self.roi_strip.mark_menu_requested.connect(self.slider_marks.on_mark_menu)
        self.mask_rows.cube_strip.step_requested.connect(lambda direction: self.slideshow.step(direction, MODE_ROW_MARKS))
        self.wavelength_slider.edge_step_requested.connect(lambda direction: self.slideshow.step(direction, MODE_ALL))
        self.slider_ribbon.set_mask_rows(True)  # the default; the panel's `restore_ui_state` puts back what was saved
        self.slider_ribbon.mask_rows_toggled.connect(self.mask_rows.set_shown)
        self.slider_ribbon.settings_changed.connect(self.slideshow.set_settings)  # first: the panel's own listeners read the new interval
        self.slideshow.playing_changed.connect(self.slider_ribbon.set_playing)
        self.ribbon_drawer = SliderRibbonDrawer(self.slider_ribbon, self)

        # A margin on the left only: the titles do not start flush against the dock edge; a slider keeps its own inset on the right.
        controls = QVBoxLayout(self)
        controls.setContentsMargins(10, 0, 0, 0)
        controls.setSpacing(4)
        controls.addWidget(self.ribbon_drawer)
        controls.addLayout(navigation)

    # -- display ----------------------------------------------------------------------------------

    def show_cube_axis(self, cubes: Sequence[int], current_cube: int, bounds: object) -> None:
        """A dataset was loaded or cleared: the Cube slider and the rows on its axis get the dataset's cubes, the whole axis in view."""
        self.cube_slider.axis_window().reset()
        with _blocked(self.cube_slider):
            self.cube_slider.setEnabled(bool(cubes))
            self.cube_slider.setMinimum(0)
            self.cube_slider.setMaximum(max(len(cubes) - 1, 0))
            self.cube_slider.setSingleStep(1)
            self.cube_slider.setPageStep(1)
            self.cube_slider.set_ticks(list(cubes), self.slider_marks.cube_slider_major_ticks(cubes))
            if cubes and current_cube in cubes:
                self.cube_slider.setValue(list(cubes).index(current_cube))
        limit_slider(self.cube_slider, cubes, bounds)
        self.roi_strip.set_axis_count(len(cubes))
        self.mask_rows.refresh_cube_row()
        self.slider_marks.forget_roi_states()  # another dataset: the ROI states are looked up again

    def show_wavelength_axis(self, wavelengths: Sequence[float], wavelength: float, bounds: object) -> None:
        """The current cube's wavelengths (a cube can be short a wavelength another cube has, so this follows every cube change)."""
        with _blocked(self.wavelength_slider):
            self.wavelength_slider.setEnabled(bool(wavelengths))
            self.wavelength_slider.setMinimum(0)
            self.wavelength_slider.setMaximum(max(len(wavelengths) - 1, 0))
            self.wavelength_slider.setSingleStep(1)
            self.wavelength_slider.setPageStep(1)
            # A scale break (a 0 nm dark frame before the first spectral wavelength) is found and drawn by `DataAxisSlider` itself.
            self.wavelength_slider.set_ticks(
                list(wavelengths),
                self.slider_marks.wavelength_slider_major_ticks(wavelengths, self.wavelength_slider.axis_window().view_for(len(wavelengths))),
            )
            if wavelengths and wavelength in wavelengths:
                self.wavelength_slider.setValue(list(wavelengths).index(wavelength))
        limit_slider(self.wavelength_slider, wavelengths, bounds)
        self.mask_rows.update_wavelength_row(wavelengths, wavelength)

    def show_cube(self, cubes: Sequence[int], cube: int) -> None:
        """The selected cube: the slider's handle and the rows' cursor."""
        cursor = list(cubes).index(cube) if cube in cubes else None
        with _blocked(self.cube_slider):
            if cursor is not None:
                self.cube_slider.setValue(cursor)
        self.roi_strip.set_cursor(cursor)
        self.mask_rows.set_cube_cursor(cursor)

    def show_wavelength(self, wavelengths: Sequence[float], wavelength: float) -> None:
        """The selected wavelength: the slider's handle and the Mask row's cursor."""
        with _blocked(self.wavelength_slider):
            if wavelengths and wavelength in wavelengths:
                self.wavelength_slider.setValue(list(wavelengths).index(wavelength))
        self.mask_rows.set_wavelength_cursor(wavelength)

    def show_cube_unit(self, title: str, cubes: Sequence[int]) -> None:
        """The cube unit (number / start time) changed: the title, the tick labels and the ROI marks' tooltips name cubes in the new unit."""
        self.cube_title.setText(title)
        self.cube_slider.set_ticks(list(cubes), self.slider_marks.cube_slider_major_ticks(cubes))
        self.slider_marks.update_roi_marks()

    def state_cubes_for_mode(self, mode: str) -> tuple[int, ...]:
        """The cubes a "states" slideshow mode steps through: the marks of the ROIs row or of the Mask row under the Cube slider,
        or the cubes with a scan pointer."""
        if mode == MODE_EVENTS:
            return self.mask_rows.event_state_cubes()
        if mode == MODE_ROW_MARKS:
            return self.mask_rows.marked_cubes()
        return self.mask_rows.state_cubes() if mode == MODE_MASK_STATES else self.slider_marks.roi_state_cubes()

    def refresh_theme(self) -> None:
        """No border: the bar sits flush against the canvas (maintainer, 2026-09-30). Kept as the theme-switch hook of the bar and its drawer."""
        self.setStyleSheet("#imageNavigationBar { border: none; }")
        if hasattr(self, "ribbon_drawer"):
            self.ribbon_drawer.refresh_theme()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.cube_title and event.type() == QEvent.Type.MouseButtonDblClick:
            self.cube_title_double_clicked.emit()
            return True
        return super().eventFilter(watched, event)


def _row(title: QLabel, widget: QWidget) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(5)
    row.addWidget(title)
    row.addWidget(widget, 1)
    return row


class _blocked:
    """Suppress a widget's signals for the duration of a `with` block: re-ranging a slider emits ``valueChanged``, which would look like the
    user turning it and call back into ``SelectionModule``."""

    def __init__(self, widget: QWidget) -> None:
        self._widget = widget
        self._previous = False

    def __enter__(self) -> QWidget:
        self._previous = self._widget.blockSignals(True)
        return self._widget

    def __exit__(self, *_exc: object) -> None:
        self._widget.blockSignals(self._previous)
