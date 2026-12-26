"""How long does the ROI table take to show a selection, at the LbL session's size? Headless (offscreen Qt, no window on screen).

The table built here matches the LbL session that froze at start-up (3,754 ROIs, 136 groups, 243 step columns of made-up numbers, all selected and locked;
`docs/gui_stalls_lbl_session_2026-12-26.md`). It is the before / after measure of `docs/roi_table_own_selection_plan_2026-12-26.md`: run it unchanged on both sides.

Usage (from the repository root, on a quiet machine: a test run in the background makes every number 2-3 times larger)::

    python apps/LSPRi/eva/tools/roi_table_selection_bench.py [N_ROIS] [--profile "operation name"]

Printed first: **hashes of the table's pixels** in the states the plan's painting step must keep (nothing / some / all selected, locked, group headers picked, frozen columns
with the table scrolled sideways). A change that only moves where the selection is kept must not change them. Then each operation's minimum and median in ms, and the
``select_ms`` stage of the ``roi_table.rebuild`` record (the field the app's log shows at start-up). Offscreen Qt has no screen reader, so the in-app start-up time can be far
larger than the number here (12-18 s in the app against well under 1 s here on 2026-12-26).
"""
# ruff: noqa: E402  (the offscreen platform is chosen, and the application made, before the app's modules are imported)
import cProfile
import hashlib
import logging
import os
import pstats
import statistics
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]  # apps/LSPRi/eva/tools/ -> the repository root
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "apps" / "LSPRi" / "eva" / "src"))

from PyQt6 import QtWidgets
from PyQt6.QtCore import QItemSelectionModel, QModelIndex

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
from tests._qt_fonts import load_system_fonts

load_system_fonts()

from lspr_imaging_app.image_tools import GeometryModule
from lspr_imaging_app.panels.roi_table.model import StepCells
from lspr_imaging_app.panels.roi_table.panel import RoiTablePanel
from lspr_imaging_app.roi import RoiToolbox
from lspr_imaging_app.selection import SelectionModule
from lspr_imaging_app.selection.step_table_module import CellValue, StepColumn
from lspr_imaging_app.undo import undo_manager

N, GROUPS, STEPS = 3754, 136, 243
profile_op = None
args = sys.argv[1:]
if args and args[0].isdigit():
    N = int(args.pop(0))
if args and args[0] == "--profile":
    profile_op = args[1]

undo_manager.clear()
toolbox, selection = RoiToolbox(), SelectionModule()
for i in range(N):
    toolbox.add_roi(40.0 + (i % 60) * 18.0, 40.0 + (i // 60) * 18.0, sample_diameter_px=8.0)
ids = [r.area_roi_id for r in toolbox.rois()]
per = N // GROUPS
for g in range(GROUPS):
    toolbox.group_rois(ids[g * per:(g + 1) * per], f"Group {g + 1}")
panel = RoiTablePanel(toolbox, selection, GeometryModule())
panel.resize(845, 1250)  # the dock's size in the maintainer's layout
panel.show()
app.processEvents()


class FakeCells(StepCells):
    def roi_cell(self, roi_id, ref):
        return CellValue(n=12, mean=590.0 + roi_id * 0.0137 + ref[1], sd=0.05, current=True, sem=0.014)

    def group_cell(self, key, members, ref):
        return CellValue(n=12, mean=590.0 + ref[1], sd=0.06, current=True, sem=0.017)


panel._model.set_step_columns([StepColumn((1, i), i + 1, f"step {i + 1}", "", (), "#58a6ff") for i in range(STEPS)], FakeCells())
panel.refresh_now()
app.processEvents()
tree, model = panel._tree, panel._model
group_ids = [group.group_id for group in toolbox.groups()]


def pick_headers(wanted: list[str]) -> None:
    """Pick group header rows, as a click on a header does. The one line here that names a panel internal: when the plan's step 4 removes it, change this line to the
    table's own call and nothing else (the hashes must stay the same)."""
    panel._select_group_headers(wanted)
    app.processEvents()


class _KeepRebuild(logging.Handler):
    """Keeps the stage times of the last ``roi_table.rebuild`` record (DEBUG; the app's file log has the same record)."""

    last: dict = {}

    def emit(self, record):
        if getattr(record, "lspr_event", None) == "roi_table.rebuild":
            _KeepRebuild.last = dict(getattr(record, "lspr_fields", None) or {})


_table_logger = logging.getLogger("lspr_imaging_app.panels.roi_table")
_table_logger.setLevel(logging.DEBUG)
_table_logger.addHandler(_KeepRebuild(logging.DEBUG))
_table_logger.propagate = False  # (the stage records are kept here, not printed)


def image_hash(label: str) -> None:
    tree.selectionModel().setCurrentIndex(QModelIndex(), QItemSelectionModel.SelectionFlag.NoUpdate)  # no current row: its faint focus tint is not part of the comparison
    app.processEvents()
    image = tree.grab().toImage()
    digest = hashlib.md5(image.bits().asstring(image.sizeInBytes())).hexdigest()[:12]
    print(f"  pixels[{label}] {digest}  ({image.width()}x{image.height()})")


def reset_state() -> None:
    selection.set_roi_selection_locked(False)
    selection.set_roi_selection(set())
    tree.verticalScrollBar().setValue(0)
    tree.horizontalScrollBar().setValue(0)
    app.processEvents()


print(f"{len(ids)} ROIs, {len(group_ids)} groups, {STEPS} step columns; rows in model: {len(model.rows())}")
print("pixel hashes of the table in several states:")
reset_state()
image_hash("nothing selected")
selection.set_roi_selection(set(ids[3:9]) | {ids[per + 2]})
image_hash("some selected (two groups)")
selection.set_roi_selection(set(ids))
image_hash("all selected")
selection.set_roi_selection_locked(True)
image_hash("all selected, locked")
reset_state()
selection.set_roi_selection(set(ids[3:9]))
selection.set_roi_selection_locked(True)
image_hash("some selected, locked")
reset_state()
pick_headers(group_ids[:2])
image_hash("two group headers picked")
reset_state()
selection.set_roi_selection(set(ids[3:9]))
tree.horizontalScrollBar().setValue(tree.horizontalScrollBar().maximum() // 2)
image_hash("some selected, scrolled sideways (frozen columns)")
tree.verticalScrollBar().setValue(tree.verticalScrollBar().maximum() // 2)
image_hash("some selected, scrolled sideways and down")
reset_state()

results: dict[str, tuple[float, float]] = {}


def run(name, fn, repeat=5, before=None):
    times = []
    prof = cProfile.Profile() if profile_op == name else None
    for _ in range(repeat):
        if before:
            before()
            app.processEvents()
        t0 = time.perf_counter()
        if prof:
            prof.enable()
        fn()
        if prof:
            prof.disable()
        times.append((time.perf_counter() - t0) * 1e3)
        app.processEvents()
    results[name] = (min(times), statistics.median(times))
    print(f"{name:<52} min {min(times):8.1f} ms   median {statistics.median(times):8.1f} ms")
    if prof:
        pstats.Stats(prof).sort_stats(os.environ.get("PROFSORT", "tottime")).print_stats(int(os.environ.get("PROFN", "20")))


def lock_all() -> None:
    selection.set_roi_selection_locked(False)
    selection.set_roi_selection(set(ids))
    selection.set_roi_selection_locked(True)


print("timings:")
run("select all (SelectionModule -> table), from none", lambda: selection.set_roi_selection(set(ids)), before=reset_state)
run("select 1, from all", lambda: selection.set_roi_selection({ids[40]}), before=lambda: selection.set_roi_selection(set(ids)))
run("select 1, from 1 other", lambda: selection.set_roi_selection({ids[40]}), before=lambda: selection.set_roi_selection({ids[41]}))
run("select none, from all", lambda: selection.set_roi_selection(set()), before=lambda: selection.set_roi_selection(set(ids)))
run("pick 2 group headers", lambda: pick_headers(group_ids[:2]), before=reset_state)
lock_all()
select_stage: list[float] = []
run(
    "rebuild with view reset, all selected + locked",
    lambda: (panel._rebuild(lambda: None, restore_view=True), select_stage.append(float(_KeepRebuild.last.get("select_ms", float("nan"))))),
)
print(f"  of which the rebuild's select stage (select_ms, as in the app's log): min {min(select_stage):.1f} ms   median {statistics.median(select_stage):.1f} ms")
run("paint (grab), all selected + locked", lambda: tree.viewport().grab(), repeat=9)
reset_state()
run("paint (grab), nothing selected", lambda: tree.viewport().grab(), repeat=9)
selection.set_roi_selection(set(ids[3:9]))
run("paint (grab), some selected", lambda: tree.viewport().grab(), repeat=9)
reset_state()
panel.close()
