"""``PlotExportButton``: the one export control of every plot area (design ``docs/results_export_design_2026-10-29.md`` section 10).

An icon button on the plot's ribbon with a menu:

* **Save figure...**: the plot as drawn, PNG (twice the screen resolution) or SVG (vector, in named Inkscape layers: ``svg_layers.py``).
* **Copy figure**: the same picture to the clipboard (paste into a report or a slide).
* **Image frame only** (the Image plot only; a switch, remembered): Save and Copy draw only the image's own rectangle, the whole image at
  every zoom, with no axes and no empty space beside it (`frame_area`; `image_figure_export.ImageFigure.frame_area` says how).
* **Save data...**: the numbers behind the plot (``analysis/export_tables.py``: export what is drawn) as CSV, with a JSON record beside it
  (``storage/plot_export.py``: format, app version, time, dataset, session, settings, notes such as out-of-date cubes).

The save dialog opens in the session's ``exports`` folder (made on first use) when the app gives one (``set_context``), and a file is only
replaced when the dialog has asked. The app also keeps the folder and the file type (PNG or SVG) of the last figure saved: the next dialog,
of any plot, opens there and on that type. The file type is the one of the file written: a name typed with ``.svg`` or ``.png`` keeps it, a
name left as suggested (or typed without an extension) takes the type chosen in the dialog's file-type list. Out-of-date numbers are written and marked, never hidden, and the message after the export says so. A failed
export says why (never silent). ``save_figure`` / ``copy_figure`` / ``save_data`` do the work without a dialog (tests, scripts).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pyqtgraph as pg
import pyqtgraph.exporters as pg_exporters
from PyQt6.QtCore import QRectF, QSize, pyqtSignal
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QFileDialog, QMainWindow, QMenu, QMessageBox, QToolButton, QWidget

from lspr_ui import get_active_theme, load_tabler_icon

from .icon_button_style import open_menu_on_right_click
from ..analysis.export_tables import Table
from ..applog import log_event
from ..storage.plot_export import write_plot_export
from .icon_button_style import style_general_icon_button
from .menu_icons import give_persistent_icon
from .ribbon_icon_size import ICON_SIZE
from .svg_layers import SvgPart, write_layered_svg

logger = logging.getLogger(__name__)
_RENDER_SIZE = ICON_SIZE * 2
FIGURE_SCALE = 2  # a saved PNG has this many pixels per screen pixel
_FIGURE_FILTERS = {"png": "PNG image (*.png)", "svg": "SVG drawing (*.svg)"}  # the save dialog's file types, in the order it lists them


@dataclass
class ExportData:
    """What "Save data" writes for one plot: the tables (the first is the main CSV; the others go beside it as ``<name>_<key>.csv``) and the
    plot's own part of the record (its settings)."""

    tables: dict[str, Table]
    info: dict[str, object] = field(default_factory=dict)


ContextProvider = Callable[[], tuple[Path | None, Mapping[str, object]]]  # (default folder or None, record entries: dataset, session, ...)
FrameArea = Callable[[], AbstractContextManager[QRectF]]  # makes the figure show the image frame; gives its scene rectangle while open


class _AreaImageExporter(pg_exporters.ImageExporter):
    """pyqtgraph's PNG exporter, drawing only ``area`` (scene coordinates) of the item when one is given. The target rectangle follows the area too, so
    the line widths scale as in a whole-plot export (pyqtgraph scales them by target width / on-screen width)."""

    def __init__(self, item: pg.GraphicsItem, area: QRectF | None) -> None:
        self._area = None if area is None else QRectF(area)  # (before the base class, which asks for the target rectangle)
        super().__init__(item)

    def getSourceRect(self):  # (pyqtgraph's name)
        return QRectF(self._area) if self._area is not None else super().getSourceRect()

    def getTargetRect(self):  # (pyqtgraph's name)
        return self.item.mapRectToDevice(self.item.mapRectFromScene(self._area)) if self._area is not None else super().getTargetRect()


class PlotExportButton(QToolButton):
    frame_only_toggled = pyqtSignal(bool)  # the user switched "Image frame only" (only with ``frame_area``)

    def __init__(
        self,
        name: str,
        plot_item: Callable[[], pg.PlotItem] | None,
        data: Callable[[], ExportData | None] | None,
        parent: QWidget | None = None,
        style: Callable[[QToolButton], None] | None = None,
        svg_parts: Callable[[], list[SvgPart]] | None = None,
        figure_scope: Callable[[], AbstractContextManager[None]] | None = None,
        frame_area: FrameArea | None = None,
        svg_scope: Callable[[], AbstractContextManager[None]] | None = None,
    ) -> None:
        """``name``: the start of the suggested file name and the record's ``plot`` (e.g. "sensorgram"). ``plot_item``: the plot to draw.
        ``data``: the tables of what is drawn now (None: nothing to export); None for a plot with figures only. ``style``: how the button looks
        (default: the ribbons' icon button; the Histogram passes its corner-icon style). ``svg_parts``: the plot's names for its items, for the
        layers of an SVG (``svg_layers.py``; without it every item is named by its kind). ``plot_item`` None: a table with no figure (the ROI / Groups
        table's step columns), the button then offers "Save data" only. ``figure_scope``: a context manager made around every drawing of the figure
        (the Image plot paints its ROI overlay from kept pictures; the scope switches that off while the figure is drawn). ``frame_area``: offers the
        "Image frame only" switch; while it is on, every figure is drawn inside ``frame_area()`` and only its rectangle is kept. ``svg_scope``: a
        context manager made around the drawing of an SVG only, inside ``figure_scope`` and before ``svg_parts`` is asked (the Spectra plot draws
        one item per ROI there, so the SVG has one object per ROI, where the screen and a PNG draw one item per colour)."""
        super().__init__(parent)
        self._svg_parts = svg_parts
        self._figure_scope = figure_scope
        self._svg_scope = svg_scope
        self._frame_area = frame_area
        self._style = style or style_general_icon_button
        self._name = name
        self._plot_item = plot_item
        self._data = data
        self._context: ContextProvider | None = None
        self._remember: Callable[[Path], None] | None = None
        self._figure_format: Callable[[], str] | None = None
        self._remember_figure_format: Callable[[str], None] | None = None
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setToolTip("Export this plot: save or copy the figure, save the numbers behind it." if plot_item is not None else "Save the numbers of this table (CSV).")
        menu = QMenu(self)
        self.save_figure_action = QAction("Save figure (PNG or SVG)...", menu)
        self.copy_figure_action = QAction("Copy figure", menu)
        self.save_data_action = QAction("Save data (CSV)...", menu)
        give_persistent_icon(self.save_figure_action, "save")
        give_persistent_icon(self.copy_figure_action, "copy")
        give_persistent_icon(self.save_data_action, "save_data")
        self.frame_only_action = QAction("Image frame only", menu)
        self.frame_only_action.setCheckable(True)
        self.frame_only_action.setToolTip("On: Save and Copy keep only the image itself, the whole image whatever the zoom, without the axes and the empty "
                                          "space beside it. The scale bar and the legend are placed inside the image. Off: the plot as on screen.")
        give_persistent_icon(self.frame_only_action, "frame_only")
        self.frame_only_action.toggled.connect(self.frame_only_toggled)
        self.save_figure_action.triggered.connect(self._ask_save_figure)
        self.copy_figure_action.triggered.connect(self._copy_with_message)
        self.save_data_action.triggered.connect(self._ask_save_data)
        if plot_item is not None:
            menu.addAction(self.save_figure_action)
            menu.addAction(self.copy_figure_action)
            if frame_area is not None:
                menu.addAction(self.frame_only_action)
                menu.setToolTipsVisible(True)
        if data is not None:
            if plot_item is not None:
                menu.addSeparator()
            menu.addAction(self.save_data_action)
        self.setMenu(menu)
        open_menu_on_right_click(self)
        self.refresh_theme()

    def refresh_theme(self) -> None:
        self._style(self)
        # A button with a menu draws an arrow in its corner; on an icon-sized button it covers the icon (the other ribbon pick-ups have none).
        self.setStyleSheet(self.styleSheet() + " QToolButton::menu-indicator { image: none; width: 0px; }")
        if self._style is style_general_icon_button:
            self.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        self.setIcon(load_tabler_icon("file-export", color=get_active_theme().text_primary, size=_RENDER_SIZE, stroke_width=2.0))

    def set_context(
        self,
        provider: ContextProvider | None,
        remember: Callable[[Path], None] | None = None,
        figure_format: Callable[[], str] | None = None,
        remember_figure_format: Callable[[str], None] | None = None,
    ) -> None:
        """Where the dialogs open and what the record says about the dataset and session (the app sets it; without it: the home folder).
        ``remember(folder)`` is told the folder of every successful save (the app keeps it, so the next dialog of any plot opens there).
        ``figure_format()`` gives the file type the last figure was saved as (``"png"`` or ``"svg"``; the figure dialog opens on it, PNG without
        it) and ``remember_figure_format(kind)`` is told the type of every figure saved."""
        self._context = provider
        self._remember = remember
        self._figure_format = figure_format
        self._remember_figure_format = remember_figure_format

    def _saved_in(self, path: Path) -> None:
        if self._remember is not None:
            self._remember(Path(path).parent)

    def _last_figure_format(self) -> str:
        kind = self._figure_format() if self._figure_format is not None else "png"
        return kind if kind in _FIGURE_FILTERS else "png"

    def frame_only(self) -> bool:
        """Figures are drawn as the image frame only (the switch is on, and this plot offers it)."""
        return self._frame_area is not None and self.frame_only_action.isChecked()

    def set_frame_only(self, on: bool) -> None:
        """Show the switch as ``on`` without telling `frame_only_toggled` (the owner keeps one setting for several buttons)."""
        blocked = self.frame_only_action.blockSignals(True)
        self.frame_only_action.setChecked(bool(on))
        self.frame_only_action.blockSignals(blocked)

    def _area(self) -> AbstractContextManager[QRectF | None]:
        return self._frame_area() if self.frame_only() else nullcontext(None)  # type: ignore[misc]

    # -- the work (no dialog) ------------------------------------------------------------------------------------------------------

    def save_figure(self, path: Path) -> Path:
        """The plot as drawn: ``.svg`` as SVG, anything else as PNG at ``FIGURE_SCALE`` times the screen resolution."""
        path = Path(path)
        if self._plot_item is None:
            raise ValueError("This export has no figure.")
        item = self._plot_item()
        with self._scope(), self._area() as area:
            if path.suffix.lower() == ".svg":
                with self._svg_scope() if self._svg_scope is not None else nullcontext():
                    write_layered_svg(item, path, self._svg_parts() if self._svg_parts is not None else (), title=path.stem, area=area)
            else:
                if path.suffix.lower() != ".png":
                    path = path.with_suffix(".png")
                self._png_exporter(item, area).export(str(path))
        log_event(logger, "export.figure", logging.INFO, plot=self._name, file=path.name, frame_only=area is not None)
        return path

    @staticmethod
    def _png_exporter(item: pg.GraphicsItem, area: QRectF | None) -> pg_exporters.ImageExporter:
        """A PNG exporter of ``item`` (only ``area`` of it when given) at `FIGURE_SCALE` times the screen size."""
        exporter = _AreaImageExporter(item, area)
        width = (area if area is not None else item.sceneBoundingRect()).width()
        exporter.parameters()["width"] = int(max(width, 1.0) * FIGURE_SCALE)
        return exporter

    def copy_figure(self) -> None:
        if self._plot_item is None:
            raise ValueError("This export has no figure.")
        with self._scope(), self._area() as area:
            _AreaImageExporter(self._plot_item(), area).export(copy=True)

    def _scope(self) -> AbstractContextManager[None]:
        return self._figure_scope() if self._figure_scope is not None else nullcontext()

    def save_data(self, path: Path, *, overwrite: bool = False) -> tuple[list[Path], list[str]]:
        """Write what is drawn. Returns the files written and the notes (e.g. out-of-date cubes). Raises when there is nothing to export or a file
        exists (``overwrite`` False)."""
        data = self._data() if self._data is not None else None
        if data is None or not data.tables:
            raise ValueError("There is nothing drawn to export.")
        info: dict[str, object] = {"plot": self._name}
        if self._context is not None:
            info.update(self._context()[1])
        info.update(data.info)
        written = write_plot_export(Path(path), data.tables, info, overwrite=overwrite)
        notes = [note for table in data.tables.values() for note in table.notes]
        log_event(logger, "export.data", logging.INFO, plot=self._name, files=len(written), notes=len(notes))
        return written, notes

    # -- the dialogs ---------------------------------------------------------------------------------------------------------------

    def _suggested(self, suffix: str) -> str:
        folder = None if self._context is None else self._context()[0]
        if folder is not None:
            try:
                Path(folder).mkdir(parents=True, exist_ok=True)
            except OSError:
                folder = None
        folder = Path(folder) if folder is not None else Path.home()
        return str(folder / f"{self._name}_{datetime.now():%Y-%m-%d_%H%M%S}{suffix}")

    def _message(self, text: str, warn: bool = False) -> None:
        window = self.window()
        if warn:
            QMessageBox.warning(self, "Export", text)
        elif isinstance(window, QMainWindow):
            window.statusBar().showMessage(text, 10000)

    def _fail(self, what: str, exc: BaseException) -> None:
        logger.exception("Export failed: %s", what)
        QMessageBox.critical(self, "Export", f"{what} failed:\n{exc}")

    def ask_save_figure(self) -> None:
        """Open the "Save figure" dialog (what the menu entry does); for an owner that offers the export from its own menu."""
        self._ask_save_figure()

    def _ask_save_figure(self) -> None:
        last = self._last_figure_format()
        suggested = self._suggested(f".{last}")
        path, chosen = QFileDialog.getSaveFileName(self, "Save figure", suggested, ";;".join(_FIGURE_FILTERS.values()), _FIGURE_FILTERS[last])
        if not path:
            return
        target = Path(path)
        if not target.suffix or target == Path(suggested):  # no extension typed, or the name left as suggested: the dialog's file type decides
            target = target.with_suffix(".svg" if "svg" in chosen.lower() else ".png")
        try:
            saved = self.save_figure(target)
        except Exception as exc:  # noqa: BLE001 - shown to the user and logged
            self._fail("Saving the figure", exc)
            return
        self._saved_in(saved)
        if self._remember_figure_format is not None:
            self._remember_figure_format(saved.suffix.lower().lstrip("."))
        self._message(f"Figure saved: {saved}")

    def _copy_with_message(self) -> None:
        try:
            self.copy_figure()
        except Exception as exc:  # noqa: BLE001 - shown to the user and logged
            self._fail("Copying the figure", exc)
            return
        self._message("Figure copied to the clipboard.")

    def _ask_save_data(self) -> None:
        path, _chosen = QFileDialog.getSaveFileName(self, "Save data", self._suggested(".csv"), "CSV table (*.csv)")
        if not path:
            return
        if Path(path).suffix.lower() != ".csv":
            path += ".csv"
        try:
            written, notes = self.save_data(Path(path), overwrite=True)  # the dialog asked before replacing the main file; its companions go with it
        except Exception as exc:  # noqa: BLE001 - shown to the user and logged
            self._fail("Saving the data", exc)
            return
        self._saved_in(written[0])
        text = f"Data saved: {', '.join(p.name for p in written)} in {written[0].parent}"
        if notes:
            self._message(text + "\n\n" + "\n".join(notes), warn=True)
        else:
            self._message(text)
