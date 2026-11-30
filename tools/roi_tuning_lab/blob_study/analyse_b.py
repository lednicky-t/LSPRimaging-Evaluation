# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""B: reproducibility. Choose the best position on one half of the cubes, read it on the other half (app's own lattice_objectives, the session's real statistics)."""
import sys, pickle
from dataclasses import replace
sys.path.insert(0, r"c:\Users\Admin\Documents\GitHub\LSPR-Suite\apps\LSPRi\eva\tools")
import numpy as np
import analysis_stage_timing  # puts the app sources on sys.path
assert analysis_stage_timing
from lspr_imaging_app.analysis.query import formula_values
from lspr_imaging_app.analysis.roi_tuning import TuningRegions, region_membership, lattice_objectives
from lspr_imaging_app.analysis.roi_tuning_objectives import smooth_noise

name = sys.argv[1]
SP = r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad"
D = np.load(rf"{SP}\{name}.npz"); Rq = pickle.load(open(rf"{SP}\req.pkl", "rb"))
off, mean, nvalid, traces, cubes, ids = D["offsets"], D["mean"], D["n_valid"], D["traces"], D["cubes"], D["roi_ids"]
base, sig = D["baseline"], D["signal"]
P, C, R, W, _ = mean.shape
centre = int(np.flatnonzero((off == 0).all(axis=1))[0])
cubes_all = Rq["cubes"]; assert tuple(cubes_all) == tuple(cubes)
# cube bookkeeping of the request (the order of the matrix)
first, last = Rq["first"], Rq["last"]
regions = TuningRegions((int(base.min()), int(base.max())), (int(sig.min()), int(sig.max())))
mem = region_membership(regions, cubes, first, last)
stats = replace(Rq["statistics"], baseline_enabled=False)
absorb = formula_values(mean[..., 0], mean[..., 1], "absorbance")
bmask_full = np.isin(cubes, base)

def objectives_on(sub_b, sub_s):
    used = mem.used.copy()
    used[0] = used[0] & sub_b
    used[1] = used[1] & sub_s
    m2 = replace(mem, used=used)
    obj = lattice_objectives(tuple(int(r) for r in ids), off, traces, m2, cubes.astype(np.float64), stats)
    sm = smooth_noise(off, obj.noise)
    snr_s = np.full_like(obj.noise, np.nan)
    np.divide(np.abs(obj.delta), sm, out=snr_s, where=np.isfinite(sm) & (sm > 0))
    spec = np.nanmean(absorb[:, sub_b], axis=1)
    amp = np.nanstd(spec, axis=2)
    n = np.nanmean(nvalid[:, sub_b][..., 0].astype(float), axis=(1, 3))
    return {"snr_smooth": snr_s, "snr_raw": np.abs(obj.delta) / obj.noise, "|delta|": np.abs(obj.delta), "amp": amp, "amp*sqrtN": amp * np.sqrt(n)}

def halves(kind):
    bi = np.flatnonzero(np.isin(cubes, base)); si = np.flatnonzero(np.isin(cubes, sig))
    out = []
    for idx in (bi, si):
        if kind == "contiguous":
            h = len(idx) // 2; a, b = idx[:h], idx[h:]
        else:
            a, b = idx[0::2], idx[1::2]
        out.append((a, b))
    def mask(sel):
        m = np.zeros(len(cubes), dtype=bool); m[sel] = True; return m
    return (mask(out[0][0]), mask(out[1][0])), (mask(out[0][1]), mask(out[1][1]))

def argbest(v):
    return np.argmax(np.where(np.isfinite(v), v, -np.inf), axis=0)

for kind in ("contiguous", "interleaved"):
    (ba, sa), (bb, sb) = halves(kind)
    A = objectives_on(ba, sa); B = objectives_on(bb, sb)
    print(f"\n=== {name}: {kind} halves (A: {ba.sum()} baseline + {sa.sum()} signal cubes, B: {bb.sum()} + {sb.sum()}) ===")
    print("objective     | distance between the best position of half A and of half B (px): median / mean | held-out gain at A's pick (read on B, vs B at the centre): median / min | regret vs B's own best: median")
    for k in A:
        pa, pb = argbest(A[k]), argbest(B[k])
        dist = np.hypot(*(off[pa] - off[pb]).T)
        gain = [(B[k][pa[j], j] - B[k][centre, j]) / abs(B[k][centre, j]) * 100 for j in range(R)]
        regret = [(np.nanmax(B[k][:, j]) - B[k][pa[j], j]) / np.nanmax(B[k][:, j]) * 100 for j in range(R)]
        print(f"  {k:>11s} | {np.median(dist):5.1f} / {dist.mean():5.1f}                                                          | {np.median(gain):+6.1f} % / {np.min(gain):+6.1f} %                                     | {np.median(regret):4.1f} %")
