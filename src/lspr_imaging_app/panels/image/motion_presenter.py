"""``MotionPresenter``: connects the image-motion module, the Analysis tab's "Motion" button and the motion window (2026-11-07; rebuilt 2026-12-05).

The module (`selection/image_motion_module.py`) measures; the tab (`analysis_tab.py`) has the button and its right-click menu; the window
(`panels/motion_window.py`) shows a result and goes to its frames. This object carries what one tells the others and owns the `PanelTask` that puts
a long measurement in the status bar. The app builds one (`app_rewrite._wire_image_motion`).

**A click on Motion** starts a quick check at the wavelength of the image on screen; the right-click menu has the quick and the full check and
**Show motion results**. While it runs the button is a Stop. When it ends, one sentence goes to the status bar; the window opens on its own only when
there is something over the limits, and otherwise stays as it is.
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QObject

from ...analysis.motion_store import QUICK
from ...analysis.step_diagnostics import WARN
from ...selection.image_motion_module import ImageMotionModule
from ...selection.module import SelectionModule
from ..motion_window import MotionWindow
from ..panel_task import PanelTask
from .analysis_tab import AnalysisTab

TASK_ID = "checks.motion"


class MotionPresenter(QObject):
    def __init__(
        self, module: ImageMotionModule, tab: AnalysisTab, window: MotionWindow, selection: SelectionModule,
        cubes: Callable[[], tuple[int, ...]], parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._module = module
        self._tab = tab
        self._window = window
        self._selection = selection
        self._cubes = cubes
        self.task = PanelTask(TASK_ID, "Image motion", self)
        tab.motion_requested.connect(self._run)
        tab.motion_stop_requested.connect(module.cancel)
        tab.motion_show_requested.connect(self.open)
        window.run_requested.connect(self._run)
        window.cancel_requested.connect(module.cancel)
        window.depth_chosen.connect(self._show_depth)
        window.reference_chosen.connect(module.set_reference_cube)
        window.frame_requested.connect(self._go_to)
        selection.cube_changed.connect(window.set_current_cube)
        module.state_changed.connect(self.refresh)
        module.notice.connect(tab.announce)
        module.started.connect(self.task.begin)
        module.progress.connect(self.task.update)
        module.progress.connect(window.set_progress)
        module.finished.connect(self.task.end)
        module.finished.connect(self._on_finished)
        self.refresh()

    def window(self) -> MotionWindow:
        return self._window

    def cancel(self) -> None:
        """Stop the measurement (the status bar's Cancel)."""
        self._module.cancel()

    def open(self) -> None:
        """Show the window, with the session's saved result if nothing is in memory yet."""
        if self._module.view() is None:
            self._module.load_saved()
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()
        self.refresh()

    def _run(self, depth: str = QUICK) -> None:
        self._module.run(depth, float(self._selection.current_wavelength()))

    def _show_depth(self, depth: str) -> None:
        self._module.show(depth)
        self.refresh()  # a click on the button of the depth already shown must not leave it unchecked

    def _go_to(self, cube: int, wavelength: object) -> None:
        if cube not in self._cubes():
            return
        self._selection.set_cube(cube)
        if wavelength is not None:
            self._selection.set_wavelength(float(wavelength))

    def _on_finished(self, outcome: str, message: str) -> None:
        if outcome == "failed":
            self._tab.announce(f"Image motion failed: {message}")
        elif outcome == "cancelled":
            self._tab.announce("Image motion: stopped.")
        else:
            report = self._module.report()
            if report is None:
                return
            self._tab.announce(report.summary)
            if any(finding.level == WARN for finding in report.findings):  # something moves: worth a window
                self.open()

    def refresh(self) -> None:
        self._tab.set_motion_running(self._module.is_running())
        if not self._window.isVisible():
            return
        reference = self._module.reference_cube()
        self._window.set_reference(None if reference is None else reference[0], "" if reference is None else reference[1], self._cubes())
        self._window.set_state(
            view=self._module.view(), running=self._module.is_running(), stale=self._module.stale_reason(), failure=self._module.failure(),
            depths=self._module.depths(),
        )
        self._window.set_current_cube(self._selection.current_cube())
