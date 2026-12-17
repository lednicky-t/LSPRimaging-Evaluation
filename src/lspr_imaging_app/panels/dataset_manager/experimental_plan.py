"""Dataset Manager -> "Experiment plan" page - the acquisition metadata (camera/
illumination settings, per-image timing, operator notes, pump-plan/comment
log) attached to the loaded dataset. Was the Workflow panel's "Experimental
plan" section until that panel was retired (2026-11-11).

**Import and export are plain functions** (`import_metadata_dialog`,
`export_metadata_dialog`), called both by File -> Import / Export
(`panels/file_menu.py`) and by this page's two buttons, so there is one copy
of each. The page keeps a file-path field + Import/Export icon buttons in
one row. Ported from the
stable app's `MetadataController` (`gui/metadata_controller.py`):
`import_metadata_files` (`io/metadata_import.py` - a pure, Qt-free
classify-then-import function, reused as-is, no GUI dependency to strip)
identifies any mix of legacy CSV/TXT, a native v6.4 file, or a previously
exported sidecar JSON by content, not filename. `DatasetModule.
set_acquisition_metadata`/`rehydrated_acquisition_metadata` (added
2026-09-25 alongside this file) give this widget the command/query surface
the source's controller had direct `window._state.dataset` access to.

**The file-path field only reflects an explicit Import this session** -
it does not attempt to show whichever file `dataset.io.load_dataset`
auto-discovered at load time (that path isn't tracked anywhere; guessing
it back via a second `find_native_imaging_measurement_file`-style search
would risk showing the wrong file if discovery logic ever changes).
Flagged rather than silently pretending to know something this app
doesn't track.

**Live comment/step preview, linked to `SelectionModule`** - the
maintainer's "linked preview of comments and step based on actually
previewed image." A pump-plan "step" and a "comment" are the same
underlying thing here (`ImagingAcquisitionMetadata.comment_events` - see
`lspr_core.imaging_models.ImagingCommentEvent`'s own docstring: a sparse
transition log a legacy CSV's per-row "Note pump plan" column imports
into). Resolved via `timing_for(cube, wavelength)` -> `acquired_at_unix_ms`
-> `comment_at(...)`, using `rehydrated_acquisition_metadata()` rather
than the module's plain `acquisition_metadata()` - the latter may already
be timing-compacted, which would break the `timing_for` lookup for a
dataset with more than a "few" frames (see `dataset.model.
compact_dataset_image_timings`).
"""

from __future__ import annotations

import logging
from pathlib import Path

from lspr_core import (
    SOURCE_FORMAT_LEGACY_MEASURING_TIMES_CSV,
    SOURCE_FORMAT_LSPRI_ACQUISITION_V6_4,
    ImagingAcquisitionMetadata,
)
from PyQt6.QtCore import QSize
from PyQt6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QToolButton, QVBoxLayout, QWidget

from lspr_ui import get_active_theme, transparent_icon_button_stylesheet

from ...dataset import DatasetModule
from ...dataset.io import acquisition_metadata_sidecar_path, experimental_data_dir
from ...dataset.model import CubeIntervalStats, ImageDataset
from ...io.evaluation_results_csv import SOURCE_FORMAT_RAW_EVALUATION_RESULTS_CSV
from ...io.metadata_import import CLASSIFICATION_UNKNOWN, classify_metadata_file, import_metadata_files
from ...selection import CubeDisplayModule, SelectionModule
from ...storage.workspace import save_acquisition_metadata_sidecar
from ..dock_container import _render_tabler_icon

logger = logging.getLogger(__name__)

_SOURCE_FORMAT_LABELS = {
    SOURCE_FORMAT_LSPRI_ACQUISITION_V6_4: "Native acquisition file (v6.4)",
    SOURCE_FORMAT_LEGACY_MEASURING_TIMES_CSV: "Legacy export (measureing_times.csv + metaData.txt)",
    SOURCE_FORMAT_RAW_EVALUATION_RESULTS_CSV: "Raw-frame run (EvaluationResults.csv)",
}


def _experimental_data_file_counts(dataset_folder: Path) -> tuple[int, int] | None:
    """(recognized, total) file count for `Experimental_data/`, or `None`
    when there's no well-defined "total" to report against.

    There's no declared manifest anywhere saying "this dataset should have
    N metadata files" - the app only discovers metadata post-hoc, by
    pattern-matching whatever happens to be on disk
    (`dataset.io.load_acquisition_metadata`). Guessing a total independent
    of what's actually there would misfire for the common, normal case of
    a dataset with no acquisition metadata at all. The one place a real,
    non-guessed ratio exists is `Experimental_data/`'s own file listing -
    "how many of the files actually placed there were recognized" is just
    a count of what's there, classified exactly like the manual "Import
    metadata..." action (`classify_metadata_file`), not an assumption.

    Mirrors `load_acquisition_metadata`'s own priority order: if a sidecar
    `analysis/acquisition_metadata.json` exists, *that* is what actually
    got loaded (checked first, same as the loader), not anything in
    `Experimental_data/` - so this returns `None` rather than a
    possibly-unrelated ratio. Likewise `None` for a native HDF5 or legacy
    CSV/TXT pair found nearby (outside `Experimental_data/`): both are a
    single "found it or didn't" unit by the time `load_acquisition_metadata`
    reaches them, so a ratio there would only ever read as 100%.
    """
    if acquisition_metadata_sidecar_path(dataset_folder).exists():
        return None
    experimental_dir = experimental_data_dir(dataset_folder)
    if not experimental_dir.is_dir():
        return None
    files = [path for path in experimental_dir.iterdir() if path.is_file()]
    if not files:
        return None
    recognized = sum(1 for path in files if classify_metadata_file(path) != CLASSIFICATION_UNKNOWN)
    return recognized, len(files)


def _describe_metadata(metadata: ImagingAcquisitionMetadata) -> str:
    format_label = _SOURCE_FORMAT_LABELS.get(metadata.source_format, metadata.source_format)
    lines = [format_label]
    if metadata.operator:
        lines.append(f"Operator: {metadata.operator}")
    if metadata.started_at_utc:
        lines.append(f"Started: {metadata.started_at_utc}")
    lines.append(f"{len(metadata.wavelengths_nm)} wavelength(s) with camera/illumination settings")
    lines.append(f"{len(metadata.image_timings)} per-image timing record(s)")
    if metadata.comment_events:
        lines.append(f"{len(metadata.comment_events)} comment event(s)")
    plan = metadata.plan
    if plan is not None:
        source = f"settings from {plan.source_file}" if plan.source_file else "from the measured notes"
        warnings = f", {len(plan.warnings)} warning(s)" if plan.warnings else ""
        lines.append(f"{len(plan.steps)} experiment step(s), {source}{warnings}")
    if metadata.notes:
        lines.append(f"Notes: {metadata.notes}")
    return "\n".join(lines)


def _format_seconds(value_s: float) -> str:
    """Plain seconds below a minute (the common case for imaging kinetics -
    "8.0 s" reads better than "0:08"), M:SS above it. Deliberately a small
    local formatter rather than reusing the stable app's `_format_elapsed_
    seconds` - that one formats large *absolute elapsed times* (spans of
    minutes to hours); nothing in this rewrite has ported it yet, and a
    cube-to-cube gap is a different quantity worth its own formatter rather
    than a speculative shared one with a single caller so far."""
    if value_s < 60.0:
        return f"{value_s:.1f} s"
    minutes, seconds = divmod(int(round(value_s)), 60)
    return f"{minutes}:{seconds:02d} min"


def _format_cube_interval_line(stats: CubeIntervalStats) -> str:
    """Compact "mean ± std" - matches how a measurement's central value and
    spread are normally reported together (maintainer's call, 2026-09-30:
    mean-with-spread, not a single robust median, so an irregular gap shows
    up as spread rather than being silently absorbed - see `cube_interval_
    stats`'s own docstring). Falls back to a bare mean when there's only
    one gap to measure (`std_s` needs at least two)."""
    mean_text = _format_seconds(stats.mean_s)
    if stats.std_s is None:
        return f"Cube interval: ~{mean_text} (1 gap)"
    return f"Cube interval: ~{mean_text} ± {_format_seconds(stats.std_s)} ({stats.n_gaps} gaps)"


def _format_cube_interval_tooltip(stats: CubeIntervalStats) -> str:
    return (
        "Mean time between consecutive cubes' start times (the first frame of each cube's "
        f"wavelength sweep), across {stats.n_gaps} cube-to-cube gap(s): min {_format_seconds(stats.min_s)}, "
        f"max {_format_seconds(stats.max_s)}."
    )


class ExperimentalPlanSection(QWidget):
    """File path + Import/Export row, the existing read-only summary, and
    a live current-frame comment/step preview.

    `header_stats_label` (2026-09-27, maintainer request; the Workflow
    section's title row until 2026-11-11, now the line under the file
    row). Two independent completeness signals, shown together when both apply
    (`_experimental_data_file_counts`'s docstring explains why only
    `Experimental_data/` gets a file-count ratio at all):

    - `{n_recognized}/{n_files} files` - only when the metadata actually
      came from `Experimental_data/`, since that's the one source with a
      real (not guessed) "how many files are here" to count against.
    - `{n_timed}/{n_total} timed` - per-image timing coverage, meaningful
      regardless of source: a partial import (e.g. a legacy CSV missing
      rows for a crashed acquisition run) still parses without error, so
      this is the only signal that catches data missing *within* an
      otherwise-complete set of files.

    Amber (`theme.accent_gold`) when either ratio is short of 100%, so
    "something is missing" is visible without reading the numbers."""

    def __init__(
        self,
        dataset: DatasetModule,
        selection: SelectionModule,
        parent: QWidget | None = None,
        cube_display: CubeDisplayModule | None = None,
    ) -> None:
        super().__init__(parent)
        self._dataset_module = dataset
        self._selection_module = selection
        self._cube_display = cube_display
        theme = get_active_theme()

        self.header_stats_label = QLabel("", self)  # a line of this page since the Workflow panel was retired (it was a section title)
        self._stats_incomplete = False  # the stats line is amber while the import looks incomplete
        self.header_stats_label.setStyleSheet(f"color: {theme.text_dim};")

        self._path_edit = QLineEdit(self)
        self._path_edit.setReadOnly(True)
        self._path_edit.setPlaceholderText("No metadata file imported this session")

        self._import_button = QToolButton(self)
        self._import_button.setAutoRaise(True)
        self._import_button.setFixedSize(24, 24)
        self._import_button.setIconSize(QSize(18, 18))
        self._import_button.setIcon(_render_tabler_icon("file-import", "#38bdf8"))
        self._import_button.setStyleSheet(transparent_icon_button_stylesheet())
        self._import_button.setToolTip(
            "Import acquisition metadata: a measuring-times CSV, metaData.txt, the pump-plan CSV, a native "
            "measurement file, or a previously exported metadata file. You can select multiple files at once - "
            "each one is identified by its content, not its name."
        )
        self._import_button.clicked.connect(self._on_import_clicked)

        self._export_button = QToolButton(self)
        self._export_button.setAutoRaise(True)
        self._export_button.setFixedSize(24, 24)
        self._export_button.setIconSize(QSize(18, 18))
        self._export_button.setIcon(_render_tabler_icon("file-export", "#22c55e"))
        self._export_button.setStyleSheet(transparent_icon_button_stylesheet())
        self._export_button.setToolTip("Export the currently loaded acquisition metadata as a JSON file.")
        self._export_button.clicked.connect(self._on_export_clicked)

        path_row = QHBoxLayout()
        path_row.setContentsMargins(0, 0, 0, 0)
        path_row.setSpacing(4)
        path_row.addWidget(self._path_edit, 1)
        path_row.addWidget(self._import_button)
        path_row.addWidget(self._export_button)

        self._status_label = QLabel("No dataset loaded.", self)
        self._status_label.setWordWrap(True)

        self._current_frame_label = QLabel("", self)
        self._current_frame_label.setWordWrap(True)
        self._current_frame_label.setStyleSheet(f"color: {theme.text_dim};")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)
        layout.addLayout(path_row)
        layout.addWidget(self.header_stats_label)
        layout.addWidget(self._status_label)
        layout.addWidget(self._current_frame_label)
        layout.addStretch(1)

        self._dataset_module.dataset_loaded.connect(self._on_dataset_loaded)
        self._dataset_module.metadata_changed.connect(self._on_dataset_loaded)  # this page shows the metadata
        self._dataset_module.dataset_cleared.connect(self._on_dataset_cleared)
        self._selection_module.cube_changed.connect(self._refresh_current_frame_preview)
        self._selection_module.wavelength_changed.connect(self._refresh_current_frame_preview)
        if cube_display is not None:
            # The cube unit (number / start time) is app-wide; re-read the label when it changes.
            cube_display.mode_changed.connect(self._refresh_current_frame_preview)

    # -- summary + live preview ------------------------------------------------

    def _on_dataset_loaded(self, dataset: ImageDataset) -> None:
        metadata = dataset.acquisition_metadata
        if metadata is None:
            self._status_label.setText("No acquisition metadata found for this dataset.")
            self.header_stats_label.setText("")
        else:
            description = _describe_metadata(metadata)

            stat_parts: list[str] = []
            tooltip_parts: list[str] = []
            complete = True

            file_counts = _experimental_data_file_counts(dataset.folder)
            if file_counts is not None:
                n_recognized, n_files = file_counts
                stat_parts.append(f"{n_recognized}/{n_files} files")
                files_complete = n_recognized >= n_files
                complete = complete and files_complete
                tooltip_parts.append(
                    f"{n_recognized} of {n_files} file(s) in Experimental_data/ were recognized as metadata."
                    if files_complete
                    else f"Only {n_recognized} of {n_files} file(s) in Experimental_data/ were recognized as "
                    "metadata - the rest were skipped as unrecognized."
                )

            n_total = len(dataset.records)
            n_timed = len(metadata.image_timings)
            stat_parts.append(f"{n_timed}/{n_total} timed")
            timed_complete = n_total == 0 or n_timed >= n_total
            complete = complete and timed_complete
            tooltip_parts.append(
                "Images with acquisition timing recorded, out of the total loaded."
                if timed_complete
                else f"Only {n_timed} of {n_total} images have acquisition timing recorded - the import may be incomplete."
            )

            self.header_stats_label.setText(" · ".join(stat_parts))
            self._stats_incomplete = not complete
            self._style_labels()
            self.header_stats_label.setToolTip(" ".join(tooltip_parts))

            # Computed last, deliberately - `cube_interval_stats()` goes
            # through `compact_dataset_image_timings`, which empties
            # `metadata.image_timings` as a side effect (see that
            # function's docstring). `description` and `n_timed` above
            # already read everything they need from `metadata.
            # image_timings` before this point, so the order here matters:
            # moving this earlier would silently zero out the "N/M timed"
            # stat above.
            interval_stats = self._dataset_module.cube_interval_stats()
            self._status_label.setToolTip("")
            if interval_stats is not None:
                description += f"\n{_format_cube_interval_line(interval_stats)}"
                self._status_label.setToolTip(_format_cube_interval_tooltip(interval_stats))
            self._status_label.setText(description)
        self._refresh_current_frame_preview()

    def _style_labels(self) -> None:
        theme = get_active_theme()
        self.header_stats_label.setStyleSheet(f"color: {theme.accent_gold if self._stats_incomplete else theme.text_dim};")
        self._current_frame_label.setStyleSheet(f"color: {theme.text_dim};")

    def refresh_theme(self) -> None:
        """The two grey / amber lines take the active theme's colours (set once when the text last changed otherwise)."""
        self._style_labels()

    def _on_dataset_cleared(self) -> None:
        self._status_label.setText("No dataset loaded.")
        self._status_label.setToolTip("")
        self._current_frame_label.setText("")
        self.header_stats_label.setText("")
        self._stats_incomplete = False
        self._style_labels()

    def _refresh_current_frame_preview(self, *_args: object) -> None:
        # Runs on EVERY cube / wavelength change, also while Play steps through the dataset. It used to
        # rebuild all per-image timing objects (`rehydrated_acquisition_metadata`: 8478 pydantic models on
        # a 314-cube dataset) and scan them for the current frame: 25 ms (up to 100 ms) per step, measured
        # 2026-10-14. `DatasetModule.frame_comment` answers the same question from the compact timings
        # in O(1) (it is what the Image panel's title bar uses).
        if self._dataset_module.acquisition_metadata() is None:
            self._current_frame_label.setText("")
            return
        cube = self._selection_module.current_cube()
        wavelength = self._selection_module.current_wavelength()
        cube_text = self._cube_display.label_for(cube) if self._cube_display is not None else str(cube)
        linked, comment = self._dataset_module.frame_comment(cube, wavelength)
        if not linked:
            self._current_frame_label.setText(f"Cube {cube_text}, WL {wavelength:g}: no timing recorded.")
            return
        comment_text = comment if comment else "(no comment/step recorded)"
        self._current_frame_label.setText(f"Cube {cube_text}, WL {wavelength:g}: {comment_text}")

    # -- import/export --------------------------------------------------------

    def show_files(self, paths: list[Path]) -> None:
        """Show which file(s) the last import or export used (File menu or this page's buttons)."""
        self._path_edit.setText("; ".join(path.name for path in paths))

    def _on_import_clicked(self) -> None:
        paths = import_metadata_dialog(self, self._dataset_module)
        if paths:
            self.show_files(paths)

    def _on_export_clicked(self) -> None:
        path = export_metadata_dialog(self, self._dataset_module)
        if path is not None:
            self.show_files([path])


def import_metadata_dialog(parent: QWidget | None, dataset: DatasetModule) -> list[Path] | None:
    """Ask for metadata files and attach them to the loaded dataset. Returns the files, or None when cancelled or failed
    (a failure is shown in a message box, never swallowed)."""
    if dataset.dataset_home() is None:
        QMessageBox.information(parent, "No dataset", "Open a dataset first: the metadata is attached to it.")
        return None
    start_dir = dataset.dataset_home()
    paths_str, _ = QFileDialog.getOpenFileNames(
        parent,
        "Import experiment plan / acquisition metadata",
        str(start_dir) if start_dir is not None else "",
        "Metadata files (*.csv *.txt *.h5 *.hdf5 *.json);;All files (*)",
    )
    if not paths_str:
        return None
    paths = [Path(p) for p in paths_str]
    try:
        # The loaded metadata (with its per-image times) lets a pump-plan file be attached on its own.
        result = import_metadata_files(paths, base_metadata=dataset.rehydrated_acquisition_metadata())
    except Exception as exc:  # noqa: BLE001 - reported via dialog, not re-raised
        QMessageBox.critical(parent, "Metadata import failed", str(exc))
        return None
    try:
        dataset.set_acquisition_metadata(result.metadata)
    except RuntimeError as exc:
        QMessageBox.critical(parent, "Metadata import failed", str(exc))
        return None
    QMessageBox.information(parent, "Metadata imported", "\n".join(result.notes) if result.notes else "Metadata imported.")
    return paths


def export_metadata_dialog(parent: QWidget | None, dataset: DatasetModule) -> Path | None:
    """Ask where to save the loaded acquisition metadata as JSON and write it. Returns the file, or None."""
    metadata = dataset.rehydrated_acquisition_metadata()
    if metadata is None:
        QMessageBox.information(parent, "Nothing to export", "No acquisition metadata is currently loaded.")
        return None
    start_dir = dataset.dataset_home()
    default_dir = (start_dir / "analysis") if start_dir is not None else Path.home()
    path_str, _ = QFileDialog.getSaveFileName(
        parent, "Export acquisition metadata", str(default_dir / "acquisition_metadata.json"), "JSON Files (*.json)"
    )
    if not path_str:
        return None
    path = Path(path_str)
    try:
        save_acquisition_metadata_sidecar(path, metadata)
    except OSError as exc:
        QMessageBox.critical(parent, "Metadata export failed", str(exc))
        return None
    return path
