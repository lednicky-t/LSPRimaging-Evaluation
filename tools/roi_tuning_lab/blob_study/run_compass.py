# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
import sys, time, pickle
sys.path.insert(0, r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad")
from common import Lattice, OUT, RoiTuningTask, load, make_request, np, snapshot
from dataclasses import replace
from lspr_imaging_app.analysis.roi_tuning_search import CompassSettings
from lspr_imaging_app.analysis.roi_tuning_objectives import rank


def main():
    name = sys.argv[1]; ids = eval(sys.argv[2]); pitch = float(sys.argv[3])
    ds, m, inner = load()
    req = replace(make_request(ds, inner, ids, Lattice(5, pitch)), search=CompassSettings.for_pitch(pitch, max_range_px=16.0))
    snap = snapshot(inner, req)
    task = RoiTuningTask(helper_process=False)
    series = []
    t0 = time.perf_counter()
    task._emit_progress = lambda f, msg: series.append((time.perf_counter() - t0, float(f), msg))
    result = task._scan_and_fit(snap, req, 4, None)
    total = time.perf_counter() - t0
    print("compass run: %.1f s, %s" % (total, type(result).__name__), flush=True)
    mx = result.matrix
    rk = rank(result.objectives, "snr_smooth")
    picks = rk.best_offsets
    pickle.dump({"roi_ids": mx.roi_ids, "picks": picks, "visited": mx.visited.sum(axis=0), "series": series, "total": total, "passes": None}, open(OUT / f"compass_{name}.pkl", "wb"))
    print("positions per ROI: mean %.1f; ROIs moved: %d/%d; mean |pick| %.2f px" % (mx.visited.sum(axis=0).mean(), int(rk.moves.sum()), len(rk.moves), np.hypot(*picks.T).mean()))


if __name__ == "__main__":
    main()
