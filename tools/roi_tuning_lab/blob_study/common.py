# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""Shared headless setup for the blob-vs-objective study on the real LbL session (read-only: autosave suspended by build_modules)."""
import sys
from pathlib import Path
sys.path.insert(0, r"c:\Users\Admin\Documents\GitHub\LSPR-Suite\apps\LSPRi\eva\tools")
import analysis_stage_timing as st
import numpy as np
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
from lspr_imaging_app.analysis.scan_jobs import snapshot_source

# The position tuning code was removed on 2026-11-30 (git tag `roi-tuning-final`). The scripts that scan lattices (run_lattice, run_compass, dump_req) need it and run only
# on a checkout of that tag; the image-only scripts (images_c, finder_*, wide_*, analyse_* on a saved .npz) do not.
try:
    from lspr_imaging_app.analysis.baseline_drift import cubes_needed  # removed together with the tuning
    from lspr_imaging_app.analysis.roi_tuning import Lattice
    from lspr_imaging_app.analysis.roi_tuning_task import RoiTuningTask, TuningRequest
except ImportError:
    cubes_needed = Lattice = RoiTuningTask = TuningRequest = None

Z = Path(r"C:\Users\Admin\Desktop\Data_PyTest\LbL\05_LbL_pumpplan_Ch1_PAH_Ch2_PSS_Ch3_4_buffer_20ulpermin_60cycles_v2_LED_V2_1279x879_2655x27_c80IZ_u16.ome.zarr")
S = Z / "sessions" / "2026-11-20_174644"
OUT = Path(r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad")
BASE = (67, 123)
SIGNAL = (159, 175)


def load():
    ds = st.load_one(Z)
    m, _state = st.build_modules(ds, S)
    return ds, m, m._modules


def make_request(ds, inner, roi_ids, lattice):
    dsm = inner.dataset
    rt = inner.roi_tuning
    ids = inner.roi_toolbox.sample_ids(tuple(roi_ids))
    spectral = {int(c) for c in dsm.spectral_cubes()}
    baseline = tuple(c for c in range(BASE[0], BASE[1] + 1) if c in spectral)
    signal = tuple(c for c in range(SIGNAL[0], SIGNAL[1] + 1) if c in spectral)
    stats = rt._settings.statistics_settings()
    metric = rt._settings.metric_settings()
    try:
        anchors = rt._drift_anchors(ids, stats)
    except Exception as exc:  # no plan steps in this headless session
        print("drift anchors unavailable:", exc)
        anchors = None
    ref = rt._template_cubes(metric)
    ref = set() if not isinstance(ref, set) else ref
    extra = tuple(sorted(({*(cubes_needed(anchors) if anchors is not None else set()), *ref}) - {*baseline, *signal}))
    cubes = tuple(sorted({*baseline, *signal, *extra}))
    first, last = dsm.cube_spans_unix_ms(cubes)
    return TuningRequest(ids, lattice, baseline, signal, inner.roi_toolbox.detection_settings().formula_key, metric, stats,
                         np.asarray(first, dtype=np.float64), np.asarray(last, dtype=np.float64), extra, anchors, False, None, "snr_smooth")


def snapshot(inner, request):
    return snapshot_source(inner.roi_tuning._source_factory(), request.cubes)
