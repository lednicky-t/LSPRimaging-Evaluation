"""Per-step cost of zooming the Image panel with the wheel (2026-12-01), offscreen, N ROIs on a 1200 x 1000 image. Standalone: nothing is written into the repo or a session.

Why: the logs of 2026-12-01 show GUI stalls of 0.4-0.8 s inside `ImageViewBox.wheelEvent` and 0.6-1.1 s at `LayerCacheEffect.draw`'s offscreen render
(`overlay_cache.py`), on the maintainer's 160-ROI session. A wheel notch is pyqtgraph's ``scaleBy`` around the pointer; this does the same, then repaints the
view and runs the event loop once, as a notch does, and times the three parts. ``renders`` = offscreen renders of an overlay layer (`sourcePixmap`) per step.

    python apps/LSPRi/eva/tools/bench_image_zoom.py [N_ROIS ...] [--size WxH]

Same construction as `bench_roi_resize_drag.py` (ROI labels on, as by default).
"""

import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO))
from PyQt6 import QtWidgets  # noqa: E402

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
from tests._paths import ensure_repo_paths  # noqa: E402

ensure_repo_paths()
sys.path.insert(0, str(REPO / "apps" / "LSPRi" / "eva" / "src"))
from tests._qt_fonts import load_system_fonts  # noqa: E402

load_system_fonts()

import numpy as np  # noqa: E402
import tifffile  # noqa: E402
from lspr_imaging_app.dataset import DatasetModule  # noqa: E402
from lspr_imaging_app.dataset.model import ImageDataset, ImageKey, ImageRecord  # noqa: E402
from lspr_imaging_app.image_tools import ActiveToolModule, BackgroundModule, ChromaticModule, GeometryModule, MaskModule, MaskScopeModule  # noqa: E402
from lspr_imaging_app.panels.image import ImagePanel  # noqa: E402
from lspr_imaging_app.panels.image import overlay_cache  # noqa: E402
from lspr_imaging_app.roi import RoiToolbox  # noqa: E402
from lspr_imaging_app.selection import HighlightRangeModule, ReferenceFrameModule, SelectionModule  # noqa: E402
from lspr_imaging_app.undo import undo_manager  # noqa: E402

H, W = 1000, 1200
NOTCHES = 40  # 20 in, 20 out

renders = 0
_source_pixmap = overlay_cache.LayerCacheEffect.sourcePixmap


def _counted_source_pixmap(self, *args):
    global renders
    renders += 1
    return _source_pixmap(self, *args)


overlay_cache.LayerCacheEffect.sourcePixmap = _counted_source_pixmap


def pump(seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        APP.processEvents()
        time.sleep(0.005)


def make_dataset(root: Path) -> ImageDataset:
    rng = np.random.default_rng(1)
    records = []
    for wavelength in (500.0, 550.0):
        path = root / f"c0_w{int(wavelength)}.tif"
        tifffile.imwrite(str(path), rng.uniform(100.0, 4000.0, size=(H, W)).astype(np.float32))
        records.append(ImageRecord(key=ImageKey(wavelength_nm=wavelength, spectral_cube_index=0), path=path))
    return ImageDataset(folder=root, records=records, source_format="image_stack")


def stats(values: list[float]) -> str:
    values = sorted(values)
    return f"median {statistics.median(values):7.2f}  p95 {values[int(0.95 * (len(values) - 1))]:7.2f}  max {values[-1]:7.2f}"


def run(n_rois: int, size: tuple[int, int]) -> None:
    undo_manager.clear()
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    dataset, toolbox, selection = DatasetModule(), RoiToolbox(), SelectionModule()
    panel = ImagePanel(
        dataset, GeometryModule(), MaskModule(), ChromaticModule(), BackgroundModule(), toolbox, selection, ActiveToolModule(), ReferenceFrameModule(),
        HighlightRangeModule(), mask_scope=MaskScopeModule(),
    )
    panel.resize(*size)
    panel.show()
    dataset.load_dataset(make_dataset(Path(tmp.name)))
    pump(0.8)
    vb = panel.canvas.plot.vb
    vb.setRange(xRange=(0.0, float(W)), yRange=(0.0, float(H)), padding=0.0)
    cols = int(np.ceil(np.sqrt(n_rois * W / H)))
    pitch = W / (cols + 1)
    for i in range(n_rois):
        toolbox.add_roi(pitch * (1 + i % cols), pitch * (1 + i // cols), sample_diameter_px=12.0)
    pump(0.6)
    undo_manager.clear()
    # a few repaints at rest, so the overlay pictures exist (as after Play or any redraw)
    for _ in range(3):
        panel.canvas.view.viewport().repaint()
        APP.processEvents()
    timings: dict[str, list[float]] = {"scale": [], "repaint": [], "events": [], "total": []}
    per_step_renders = []
    centre = vb.mapViewToScene(vb.viewRect().center())
    for k in range(NOTCHES):
        factor = 1 / 1.26 if k < NOTCHES // 2 else 1.26  # one plain wheel notch (~26 %)
        before = renders
        t0 = time.perf_counter()
        vb.scaleBy((factor, factor), center=vb.mapSceneToView(centre))
        t1 = time.perf_counter()
        panel.canvas.view.viewport().repaint()
        t2 = time.perf_counter()
        APP.processEvents()
        t3 = time.perf_counter()
        timings["scale"].append((t1 - t0) * 1000.0)
        timings["repaint"].append((t2 - t1) * 1000.0)
        timings["events"].append((t3 - t2) * 1000.0)
        timings["total"].append((t3 - t0) * 1000.0)
        per_step_renders.append(renders - before)
    print(f"--- {n_rois} ROIs, view {size[0]}x{size[1]}, {NOTCHES} wheel notches (ms per notch); overlay renders per notch: {statistics.mean(per_step_renders):.2f}")
    for name in ("total", "scale", "repaint", "events"):
        print(f"   {name:8s} {stats(timings[name])}")
    panel._renderer.stop()
    panel.close()
    tmp.cleanup()


if __name__ == "__main__":
    args = sys.argv[1:]
    size = (1600, 1000)
    if "--size" in args:
        i = args.index("--size")
        size = tuple(int(v) for v in args[i + 1].lower().split("x"))  # type: ignore[assignment]
        del args[i : i + 2]
    for n in [int(a) for a in args] or [160]:
        run(n, size)
