# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""H: how fast does S/N degrade with the distance of the disc from its blob (both wide-scan ROIs, all directions)?"""
import sys
sys.path.insert(0, r"c:\Users\Admin\Documents\GitHub\LSPR-Suite\apps\LSPRi\eva\tools")
import numpy as np
import analysis_stage_timing  # puts the app sources on sys.path
assert analysis_stage_timing
from lspr_imaging_app.analysis.query import formula_values

SP = r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad"
D = np.load(rf"{SP}\wide2.npz")
off, mean, cubes, delta, noise = D["offsets"], D["mean"], D["cubes"], D["delta"], D["noise"]
bm = np.isin(cubes, D["baseline"])
P, _, R = mean.shape[:3]
centre = int(np.flatnonzero((off == 0).all(axis=1))[0])
absorb = formula_values(mean[..., 0], mean[..., 1], "absorbance")
spec = np.nanmean(absorb[:, bm], axis=1)
amp = np.nanstd(spec, axis=2)  # [P, R]
snr = np.abs(delta) / noise
r = np.hypot(*off.T)
print("distance of the disc from its blob (px, any direction), both ROIs pooled; every number relative to the centre position")
print("  r bin (px)   | n  | amplitude (mean, sd) | S/N (median, 16-84 %) | noise(nm) x amplitude / centre (median)")
for lo, hi in [(0, 1), (3, 5), (5, 7), (7, 9), (11, 13), (15, 17), (19, 21), (23, 25)]:
    s = (r >= lo) & (r < hi)
    a = (amp[s] / amp[centre]).ravel()
    q = (snr[s] / snr[centre]).ravel()
    nm = (noise[s] * amp[s] / (noise[centre] * amp[centre])).ravel()
    print(f"  {lo:2d} - {hi:2d}      | {s.sum() * R:3d}| {np.nanmean(a):6.2f}  {np.nanstd(a):5.2f}      | {np.nanmedian(q):6.2f}  ({np.nanpercentile(q, 16):5.2f}-{np.nanpercentile(q, 84):5.2f})   | {np.nanmedian(nm):5.2f}")
# per-px loss near the centre along x and y separately
for j in range(R):
    for axis, name in ((0, "x"), (1, "y")):
        line = [(off[p, axis], amp[p, j] / amp[centre, j], snr[p, j] / snr[centre, j]) for p in range(P) if off[p, 1 - axis] == 0 and abs(off[p, axis]) <= 12]
        line.sort()
        print(f"ROI {int(D['roi_ids'][j])} along {name}: " + "  ".join(f"{int(o):+d}:{a:.2f}/{q:.2f}" for o, a, q in line))
print("(each cell: offset px : relative amplitude / relative S/N)")
