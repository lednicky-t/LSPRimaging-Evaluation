# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
import sys, time
sys.path.insert(0, r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad")
from common import Lattice, OUT, RoiTuningTask, load, make_request, np, snapshot


def main():
    name = sys.argv[1]
    ids = eval(sys.argv[2])
    size, pitch = int(sys.argv[3]), float(sys.argv[4])
    ds, m, inner = load()
    req = make_request(ds, inner, ids, Lattice(size, pitch))
    print("rois", req.roi_ids, "| baseline cubes", len(req.baseline_cubes), "| signal cubes", len(req.signal_cubes), "| extra", req.extra_cubes[:12], "| formula", req.formula_key, flush=True)
    print("metric:", req.metric.fit_method, "| drift anchors:", req.drift_anchors is not None, flush=True)
    snap = snapshot(inner, req)
    task = RoiTuningTask(helper_process=False)
    t = time.perf_counter()
    result = task._scan_and_fit(snap, req, 4, None)
    print("done in", round(time.perf_counter() - t, 1), "s", type(result).__name__, flush=True)
    mx = result.matrix
    np.savez(OUT / f"{name}.npz", offsets=mx.offsets, mean=mx.mean, std=mx.std, n_valid=mx.n_valid, n_nominal=mx.n_nominal, n_masked=mx.n_masked,
             traces=result.traces, roi_ids=np.array(mx.roi_ids), roi_xy=mx.roi_xy, cubes=np.array(mx.cube_indices), wl=np.array(mx.wavelength_nm),
             baseline=np.array(req.baseline_cubes), signal=np.array(req.signal_cubes), pitch=pitch, size=size,
             delta=result.objectives.delta, noise=result.objectives.noise, snr=result.objectives.snr)
    print("saved", name, "interacting pairs:", mx.interacting_pairs)


if __name__ == "__main__":
    main()
