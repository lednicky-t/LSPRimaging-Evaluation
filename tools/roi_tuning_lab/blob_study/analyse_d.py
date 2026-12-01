# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""D: why does |delta| rise away from the blob?  (delta vs amplitude, and the delta maps)"""
import sys
sys.path.insert(0, r"c:\Users\Admin\Documents\GitHub\LSPR-Suite\apps\LSPRi\eva\tools")
import numpy as np
import analysis_stage_timing  # puts the app sources on sys.path
assert analysis_stage_timing
from lspr_imaging_app.analysis.query import formula_values
name = sys.argv[1]
D = np.load(rf"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad\{name}.npz")
off, mean, delta, noise, cubes, base, sig, ids, wl = D["offsets"], D["mean"], D["delta"], D["noise"], D["cubes"], D["baseline"], D["signal"], D["roi_ids"], D["wl"]
P, C, R, W, _ = mean.shape
centre = int(np.flatnonzero((off == 0).all(axis=1))[0]); size = int(D["size"])
absorb = formula_values(mean[..., 0], mean[..., 1], "absorbance")
bm, sm = np.isin(cubes, base), np.isin(cubes, sig)
spec_b, spec_s = np.nanmean(absorb[:, bm], axis=1), np.nanmean(absorb[:, sm], axis=1)   # [P,R,W]
amp = np.nanstd(spec_b, axis=2)
dspec = spec_s - spec_b                                                                    # change of the spectrum between the steps [P,R,W]
# what the spectrum change looks like: project onto the template derivative (the "shift" part), a constant (offset) and a ramp (tilt)
x = (wl - wl.mean()) / (wl.max() - wl.min())
res = []
for j in range(R):
    t = spec_b[centre, j]
    dt = np.gradient(t, wl)                       # slope of the template: dA per nm
    for p in range(P):
        A = np.column_stack([dt, np.ones_like(x), x])
        coef, *_ = np.linalg.lstsq(A, dspec[p, j], rcond=None)   # shift (nm, in units of the CENTRE template slope), offset (A), tilt (A over range)
        res.append((j, p, coef[0], coef[1], coef[2], amp[p, j] / amp[centre, j], abs(delta[p, j]) / abs(delta[centre, j])))
res = np.array(res)
rel_amp, rel_delta = res[:, 5], res[:, 6]
print("delta relative to the centre vs the amount of blob in the disc (amplitude relative to the centre), all %d ROIs x %d positions:" % (R, P))
bins = [(0.0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 0.9), (0.9, 0.97), (0.97, 1.05)]
for lo, hi in bins:
    s = (rel_amp >= lo) & (rel_amp < hi)
    if s.sum():
        print(f"  amp {lo:4.2f}-{hi:4.2f}: n={s.sum():4d}  |delta|/delta0 median {np.median(rel_delta[s]):5.2f}   tilt change (A over the range) median {np.median(res[s, 4])*1e3:+7.2f} mA   offset change median {np.median(res[s, 3])*1e3:+7.2f} mA   (centre: shift {np.median(res[res[:,1]==centre,2]):.2f} nm)")
# Is the apparent shift explained by a constant tilt/offset change over a shrinking amplitude?
tilt_equiv = res[:, 4] / res[:, 5]            # tilt change relative to the amplitude at that position (dimensionless)
print("\ncorrelation over all points: |delta|/delta0 with 1/amp: %+.2f ; with tilt/amp: %+.2f ; with the tilt change alone: %+.2f" % (
    np.corrcoef(rel_delta, 1 / rel_amp)[0, 1], np.corrcoef(rel_delta, np.abs(tilt_equiv))[0, 1], np.corrcoef(rel_delta, np.abs(res[:, 4]))[0, 1]))
print("\nDelta map of ROI %d (|delta| nm; rows dy = -8 ... +8, columns dx = -8 ... +8):" % ids[2])
j = 2
print(np.round(np.abs(delta[:, j]).reshape(size, size), 2))
print("amplitude map (A):")
print(np.round(amp[:, j].reshape(size, size), 3))
