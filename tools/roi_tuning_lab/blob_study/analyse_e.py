# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""E: consequences. (1) what the S/N pick costs in blob overlap, (2) a move threshold judged on held-out data, (3) amplitude optimum vs image centroid."""
import pickle
_B = open(__file__.replace('analyse_e.py', 'analyse_b.py'), encoding='utf-8').read().split('for kind in')[0].replace('name = sys.argv[1]', "name = 'lbl40'")
_ns = {'__name__': 'analyse_b_setup'}
exec(compile(_B, 'analyse_b.py', 'exec'), _ns)  # the set-up of analyse_b (data, objectives_on, halves, ...), without its report
D = _ns['D']
R = _ns['R']
SP = _ns['SP']
argbest = _ns['argbest']
base = _ns['base']
centre = _ns['centre']
cubes = _ns['cubes']
halves = _ns['halves']
ids = _ns['ids']
np = _ns['np']
objectives_on = _ns['objectives_on']
off = _ns['off']
sig = _ns['sig']
from lspr_imaging_app.analysis.roi_tuning_objectives import refine_best
size = int(D["size"]); pitch = float(D["pitch"])

# (1) amplitude lost at the S/N pick (full data)
full_b = np.isin(cubes, base); full_s = np.isin(cubes, sig)
F = objectives_on(full_b, full_s)
pick = argbest(F["snr_smooth"])
loss = np.array([1 - F["amp"][pick[j], j] / F["amp"][centre, j] for j in range(R)]) * 100
dist = np.hypot(*off[pick].T)
print(f"(1) S/N pick vs the blob ({R} ROIs, 2 px grid): moved ROIs {int((pick != centre).sum())}/{R}; median move {np.median(dist[pick != centre]):.1f} px, 90th pct {np.percentile(dist, 90):.1f} px, max {dist.max():.1f} px")
print(f"    spectrum amplitude (= how much blob the disc covers) lost at the S/N pick: median {np.median(loss):.1f} %, 90th pct {np.percentile(loss, 90):.1f} %, max {loss.max():.1f} %  (amplitude is a bowl: this is overlap given up)")
sn_gain = np.array([(F['snr_smooth'][pick[j], j] / F['snr_smooth'][centre, j] - 1) * 100 for j in range(R)])
print(f"    S/N gain claimed in-sample: median {np.median(sn_gain):.1f} %, 90th pct {np.percentile(sn_gain, 90):.1f} %")

# (2) a move threshold, evaluated on held-out data
print("\n(2) rule 'move only if the S/N gain on the data used for the pick exceeds t' -> held-out S/N change on the other half, averaged over ALL ROIs (unmoved = 0), and moved share")
print("    t       | contiguous halves (A->B and B->A pooled)          | interleaved halves")
for t in (0, 2.5, 5, 10, 15, 20):
    cells = []
    for kind in ("contiguous", "interleaved"):
        (ba, sa), (bb, sb) = halves(kind)
        A, B = objectives_on(ba, sa), objectives_on(bb, sb)
        got, moved, n = [], 0, 0
        for X, Y in ((A, B), (B, A)):
            p = argbest(X["snr_smooth"])
            for j in range(R):
                n += 1
                g = (X["snr_smooth"][p[j], j] / X["snr_smooth"][centre, j] - 1) * 100
                if p[j] != centre and g > t:
                    moved += 1
                    got.append((Y["snr_smooth"][p[j], j] / Y["snr_smooth"][centre, j] - 1) * 100)
                else:
                    got.append(0.0)
        cells.append(f"mean held-out change {np.mean(got):+5.2f} %, moved {100 * moved / n:3.0f} %, worst {np.min(got):+6.1f} %")
    print(f"    t={t:4.1f} % | {cells[0]} | {cells[1]}")

# (3) amplitude optimum vs image centroid (per ROI)
B_ = pickle.load(open(rf"{SP}\blobs_lbl40.pkl", "rb"))
rows = B_["rows"]
img = {}
for rid in ids:
    spec = np.array([rows.get((int(rid), "base", w), (np.nan,) * 4)[2] for w in B_["wls"]])
    wr = B_["wls"][int(np.nanargmax(spec))]
    img[int(rid)] = rows[(int(rid), "base", wr)][:2]
ampn = F["amp*sqrtN"]
best_a = argbest(ampn)
ref = refine_best(np.where(np.isfinite(ampn), ampn, -np.inf), best_a, size, pitch)
a_off = np.array([off[best_a[j]] + ref[j] for j in range(R)])
i_off = np.array([img[int(r)] for r in ids])
print("\n(3) where is the blob? (px, blob minus current ROI centre)")
print(f"    image centroid (frames):     mean ({i_off[:,0].mean():+.2f},{i_off[:,1].mean():+.2f}), scatter ({i_off[:,0].std():.2f},{i_off[:,1].std():.2f})")
print(f"    amplitude x sqrtN optimum:   mean ({a_off[:,0].mean():+.2f},{a_off[:,1].mean():+.2f}), scatter ({a_off[:,0].std():.2f},{a_off[:,1].std():.2f})")
print(f"    per-ROI agreement: correlation x {np.corrcoef(i_off[:,0], a_off[:,0])[0,1]:+.2f}, y {np.corrcoef(i_off[:,1], a_off[:,1])[0,1]:+.2f}; RMS difference {np.sqrt(((i_off - a_off) ** 2).sum(axis=1).mean()):.2f} px")
sn_off = off[pick]
print(f"    S/N pick vs image centroid:  RMS distance {np.sqrt(((i_off - sn_off) ** 2).sum(axis=1).mean()):.2f} px   (centre vs image centroid: {np.sqrt((i_off ** 2).sum(axis=1).mean()):.2f} px)")
# (4) is the |delta| landscape local? direction of the delta gradient vs position in the field
xy = D["roi_xy"]
dd = np.abs(F["|delta|"])
inner = (np.abs(off) <= 4.01).all(axis=1)
gx = np.array([np.polyfit(off[inner, 0], dd[inner, j] / dd[centre, j], 1)[0] for j in range(R)]) * 100
gy = np.array([np.polyfit(off[inner, 1], dd[inner, j] / dd[centre, j], 1)[0] for j in range(R)]) * 100
print("\n(4) delta gradient inside +-4 px (%% per px) vs the ROI's place in the field: correlation of gx with x %+.2f, y %+.2f; of gy with x %+.2f, y %+.2f" % (
    np.corrcoef(gx, xy[:, 0])[0, 1], np.corrcoef(gx, xy[:, 1])[0, 1], np.corrcoef(gy, xy[:, 0])[0, 1], np.corrcoef(gy, xy[:, 1])[0, 1]))
print("    gradient magnitude median %.2f %%/px; direction agrees (same sign) for x: %d/%d, y: %d/%d" % (np.median(np.hypot(gx, gy)), (np.sign(gx) == np.sign(np.median(gx))).sum(), R, (np.sign(gy) == np.sign(np.median(gy))).sum(), R))
