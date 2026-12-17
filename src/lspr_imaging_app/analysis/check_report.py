"""What the data checks show the user (2026-11-07): one report shape for the Sensorgram's checks and the Image panel's position check (which builds its own
in `position_summary.py`). Pure, no Qt.

A ``CheckReport`` is a title, a line saying what it was made from, the findings (`step_diagnostics.Finding`: ok / warn / info, a title, a sentence, the numbers behind it) and,
optionally, a table of numbers per step. The windows (`panels/check_report_window.py`, `panels/position_window.py`) only draw one; copying and saving it (text, CSV, JSON) are functions here, so they
are tested without a window. **Nothing here changes a result**: a report only describes what the checks found.

Units: noise columns of the per-step table are shown in 1e-4 (absorbance or log10 intensity units), the metric noise in nm, position in pixels.
"""

from __future__ import annotations

import csv
import io
import json
import math
from dataclasses import dataclass

import numpy as np

from .export_tables import ascii_text
from .step_diagnostics import INFO, OK, WARN, DiagnosticsReport, Finding, StepNumbers

Cell = str | int | float

LEVEL_WORDS = {OK: "ok", WARN: "WARNING", INFO: "note"}


@dataclass(frozen=True)
class ReportTable:
    """A table of numbers per step: ``headers`` and ``rows`` (a cell is text, an integer or a float; NaN shows as a dash)."""

    title: str
    headers: tuple[str, ...]
    rows: tuple[tuple[Cell, ...], ...]


@dataclass(frozen=True)
class CheckReport:
    title: str
    subtitle: str
    findings: tuple[Finding, ...]
    table: ReportTable | None = None
    summary: str = ""
    """One sentence for the status bar (the position check writes it; empty for the others). Not part of the copied / saved report."""

    @property
    def warnings(self) -> int:
        return sum(1 for f in self.findings if f.level == WARN)

    @property
    def level(self) -> str:
        """``warn`` when any finding warns, else ``ok``."""
        return WARN if self.warnings else OK


def format_cell(cell: Cell) -> str:
    """A cell as shown on screen: three significant digits for a float, a dash for NaN."""
    if isinstance(cell, float):
        return "–" if math.isnan(cell) else f"{cell:.3g}"
    return str(cell)


# -- the Sensorgram's checks --------------------------------------------------------------------------------------------------------


def step_table(numbers: StepNumbers) -> ReportTable:
    """The per-step numbers the checks were made from (medians over the ROIs)."""
    headers = (
        "Step", "Cubes", "Metric noise (nm)", "Cube-to-cube (nm)", "Drift (noise SDs)", "Absorbance noise (1e-4)", "Sample ROI noise (1e-4)", "Reference ROI noise (1e-4)",
        "Sample-reference corr.", "Shared light (1e-4)", "ROI-ROI corr.",
    )
    rows = []
    for i, label in enumerate(numbers.labels):
        rows.append((
            label, int(numbers.n_cubes[i]), float(numbers.metric_noise_nm[i]), float(numbers.p2p_noise_nm[i]), float(numbers.drift_sigmas[i]),
            1e4 * float(numbers.absorbance_noise[i]), 1e4 * float(numbers.sample_noise[i]), 1e4 * float(numbers.reference_noise[i]), float(numbers.sample_reference_corr[i]),
            1e4 * float(numbers.shared_light[i]), float(numbers.roi_corr[i]),
        ))
    return ReportTable("Numbers per step (median over the ROIs)", headers, tuple(rows))


def diagnostics_report(report: DiagnosticsReport, subtitle: str) -> CheckReport:
    """The report of `step_diagnostics.run_diagnostics`."""
    table = None if report.steps is None else step_table(report.steps)
    return CheckReport("Data checks", subtitle, report.findings, table)


# -- copying and saving ------------------------------------------------------------------------------------------------------------


def to_text(report: CheckReport) -> str:
    """The whole report as plain text (what Copy puts on the clipboard): the findings, then the table with tab-separated columns."""
    lines = [report.title, report.subtitle, ""] if report.subtitle else [report.title, ""]
    for f in report.findings:
        lines += [f"[{LEVEL_WORDS.get(f.level, f.level)}] {f.title}", f"    {f.detail}"]
    if report.table is not None:
        lines += ["", report.table.title, "\t".join(report.table.headers)]
        lines += ["\t".join(format_cell(c) for c in row) for row in report.table.rows]
    return "\n".join(lines) + "\n"


def to_csv(report: CheckReport) -> str:
    """The table, with the cells at full precision (empty when the report has none). Plain ASCII, as every exported CSV (`export_tables.ascii_text`)."""
    if report.table is None:
        return ""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([ascii_text(str(h)) for h in report.table.headers])
    for row in report.table.rows:
        writer.writerow([
            "" if isinstance(c, float) and math.isnan(c) else repr(c) if isinstance(c, float) else ascii_text(c) if isinstance(c, str) else c
            for c in row
        ])
    return out.getvalue()


def _jsonable(value: object) -> object:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if isinstance(value, np.ndarray):
        return _jsonable(value.tolist())
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return None if not math.isfinite(float(value)) else float(value)
    return value


def to_json(report: CheckReport) -> str:
    """The findings with their numbers, and the table (NaN and infinities become null)."""
    payload = {
        "title": report.title,
        "subtitle": report.subtitle,
        "findings": [
            {"check": f.check, "level": f.level, "title": f.title, "detail": f.detail, "numbers": _jsonable(f.numbers)} for f in report.findings
        ],
        "table": None if report.table is None else {
            "title": report.table.title, "headers": list(report.table.headers), "rows": [_jsonable(list(row)) for row in report.table.rows],
        },
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
