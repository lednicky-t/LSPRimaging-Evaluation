"""The Mask tab's "PNG" group: Load / Save one frame's mask as an image, Export all masks (2026-10-02; Clear moved to the image's
right-click menu on 2026-11-23, `mask_menu_actions.py`).

Load and Save act on the frame on screen at the scope the Scope buttons show (`MaskScopeModule`). The pure read / write is
`image_tools/mask/io.py` (0/255 black-and-white, raw pixels; ported from the old app's `MaskController`).

**Save writes the mask as it applies at the frame on screen** (2026-12-16, `docs/mask_tab_audit_2026-12-16.md` B1): the mask in effect,
warped into this frame's geometry if it was drawn at another one (`resolve_mask_edit_base`, through the `CorrectionsModule`, as every edit
reads it). Until then it wrote the pixels as drawn at their own frame, named after this one, so Save then Load at a frame that inherits
an earlier persistent mask moved the mask by the chromatic + position map between the two frames.

**Load is one undo step** (2026-12-16, maintainer, audit D2; `MaskModule.load_mask`), says how many pixels it masked, and warns when the
file masks none. Clearing the whole mask stays not undoable and asks first (`mask_menu_actions.py`).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PyQt6.QtWidgets import QFileDialog, QHBoxLayout, QMessageBox, QWidget

from ...dataset import DatasetModule
from ...image_tools import MaskModule, MaskScopeModule
from ...image_tools.corrections.module import CorrectionsModule
from ...frame_naming import FrameNamingScheme
from ...image_tools.mask.export import INDEX_FILE_NAME, existing_clashes, planned_files
from ...image_tools.mask.io import read_mask_image, write_mask_image
from ...image_tools.mask_export_task import MaskExportTask
from ..mask_edit_common import action_button, resolve_mask_edit_base

if TYPE_CHECKING:
    # Deferred (type checking only): a plain top-level import here would
    # close a real import cycle.
    from .panel import ImagePanel

_LOAD_COLOR = "#38bdf8"  # GuiTheme.accent_blue - the stable app's own literal for mask_load_from_file_button
_SAVE_COLOR = "#22c55e"  # GuiTheme.accent_green - the stable app's own literal for mask_save_button
_MASK_FILE_FILTER = "Mask images (*.png *.bmp *.tif *.tiff);;All files (*)"


class _FrameTrackingWidget(QWidget):
    """Shared "know the current (cube, wavelength) frame" bookkeeping both
    `MaskPngActions` needs - factored out so the two
    don't each reimplement the same `image_rendered`/`image_cleared`
    wiring `mask_edit_panels.py`'s own panels already use.

    Only the plain `QWidget` base is constructed here - signal connection
    is a separate `_connect_frame_tracking` call each subclass makes once
    its own buttons exist (`_on_image_rendered` below calls
    `_refresh_enabled`, which touches those buttons; connecting before they
    exist would be a real, if theoretical, attribute-error risk if a signal
    ever fired mid-construction)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._last_frame: tuple[int, float] | None = None

    def _connect_frame_tracking(self, image_panel: ImagePanel) -> None:
        image_panel.image_rendered.connect(self._on_image_rendered)
        image_panel.image_cleared.connect(self._on_image_cleared)

    def _on_image_rendered(self, _image: object, cube_index: int, wavelength_nm: float) -> None:
        self._last_frame = (cube_index, wavelength_nm)
        self._refresh_enabled()

    def _on_image_cleared(self) -> None:
        self._last_frame = None
        self._refresh_enabled()

    def _refresh_enabled(self) -> None:
        raise NotImplementedError


class MaskPngActions(_FrameTrackingWidget):
    """"PNG" group - Load (download) / Save (upload) / Export all (archive).

    **Export all** (2026-10-17, maintainer request): every mask of the timeline - persistent and individual - as one PNG per mask,
    named per frame (``mask_cube061_wl620_individual.png``) in a folder you choose, plus ``masks_index.csv`` (what each file is and what
    it applies to). Written off the GUI thread (`MaskExportTask`, progress and Cancel in the status bar); a folder that already holds
    files of those names asks before replacing them."""

    def __init__(
        self,
        mask: MaskModule,
        dataset: DatasetModule,
        mask_scope: MaskScopeModule,
        image_panel: ImagePanel,
        parent: QWidget | None = None,
        *,
        export_task: MaskExportTask | None = None,
        corrections: CorrectionsModule,
    ) -> None:
        super().__init__(parent)
        self._corrections = corrections  # Save warps the mask in effect into the frame on screen, as every edit reads it
        self._mask = mask
        self._dataset = dataset
        self._mask_scope = mask_scope
        self._image_panel = image_panel
        self._export_task = export_task if export_task is not None else MaskExportTask(self)

        self._load_button = action_button(self, "download", _LOAD_COLOR, "Load a mask image into the current frame/scope.")
        self._load_button.clicked.connect(self._on_load)

        self._save_button = action_button(self, "upload", _SAVE_COLOR, "Save the current frame's mask as an image.")
        self._save_button.clicked.connect(self._on_save)

        self._export_button = action_button(
            self, "archive", _SAVE_COLOR,
            "Export every mask of the timeline (persistent and individual) as PNG files named per frame, into a folder you choose, "
            "with an index of what each one is.",
        )
        self._export_button.clicked.connect(self._on_export)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self._load_button)
        layout.addWidget(self._save_button)
        layout.addWidget(self._export_button)

        self._export_task.completed.connect(self._on_export_completed)
        self._export_task.failed.connect(lambda message: self._image_panel.tool_status_changed.emit(message))
        self._export_task.cancelled.connect(
            lambda: self._image_panel.tool_status_changed.emit("Export cancelled; the files written so far are in the folder.")
        )
        self._export_task.running_changed.connect(lambda _running: self._refresh_enabled())
        mask.mask_changed.connect(lambda _change: self._refresh_enabled())
        self._connect_frame_tracking(image_panel)
        self._refresh_enabled()

    def _refresh_enabled(self) -> None:
        enabled = self._last_frame is not None
        self._load_button.setEnabled(enabled)
        self._save_button.setEnabled(enabled)
        self._export_button.setEnabled(self._mask.has_mask_changes() and not self._export_task.is_running())

    def _on_export(self) -> None:
        changes = self._mask.mask_changes()
        if not changes:
            return
        naming = FrameNamingScheme.for_dataset(list(self._dataset.spectral_cubes()), list(self._dataset.wavelengths()))
        start = self._starting_directory()
        folder = QFileDialog.getExistingDirectory(self, "Export all masks to a folder", str(start))
        if not folder:
            return
        target = Path(folder)
        clashes = existing_clashes(target, [*planned_files(changes, naming), INDEX_FILE_NAME])
        if clashes:
            choice = QMessageBox.question(
                self,
                "Replace files?",
                f"{len(clashes)} files of these names are already in this folder (for example {clashes[0]}). Replace them?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if choice != QMessageBox.StandardButton.Yes:
                return
        self._export_task.start(changes, target, naming)

    def _on_export_completed(self, result) -> None:
        self._image_panel.tool_status_changed.emit(
            f"Exported {result.written} masks (one PNG per mask, named per frame) and {INDEX_FILE_NAME} to {result.folder}."
        )

    def _starting_directory(self) -> Path:
        home = self._dataset.dataset_home()
        if home is None:
            return Path.home()
        masks_dir = home / "analysis" / "masks"
        return masks_dir if masks_dir.is_dir() else home

    def _on_load(self) -> None:
        if self._last_frame is None:
            return
        raw_shape = self._dataset.raw_plane_shape()
        if raw_shape is None:
            return
        source, _selected_filter = QFileDialog.getOpenFileName(
            self, "Load mask image", str(self._starting_directory()), _MASK_FILE_FILTER
        )
        if not source:
            return
        try:
            loaded = read_mask_image(Path(source), expected_shape=raw_shape)
        except (ValueError, OSError) as exc:
            QMessageBox.critical(self, "Load mask failed", str(exc))
            return
        frame = self._last_frame
        scope = self._mask_scope.scope(frame).value
        count = int(np.count_nonzero(loaded))
        name = Path(source).name
        if not self._mask.load_mask(frame, scope, loaded, label=f"Load mask {name}"):
            self._image_panel.tool_status_changed.emit(f"{name}: the same as the mask already here; nothing changed.")
            return
        empty = " The file masks no pixel (masked pixels are white)." if count == 0 else ""
        unreached = self._mask.individual_masks_after(frame) if scope == "persistent" else 0
        if unreached:
            empty += f" {unreached:,} later frame(s) have an individual mask of their own and do not get it."
        self._image_panel.tool_status_changed.emit(
            f"Loaded {name} as the {scope} mask of cube {frame[0]}, {frame[1]:g} nm: {count:,} px masked (Ctrl+Z undoes).{empty}"
        )

    def _on_save(self) -> None:
        if self._last_frame is None:
            return
        raw_shape = self._dataset.raw_plane_shape()
        if raw_shape is None:
            return
        # As it applies at this frame (warped in if drawn at another one): what the file name says, and what Load here gives back.
        current_mask = resolve_mask_edit_base(self._mask, self._corrections, self._last_frame, raw_shape)
        cube_index, wavelength_nm = self._last_frame
        default_name = f"mask_cube{cube_index}_{wavelength_nm:.0f}nm_{self._mask_scope.scope(self._last_frame).value}.png"
        destination, _selected_filter = QFileDialog.getSaveFileName(
            self, "Save mask image", str(self._starting_directory() / default_name), "PNG image (*.png)"
        )
        if not destination:
            return
        try:
            write_mask_image(current_mask, Path(destination))
        except OSError as exc:
            QMessageBox.critical(self, "Save mask failed", str(exc))
            return
        self._image_panel.tool_status_changed.emit(f"Saved mask to {Path(destination).name}.")
