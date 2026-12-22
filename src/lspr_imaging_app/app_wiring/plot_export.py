"""The context every plot's export button is given (out of `app_rewrite.build_main_window` 2026-12-22, maintainability audit F4):
where its dialog opens, what the export record names, and the remembered figure format."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ..panels.ui_state import UiStateStore
from ..storage.ui_state_keys import PLOT_EXPORT_FIGURE_FORMAT, PLOT_EXPORT_FOLDER, read
from .modules import AppModules

PlotExportArgs = tuple[
    Callable[[], tuple[Path | None, dict[str, object]]],  # where the dialog opens, and the record's dataset / session
    Callable[[Path], None],  # remember the folder an export was saved in
    Callable[[], str],  # the remembered figure format
    Callable[[str], None],  # remember the figure format chosen
]
"""What `PlotExportButton.set_context(*args)` takes, in that order."""


def plot_export_context(m: AppModules, ui_state: UiStateStore) -> PlotExportArgs:
    """The dialogs open where the last export was saved (remembered across launches) while that folder exists, else in `<session>/exports`
    (made on first use); the record names the dataset and session."""

    def export_context() -> tuple[Path | None, dict[str, object]]:
        session_root = m.session_autosave.root()
        dataset_home = m.dataset.dataset_home()
        last = read(ui_state, PLOT_EXPORT_FOLDER)
        if last and Path(str(last)).is_dir():
            folder: Path | None = Path(str(last))
        else:
            folder = None if session_root is None else Path(session_root) / "exports"
        return (
            folder,
            {"dataset": None if dataset_home is None else str(dataset_home), "session": None if session_root is None else str(session_root)},
        )

    def remember_export_folder(folder: Path) -> None:
        ui_state.set(PLOT_EXPORT_FOLDER.key, str(folder))

    def remember_export_format(kind: str) -> None:
        ui_state.set(PLOT_EXPORT_FIGURE_FORMAT.key, kind)

    return (export_context, remember_export_folder, lambda: str(read(ui_state, PLOT_EXPORT_FIGURE_FORMAT)), remember_export_format)
