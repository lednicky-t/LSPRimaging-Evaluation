# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""O: (1) Find* on synthetic flat-top discs with seeds of different size, (2) every estimator vs the scan's amplitude optimum (cone fit), amplitude / S-N cost of each position."""
import sys, pickle
sys.path.insert(0, r"c:\Users\Admin\Documents\GitHub\LSPR-Suite\apps\LSPRi\eva\tools")
import numpy as np
import analysis_stage_timing  # puts the app sources on sys.path
assert analysis_stage_timing
from scipy.optimize import least_squares
from lspr_imaging_app.analysis.query import formula_values
from lspr_imaging_app.roi.array_finder import FinderSeed, FinderSettings, find_candidates, build_array

SP = r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad"
rng = np.random.default_rng(5)

# ---------- (1) synthetic: flat-top discs like the real blobs (diameter 39, edge width ~4 px), seeds of different size ----------
def render(h, w, centres, radius, edge=1.0, depth=0.32, noise=0.003):
    yy, xx = np.mgrid[0:h, 0:w].astype(float)
    img = np.ones((h, w))
    for cx, cy in centres:
        d = np.hypot(xx - cx, yy - cy)
        img *= 1.0 - depth / (1.0 + np.exp(np.clip((d - radius) / edge, -50, 50)))
    return (img + rng.normal(0, noise, img.shape)).astype(np.float32)

print("(1) Find* on synthetic flat-top discs (diameter 39 px, edge 4 px wide, depth 0.32, no tilt), seed = a disc of the given diameter on the true centre:")
truth = np.array([(70.3 + c * 80.0, 70.6 + r * 80.0) for r in range(5) for c in range(7)])
img = render(520, 700, truth, 19.5)
print("  seed diameter | error of the found centres: mean (dx, dy) px | scatter")
for dia in (33.0, 35.0, 37.1, 38.0, 39.0, 40.0, 41.0, 43.0):
    seed = FinderSeed(float(truth[8, 0] + 0.6), float(truth[8, 1] - 0.5), dia, None, None)
    s = FinderSettings()
    res = build_array(find_candidates(img, (seed,), s), s)
    err = np.array([p - truth[int(np.argmin(np.hypot(*(truth - p).T)))] for p in res.member_xy])
    print(f"  {dia:5.1f}         | ({err[:, 0].mean():+.3f}, {err[:, 1].mean():+.3f})                            | ({err[:, 0].std():.3f}, {err[:, 1].std():.3f})")

# ---------- (2) the scan's amplitude optimum (cone fit, 0.5 px lattice, 20 ROIs) vs every estimator ----------
D = np.load(rf"{SP}\fine20.npz")
O = pickle.load(open(rf"{SP}\finder_i.pkl", "rb"))
E = pickle.load(open(rf"{SP}\edge_n.pkl", "rb"))["full"]
off, mean, cubes, ids = D["offsets"], D["mean"], D["cubes"], [int(r) for r in D["roi_ids"]]
bm = np.isin(cubes, D["baseline"])
R = len(ids)
absorb = formula_values(mean[..., 0], mean[..., 1], "absorbance")
amp = np.nanstd(np.nanmean(absorb[:, bm], axis=1), axis=2)


def fit_cone(v):
    def resid(p):
        r = np.hypot(off[:, 0] - p[0], off[:, 1] - p[1])
        return p[2] - p[3] * r - p[4] * r * r - v
    best = None
    for s0 in ((0, 0), (0.5, 0.5), (-0.5, -0.5), (0.5, -0.5), (-0.5, 0.5)):
        sol = least_squares(resid, [s0[0], s0[1], v.max(), (v.max() - v.min()) / 3.0, 0.0])
        if best is None or sol.cost < best.cost:
            best = sol
    return best.x


par = np.array([fit_cone(amp[:, j]) for j in range(R)])        # px, py, a, b, c
S = par[:, :2]
all_ids = [int(i) for i in O["roi_id"]]
sel = [all_ids.index(i) for i in ids]
est = {
    "ROI as placed": np.zeros((R, 2)),
    "edge circle (new)": E[sel][:, :2],
    "image centroid": O["centroid_full"][sel],
    "image overlap (disc-ring)": O["overlap_full"][sel],
    "Find* (seed = the ROI)": O["find_full"][sel],
}
print("\n(2) per ROI, 20 ROIs: distance from the scan's amplitude optimum (cone fit), and what the position costs in amplitude (= in S/N, which follows amplitude 1:1)")
print("  estimator                    | mean offset from scan optimum (dx, dy) | RMS distance | scatter after removing the mean | amplitude lost at that position (median / 90th pct)")
for label, P in est.items():
    ok = np.isfinite(P).all(1)
    d = P[ok] - S[ok]
    r = np.hypot(*d.T)
    lost = (par[ok, 3] * r + par[ok, 4] * r * r) / par[ok, 2] * 100
    print(f"  {label:28s} | ({d[:, 0].mean():+.3f}, {d[:, 1].mean():+.3f})                  | {np.sqrt((r ** 2).mean()):.3f} px     | {np.sqrt(((d - d.mean(0)) ** 2).sum(1).mean()):.3f} px                         | {np.median(lost):.1f} % / {np.percentile(lost, 90):.1f} %")
print(f"\n  the scan optimum itself: mean ({S[:, 0].mean():+.3f}, {S[:, 1].mean():+.3f}) relative to the placed ROIs, scatter ({S[:, 0].std():.3f}, {S[:, 1].std():.3f}); cone slope {np.median(par[:, 3] / par[:, 2]) * 100:.1f} % of the peak amplitude per px")
