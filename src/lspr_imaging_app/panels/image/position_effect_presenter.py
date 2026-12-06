"""``PositionEffectPresenter``: the Position menu's **Estimate effect** and its report (2026-12-06).

The menu entry (`position_group.py`) asks; `selection/position_effect_module.py` runs it off the GUI thread; this object puts the run in the status
bar (a `PanelTask`, Stop included: the app's task indicator calls `cancel`) and, when it ends, says the result in one sentence and shows the
report: one row per compared stretch of cubes. A display only: the numbers come from `analysis/position_effect.py`.
"""

from __future__ import annotations

import math

from PyQt6.QtCore import QObject, Qt
from PyQt6.QtWidgets import QMessageBox, QWidget

from ...analysis.position_effect import EffectReport
from ...selection.position_effect_module import PositionEffectModule
from ..panel_task import PanelTask
from .position_group import PositionGroup

TASK_ID = "checks.position_effect"


def _pm(value: float) -> str:
    return "-" if not math.isfinite(value) else f"{value * 1e3:.0f}"


def report_html(report: EffectReport) -> str:
    """The report as a small HTML table (one row per stretch) with the verdict under it."""
    rows = "".join(
        f"<tr><td>{w.window.first}-{w.window.last}</td><td align='right'>{w.window.moved_px:.2f}</td>"
        f"<td align='right'>{_pm(w.noise_off)}</td><td align='right'>{_pm(w.noise_on)}</td>"
        f"<td align='right'>{(w.noise_ratio - 1) * 100:+.1f} %</td><td align='right'>{w.better} / {w.worse} of {w.rois}</td>"
        f"<td align='right'>{_pm(w.drift_off)}</td><td align='right'>{_pm(w.drift_on)}</td></tr>"
        for w in report.windows
    )
    return (
        f"<p>Compared: <b>{report.metric}</b> of every sample ROI (against its own rim), in the stretches of cubes where the position correction "
        f"moves the image most (up to {report.largest_shift_px:.2f} px over the run), scanned without and with the correction "
        f"({report.seconds:.0f} s).</p>"
        "<table cellspacing='0' cellpadding='3' border='1'>"
        "<tr><th>Cubes</th><th>Moved (px)</th><th>Noise off (pm)</th><th>Noise on (pm)</th><th>Noise change</th>"
        "<th>ROIs better / worse</th><th>|Drift| off (pm)</th><th>|Drift| on (pm)</th></tr>"
        f"{rows}</table>"
        "<p>Noise: the cube-to-cube scatter. Drift: the last fifth of a stretch minus its first fifth (meaningful only where the solution does not "
        "change). A ROI counts as better / worse when its noise changes by more than 3 %.</p>"
        f"<p><b>{report.verdict()}</b></p>"
    )


class PositionEffectPresenter(QObject):
    def __init__(self, module: PositionEffectModule, tab: PositionGroup, dialog_parent: QWidget | None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._module = module
        self._tab = tab
        self._dialog_parent = dialog_parent
        self._box: QMessageBox | None = None
        self.task = PanelTask(TASK_ID, "Estimate effect", self)
        tab.effect_requested.connect(module.run)
        tab.effect_stop_requested.connect(module.cancel)
        module.notice.connect(tab.announce)
        module.started.connect(self.task.begin)
        module.started.connect(lambda _message: tab.set_effect_running(True))
        module.progress.connect(self.task.update)
        module.finished.connect(self.task.end)
        module.finished.connect(self._on_finished)

    def cancel(self) -> None:
        """Stop the estimate (the status bar's Cancel)."""
        self._module.cancel()

    def report(self) -> EffectReport | None:
        return self._module.report()

    def _on_finished(self, outcome: str, message: str) -> None:
        self._tab.set_effect_running(False)
        self._tab.announce(message)
        if outcome == "completed" and self._module.report() is not None:
            self.show_report()

    def show_report(self) -> None:
        """The last report in a small window (not modal: the user can look at the plots meanwhile)."""
        report = self._module.report()
        if report is None:
            return
        if self._box is None:
            self._box = QMessageBox(self._dialog_parent)
            self._box.setWindowTitle("Position correction: estimated effect")
            self._box.setTextFormat(Qt.TextFormat.RichText)
            self._box.setStandardButtons(QMessageBox.StandardButton.Close)
            self._box.setWindowModality(Qt.WindowModality.NonModal)
        self._box.setText(report_html(report))
        self._box.show()
        self._box.raise_()
