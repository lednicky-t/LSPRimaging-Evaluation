# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""A: the real 9x9 lattice (2 px pitch): every objective's surface and best position per ROI."""
import sys
sys.path.insert(0, r"c:\Users\Admin\Documents\GitHub\LSPR-Suite\apps\LSPRi\eva\tools")
import numpy as np
import analysis_stage_timing  # puts the app sources on sys.path
assert analysis_stage_timing
from lspr_imaging_app.analysis.query import formula_values
from lspr_imaging_app.analysis.roi_tuning_objectives import smooth_noise, refine_best

name = sys.argv[1]
D = np.load(rf"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad\{name}.npz")
off = D["offsets"]; mean = D["mean"]; nvalid = D["n_valid"]; traces = D["traces"]; cubes = D["cubes"]; wl = D["wl"]
ids = D["roi_ids"]; delta = D["delta"]; noise = D["noise"]; base = D["baseline"]; sig = D["signal"]
P, C, R, W, _ = mean.shape
size = int(D["size"]); pitch = float(D["pitch"])
centre = int(np.flatnonzero((off == 0).all(axis=1))[0])
bmask = np.isin(cubes, base)
print(f"{name}: {R} ROIs, {P} positions ({size}x{size} at {pitch} px), {C} cubes, {W} wavelengths, baseline {bmask.sum()} cubes")

# amplitude of the ROI spectrum (absorbance, mean over baseline cubes): std over wavelength = offset-free amplitude
absorb = formula_values(mean[..., 0], mean[..., 1], "absorbance")           # [P, C, R, W]
spec = np.nanmean(absorb[:, bmask], axis=1)                                   # [P, R, W]
amp = np.nanstd(spec, axis=2)                                                 # [P, R]
p2p = np.nanmax(spec, axis=2) - np.nanmin(spec, axis=2)
nsample = np.nanmean(nvalid[:, bmask][..., 0].astype(float), axis=(1, 3))   # [P, R] sample pixels counted
snr_raw = np.abs(delta) / noise
snr_smooth = np.full_like(snr_raw, np.nan)
sm = smooth_noise(off, noise)
np.divide(np.abs(delta), sm, out=snr_smooth, where=np.isfinite(sm) & (sm > 0))
OBJ = {"snr_smooth": snr_smooth, "snr_raw": snr_raw, "|delta|": np.abs(delta), "-noise": -noise, "amp": amp, "amp*sqrtN": amp * np.sqrt(nsample)}

# check: my offline delta/noise vs the traces (delta = mean signal - mean baseline of the trace)
smask = np.isin(cubes, sig)
d_re = np.nanmean(traces[:, :, smask], axis=2) - np.nanmean(traces[:, :, bmask], axis=2)
print("check delta (app) vs delta (from saved traces): max abs diff %.2e nm" % np.nanmax(np.abs(np.abs(d_re) - np.abs(delta))))
print("typical: delta %.2f nm, noise %.3f nm, spectrum amplitude (std over wl) %.3f A, sample pixels %.0f" % (np.nanmedian(np.abs(delta[centre])), np.nanmedian(noise[centre]), np.nanmedian(amp[centre]), np.nanmedian(nsample[centre])))

def best_of(v):
    v = np.where(np.isfinite(v), v, -np.inf)
    return np.argmax(v, axis=0)

print("\nBest position (dx,dy px) per ROI and objective (grid argmax; '~' = after the quadratic refinement of the app):")
hdr = "roi  " + "  ".join(f"{k:>13s}" for k in OBJ)
print(hdr)
best = {k: best_of(v) for k, v in OBJ.items()}
ref = {k: refine_best(np.where(np.isfinite(v), v, -np.inf), best[k], size, pitch) for k, v in OBJ.items()}
for j in range(R):
    cells = []
    for k in OBJ:
        o = off[best[k][j]] + ref[k][j]
        cells.append(f"({o[0]:+5.1f},{o[1]:+5.1f})")
    print(f"{ids[j]:3d}  " + "  ".join(f"{c:>13s}" for c in cells))

print("\nAcross ROIs, per objective: mean offset vector (common direction), mean |offset|, RMS scatter around the mean vector, ROIs at the lattice edge:")
for k in OBJ:
    o = np.array([off[best[k][j]] + ref[k][j] for j in range(R)])
    mv = o.mean(axis=0)
    edge = sum(1 for j in range(R) if (abs(off[best[k][j]]) == (size // 2) * pitch).any())
    print(f"  {k:>11s}: mean ({mv[0]:+5.2f},{mv[1]:+5.2f}) px  mean|off| {np.hypot(*o.T).mean():4.1f}  scatter {np.sqrt(((o - mv) ** 2).sum(axis=1).mean()):4.1f}  edge {edge}/{R}")

print("\nHow flat is each objective near its best? (share of lattice positions within 5 % / 10 % of the best value, then the radius of those positions around the best, px; median over ROIs)")
for k, v in OBJ.items():
    if k == "-noise":
        continue
    sh5, sh10, rad5 = [], [], []
    for j in range(R):
        col = v[:, j]
        b = np.nanmax(col)
        within5 = col >= 0.95 * b
        within10 = col >= 0.90 * b
        sh5.append(within5.mean()); sh10.append(within10.mean())
        rad5.append(np.hypot(*(off[within5] - off[np.nanargmax(col)]).T).max() if within5.sum() > 1 else 0)
    print(f"  {k:>11s}: within 5 %: {100*np.median(sh5):4.0f} % of positions, within 10 %: {100*np.median(sh10):4.0f} %, extent of the 5 % plateau {np.median(rad5):4.1f} px")

print("\nIs delta (nm) really independent of how much blob is in the disc? Over each ROI's lattice:")
dd = np.abs(delta)
rel = (dd.max(axis=0) - dd.min(axis=0)) / dd[centre]
rel44 = []
inner = (np.abs(off) <= 4.01).all(axis=1)
for j in range(R):
    rel44.append((dd[inner, j].max() - dd[inner, j].min()) / dd[centre, j])
print(f"  full +-8 px: delta range / centre delta: median {100*np.median(rel):.1f} %; within +-4 px: median {100*np.median(rel44):.1f} %")
cc = [np.corrcoef(amp[:, j], dd[:, j])[0, 1] for j in range(R)]
print(f"  correlation of delta with the spectrum amplitude over the lattice, per ROI: median {np.median(cc):+.2f} (range {np.min(cc):+.2f}..{np.max(cc):+.2f})  [0 = delta does not follow the amount of blob]")
gx = [np.polyfit(off[inner, 0], dd[inner, j] / dd[centre, j], 1)[0] * 100 for j in range(R)]
gy = [np.polyfit(off[inner, 1], dd[inner, j] / dd[centre, j], 1)[0] * 100 for j in range(R)]
print(f"  delta gradient inside +-4 px, % per px: x median {np.median(gx):+.2f} (same sign for {sum(np.sign(gx)==np.sign(np.median(gx)))}/{R}), y median {np.median(gy):+.2f} (same sign for {sum(np.sign(gy)==np.sign(np.median(gy)))}/{R})")
print("\nGain of the best position over the centre (each objective measured on itself, grid):")
for k, v in OBJ.items():
    if k == "-noise":
        continue
    g = [(v[best[k][j], j] - v[centre, j]) / abs(v[centre, j]) * 100 for j in range(R)]
    print(f"  {k:>11s}: median {np.median(g):+5.1f} %, max {np.max(g):+5.1f} %, ROIs that would move: {sum(best[k][j] != centre for j in range(R))}/{R}")
