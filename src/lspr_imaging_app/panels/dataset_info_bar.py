"""The info row at the right end of the menu bar: which dataset is open and what it carries.

Layout (one line, in the menu bar, right of File / Edit / View / Help):

    C:\\Data\\2026-10-20\\chip3\\...\\run_07   OME-Zarr · 12.3 GB · C/WL: 120/8   ✓ Time   ✓ Plan

- **Path**: the folder the dataset was opened from, shortened in the middle with an ellipsis when the window is narrow
  (the full path is the tooltip; right-click: Open folder, Copy path, `path_label.PathLabel`).
- **Stats**: type / size / cubes-per-wavelengths (the details are in File -> Dataset Manager).
- **Time** (green check / grey cross / amber check when only some images are timed): the images have acquisition times,
  which is what makes Time mode for cubes work.
- **Plan** (green check / grey cross): the acquisition metadata holds comment events, the pump-plan steps shown on the
  Dataset Manager's Experiment plan page.

The check and cross are Tabler icons, not the ✓ / ✗ characters: the app's font (Segoe UI) has neither, and the first one
drawn made Qt search the system fonts for it, 0.4-0.6 s on the GUI thread with the interpreter lock held, at every start-up
(`docs/gui_stalls_lbl_session_2026-12-26.md`).

Display only: everything comes from `DatasetModule`; it listens to `metadata_changed` too, so
the checks follow an import. Placed by `attach_to_menu_bar`, which keeps the row as wide as the free space right of the
menus so the path can use all of it.
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, QSize
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QMenuBar, QWidget

from lspr_ui import get_active_theme, load_tabler_icon

from ..dataset import DatasetModule
from ..dataset.model import ImageDataset
from .dataset_manager.summary import format_bytes
from .path_label import PathLabel

_GAP_PX = 12
_RIGHT_MARGIN_PX = 8
_MARK_GAP_PX = 3
_MARK_RENDER_PX = 48  # rendered larger, then scaled to the text height: crisp at any screen scale
_MARK_STROKE = 2.5


class CheckMark(QWidget):
    """An icon (check or cross) and a word: one of the info row's Time / Plan marks. The tooltip is the widget's; Qt shows it
    over both parts."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.icon = QLabel(self)
        self.text = QLabel(self)
        self.state: str | None = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(_MARK_GAP_PX)
        layout.addWidget(self.icon)
        layout.addWidget(self.text)

    def show_state(self, name: str, state: str | None, tooltip: str, theme) -> None:
        """state: 'all' = green check, 'partial' = amber check, None = grey cross."""
        self.state = state
        color = {"all": theme.accent_green, "partial": theme.accent_gold}.get(state, theme.text_dim)
        side = self.text.fontMetrics().ascent()
        icon = load_tabler_icon("check" if state else "x", color=color, size=_MARK_RENDER_PX, stroke_width=_MARK_STROKE)
        self.icon.setPixmap(icon.pixmap(QSize(side, side), self.devicePixelRatioF()))
        self.text.setText(name)
        self.text.setStyleSheet(f"color: {theme.text_dim};")
        self.setToolTip(tooltip)


class DatasetInfoBar(QWidget):
    def __init__(self, dataset: DatasetModule, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dataset = dataset
        self._loaded: ImageDataset | None = None

        self._path_label = PathLabel(self)
        self._stats_label = QLabel(self)
        self._time_mark = CheckMark(self)
        self._plan_mark = CheckMark(self)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, _RIGHT_MARGIN_PX, 0)
        layout.setSpacing(_GAP_PX)
        layout.addWidget(self._path_label, 1)
        for label in (self._stats_label, self._time_mark, self._plan_mark):
            layout.addWidget(label, 0)

        dataset.dataset_loaded.connect(self._on_loaded)
        dataset.metadata_changed.connect(self._on_loaded)  # a metadata import changes the time and plan shown
        dataset.dataset_cleared.connect(self._on_cleared)
        dataset.file_stats_ready.connect(self._on_file_stats_ready)  # the size is counted in the background
        self.refresh()

    def _on_loaded(self, loaded: ImageDataset) -> None:
        self._loaded = loaded
        self.refresh()

    def _on_file_stats_ready(self, ready: ImageDataset) -> None:
        if ready is self._loaded:
            self._stats_label.setText(self._stats_text(ready))

    def _on_cleared(self) -> None:
        self._loaded = None
        self.refresh()

    def refresh(self) -> None:
        theme = get_active_theme()
        loaded = self._loaded
        for label in (self._path_label, self._stats_label):
            label.setStyleSheet(f"color: {theme.text_dim};")
        if loaded is None:
            self._path_label.set_full_text("No dataset loaded")
            for label in (self._stats_label, self._time_mark, self._plan_mark):
                label.setVisible(False)
            return

        data_folder = f"\nData: {loaded.folder}" if loaded.folder != loaded.home else ""
        self._path_label.set_path(loaded.home, tooltip=f"{loaded.home}{data_folder}\nRight-click: open the folder or copy the path.")
        self._stats_label.setText(self._stats_text(loaded))
        self._stats_label.setToolTip("Type · size · spectral cubes / wavelengths.")

        total = len(loaded.records)
        timed = self._dataset.timed_image_count()
        if timed <= 0:
            self._time_mark.show_state("Time", None, "No acquisition times: Time mode and the time axis are unavailable.", theme)
        elif timed < total:
            self._time_mark.show_state(
                "Time", "partial",
                f"Only {timed} of {total} images have an acquisition time - the metadata import may be incomplete.", theme,
            )
        else:
            self._time_mark.show_state("Time", "all", f"Acquisition times recorded for all {total} images.", theme)

        comments = self._dataset.comment_event_count()
        if comments > 0:
            self._plan_mark.show_state("Plan", "all", f"Experimental plan loaded: {comments} comment event(s).", theme)
        else:
            self._plan_mark.show_state("Plan", None, "No experimental plan (comment events) loaded.", theme)
        for label in (self._stats_label, self._time_mark, self._plan_mark):
            label.setVisible(True)

    def _stats_text(self, loaded: ImageDataset) -> str:
        stats = self._dataset.dataset_file_stats(loaded)
        size_text = format_bytes(stats[0]) if stats is not None else "..."  # None: still being counted in the background
        type_text = "OME-Zarr" if loaded.is_ome_zarr else "TIFF Stack"
        return f"{type_text} · {size_text} · C/WL: {len(loaded.spectral_cube_indices)}/{len(loaded.wavelengths_nm)}"


class _MenuBarFiller(QObject):
    """Places the info row in the free space right of the menus and keeps it there on every resize.

    Not a Qt "corner widget": the menu bar puts those at the right edge using the widget's size hint *at that moment*
    and does not move them when the width changes afterwards, so the row ended up half outside the window."""

    def __init__(self, menu_bar: QMenuBar, bar: DatasetInfoBar) -> None:
        super().__init__(bar)
        self._menu_bar = menu_bar
        self._bar = bar
        menu_bar.installEventFilter(self)

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:  # Qt override
        if watched is self._menu_bar and event is not None and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.place()
        return False

    def place(self) -> None:
        actions = self._menu_bar.actions()
        used = self._menu_bar.actionGeometry(actions[-1]).right() + 1 if actions else 0
        left = used + _GAP_PX
        width = max(self._menu_bar.width() - left, 0)
        self._bar.setGeometry(left, 0, width, self._menu_bar.height())
        self._bar.raise_()


def attach_to_menu_bar(menu_bar: QMenuBar, dataset: DatasetModule) -> DatasetInfoBar:
    """Put the info row into the free space right of the menus (call after the menus exist)."""
    bar = DatasetInfoBar(dataset, menu_bar)
    _MenuBarFiller(menu_bar, bar).place()
    return bar
