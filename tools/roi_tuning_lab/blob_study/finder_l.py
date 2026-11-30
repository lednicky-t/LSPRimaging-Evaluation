# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""L: the scan's amplitude optimum with a model of the right shape (a cone: overlap of two discs falls linearly with the distance), tested on a synthetic overlap first."""
import sys, pickle
sys.path.insert(0, r"c:\Users\Admin\Documents\GitHub\LSPR-Suite\apps\LSPRi\eva\tools")
import numpy as np
import analysis_stage_timing  # puts the app sources on sys.path
assert analysis_stage_timing
from scipy.optimize import least_squares
from lspr_imaging_app.analysis.query import formula_values

SP = r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad"
D = np.load(rf"{SP}\fine20.npz")
O = pickle.load(open(rf"{SP}\finder_i.pkl", "rb"))
off, mean, cubes, ids = D["offsets"], D["mean"], D["cubes"], [int(r) for r in D["roi_ids"]]
bm = np.isin(cubes, D["baseline"])
nvalid = D["n_valid"]
R = len(ids)
absorb = formula_values(mean[..., 0], mean[..., 1], "absorbance")
amp = np.nanstd(np.nanmean(absorb[:, bm], axis=1), axis=2)  # [P, R]
n_sample = np.nanmean(nvalid[:, bm][..., 0].astype(float), axis=(1, 3))


def fit_cone(v, x0=(0.0, 0.0)):
    """v ~ a - b*r - c*r^2, r = distance from (px, py): returns (px, py, a, b, c) and the residual rms."""
    def resid(p):
        r = np.hypot(off[:, 0] - p[0], off[:, 1] - p[1])
        return p[2] - p[3] * r - p[4] * r * r - v
    best = None
    for s in ((0, 0), (0.5, 0.5), (-0.5, -0.5), (0.5, -0.5), (-0.5, 0.5)):
        p0 = [s[0], s[1], v.max(), (v.max() - v.min()) / 3.0, 0.0]
        sol = least_squares(resid, p0)
        if best is None or sol.cost < best.cost:
            best = sol
    return best.x, np.sqrt(2 * best.cost / len(v))


# --- synthetic check of the estimator: discs of the real size, known offset, the real lattice, noise like the real amplitudes ---
rng = np.random.default_rng(1)
yy, xx = np.mgrid[-60:61, -60:61].astype(float)
def synth(dx0, dy0, rd=18.5, rb=19.6, gap=4.0, thick=6.5, sub=3):
    ((np.hypot(xx - dx0 * 0, yy) <= 0)).astype(float)  # placeholder
    blob = ((np.hypot(xx, yy) <= rb)).astype(float)
    out = []
    for dx, dy in off:
        d = np.hypot(xx - (dx0 + dx), yy - (dy0 + dy))
        disc = d <= rd
        ring = (d >= rd + gap) & (d <= rd + gap + thick)
        out.append(blob[disc].mean() - blob[ring].mean())
    return np.array(out)
errs = []
for t in range(30):
    dx0, dy0 = rng.uniform(-1.2, 1.2, 2)
    # the blob sits at the origin; the ROI is displaced by (-dx0, -dy0) => the amplitude peak is at ROI offset (+dx0, +dy0) in the lattice frame used by `off`
    v = synth(-dx0, -dy0)
    v = v + rng.normal(0, 0.002 * v.max() / 0.3, v.shape)
    p, _ = fit_cone(v)
    q = np.polyfit  # (kept for symmetry)
    errs.append((p[0] - dx0, p[1] - dy0))
errs = np.array(errs)
print(f"synthetic discs (disc 18.5, blob 19.6, ring as the real ROI), peak anywhere within +-1.2 px: cone-fit error mean ({errs[:, 0].mean():+.3f}, {errs[:, 1].mean():+.3f}) px, sd ({errs[:, 0].std():.3f}, {errs[:, 1].std():.3f}) px")

sel = [[int(i) for i in O["roi_id"]].index(i) for i in ids]
fits = {}
for label, V in (("amplitude", amp), ("amplitude x sqrt(pixels)", amp * np.sqrt(n_sample))):
    P, rms = [], []
    for j in range(R):
        p, r = fit_cone(V[:, j])
        P.append(p[:2]); rms.append(r / V[:, j].max())
    P = np.array(P)
    fits[label] = P
    print(f"scan, cone fit, {label:26s}: mean ({P[:, 0].mean():+.3f}, {P[:, 1].mean():+.3f})  scatter ({P[:, 0].std():.3f}, {P[:, 1].std():.3f})  relative fit residual {np.median(rms) * 100:.2f} %")
S = fits["amplitude"]
print("\nrelative to the scan's cone optimum (amplitude), px: image estimator minus scan optimum")
for label, key in (("the ROI as placed (0, 0)", None), ("image centroid", "centroid"), ("image overlap (disc - ring)", "overlap"), ("Find* (app)", "find")):
    P = np.zeros((R, 2)) if key is None else O[key + "_full"][sel]
    ok = np.isfinite(P).all(1)
    d = P[ok] - S[ok]
    print(f"  {label:30s}: mean difference ({d[:, 0].mean():+.3f}, {d[:, 1].mean():+.3f}); RMS distance {np.sqrt((d ** 2).sum(1).mean()):.3f} px; scatter after removing the mean {np.sqrt(((d - d.mean(0)) ** 2).sum(1).mean()):.3f} px")
