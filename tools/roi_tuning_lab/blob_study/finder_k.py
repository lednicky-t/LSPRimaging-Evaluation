# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""K: the scan's own amplitude optimum at 0.5 px resolution vs the image estimators (centroid, disc-ring overlap, Find*), same ROIs."""
import sys, pickle
sys.path.insert(0, r"c:\Users\Admin\Documents\GitHub\LSPR-Suite\apps\LSPRi\eva\tools")
import numpy as np
import analysis_stage_timing  # puts the app sources on sys.path
assert analysis_stage_timing
from lspr_imaging_app.analysis.query import formula_values

SP = r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad"
D = np.load(rf"{SP}\fine20.npz")
O = pickle.load(open(rf"{SP}\finder_i.pkl", "rb"))
off, mean, cubes, ids = D["offsets"], D["mean"], D["cubes"], [int(r) for r in D["roi_ids"]]
bm = np.isin(cubes, D["baseline"])
nvalid = D["n_valid"]
R = len(ids)
absorb = formula_values(mean[..., 0], mean[..., 1], "absorbance")
spec = np.nanmean(absorb[:, bm], axis=1)
amp = np.nanstd(spec, axis=2)                         # [P, R]
n_sample = np.nanmean(nvalid[:, bm][..., 0].astype(float), axis=(1, 3))
centre = int(np.flatnonzero((off == 0).all(axis=1))[0])


def quad_peak(v):
    """2-D quadratic fitted to the whole 9 x 9 patch (+-2 px): the top, in px."""
    x, y = off[:, 0], off[:, 1]
    A = np.column_stack([np.ones_like(x), x, y, x * x, x * y, y * y])
    c, *_ = np.linalg.lstsq(A, v, rcond=None)
    H = np.array([[2 * c[3], c[4]], [c[4], 2 * c[5]]])
    if np.linalg.eigvalsh(H).max() >= 0:
        return np.array([np.nan, np.nan])
    return np.linalg.solve(-H, c[1:3])


def cusp_peak(v, band=0.85):
    """Centre of mass of the positions within 15 % of the top: a peak position that does not assume a parabola (the top of a disc overlap is pointed, not round)."""
    top = np.nanmax(v)
    w = np.clip((v - band * top) / (top - band * top), 0, None)
    return np.array([(w * off[:, 0]).sum() / w.sum(), (w * off[:, 1]).sum() / w.sum()])


scan_q = np.array([quad_peak(amp[:, j]) for j in range(R)])
scan_c = np.array([cusp_peak(amp[:, j]) for j in range(R)])
scan_qn = np.array([quad_peak(amp[:, j] * np.sqrt(n_sample[:, j])) for j in range(R)])
all_ids = [int(i) for i in O["roi_id"]]
sel = [all_ids.index(i) for i in ids]
print(f"The scan's amplitude optimum, 0.5 px lattice (+-2 px), {R} ROIs; position of the blob minus the ROI as placed (px)")
def row(label, P):
    ok = np.isfinite(P).all(1)
    print(f"  {label:44s}: mean ({P[ok, 0].mean():+.3f}, {P[ok, 1].mean():+.3f})  scatter ({P[ok, 0].std():.3f}, {P[ok, 1].std():.3f})  n={ok.sum()}")
row("scan: amplitude, quadratic top", scan_q)
row("scan: amplitude, centre of the top 15 %", scan_c)
row("scan: amplitude x sqrt(pixels), quadratic top", scan_qn)
for label, key in (("image centroid", "centroid"), ("image overlap (disc - ring)", "overlap"), ("Find* (app)", "find")):
    row("image: " + label, O[key + "_full"][sel])
print("\nper-ROI agreement with the scan's amplitude optimum (centre of the top 15 %): RMS distance of each image estimator from the scan optimum")
for label, key in (("image centroid", "centroid"), ("image overlap (disc - ring)", "overlap"), ("Find* (app)", "find"), ("the ROI as placed (0, 0)", None)):
    P = np.zeros((R, 2)) if key is None else O[key + "_full"][sel]
    ok = np.isfinite(P).all(1) & np.isfinite(scan_c).all(1)
    d = P[ok] - scan_c[ok]
    print(f"  {label:30s}: RMS {np.sqrt((d ** 2).sum(1).mean()):.3f} px, mean difference ({d[:, 0].mean():+.3f}, {d[:, 1].mean():+.3f}), scatter after removing the mean {np.sqrt(((d - d.mean(0)) ** 2).sum(1).mean()):.3f} px")
# what the amplitude is worth: amplitude at the placed centre, at the scan optimum, at the Find* positions (interpolated on the 0.5 px lattice by the quadratic fit)
print("\namplitude relative to the scan's best, read from a 2-D quadratic through the 9 x 9 patch (so +-0.5 px detail is smoothed):")
def amp_at(j, p):
    x, y = off[:, 0], off[:, 1]
    A = np.column_stack([np.ones_like(x), x, y, x * x, x * y, y * y])
    c, *_ = np.linalg.lstsq(A, amp[:, j], rcond=None)
    return c @ np.array([1, p[0], p[1], p[0] ** 2, p[0] * p[1], p[1] ** 2])
for label, key in (("the ROI as placed", None), ("image centroid", "centroid"), ("image overlap", "overlap"), ("Find*", "find"), ("scan optimum (quadratic)", "scan")):
    vals = []
    for k, j in enumerate(range(R)):
        p = np.zeros(2) if key is None else (scan_q[j] if key == "scan" else O[key + "_full"][sel][k])
        if np.isfinite(p).all() and np.abs(p).max() <= 2.0:
            best = max(amp_at(j, scan_q[j]) if np.isfinite(scan_q[j]).all() else amp[:, j].max(), amp[:, j].max())
            vals.append(amp_at(j, p) / best)
    print(f"  at {label:28s}: median {np.median(vals) * 100:5.1f} % of the best, 10th pct {np.percentile(vals, 10) * 100:5.1f} %  (n={len(vals)})")
