# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
import pickle, numpy as np
SP = r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad"
C = pickle.load(open(rf"{SP}\compass_lbl40.pkl", "rb")); B = pickle.load(open(rf"{SP}\blobs_lbl40.pkl", "rb"))
ids = [int(r) for r in C["roi_ids"]]
rows = B["rows"]
img = []
for rid in ids:
    spec = np.array([rows.get((rid, "base", w), (np.nan,) * 4)[2] for w in B["wls"]])
    wr = B["wls"][int(np.nanargmax(spec))]
    img.append(rows[(rid, "base", wr)][:2])
img = np.array(img); pk = C["picks"]
print("compass picks vs the blob (px): RMS distance of the pick from the image centroid %.2f px; of the current centre %.2f px" % (np.sqrt(((pk - img) ** 2).sum(1).mean()), np.sqrt((img ** 2).sum(1).mean())))
d = np.hypot(*(pk - img).T)
print("   distance pick-to-blob: median %.1f, 90th pct %.1f, max %.1f px;  blob diameter ~36 px;  ROIs more than 2 px off the blob: %d/40, more than 4 px: %d/40" % (np.median(d), np.percentile(d, 90), d.max(), (d > 2).sum(), (d > 4).sum()))
print("   mean pick vector (%.2f, %.2f) px (common direction would show here)" % tuple(pk.mean(0)))

# progress bar of the real run: what ETA would the indicator have shown?
s = np.array([(t, f) for t, f, m in C["series"]]); total = C["total"]
print("\nProgress bar on the real run (%d reports, %.0f s total):" % (len(s), total))
print("  time share | bar says | ETA shown (s) | true remaining (s) | total predicted at that moment vs true")
for share in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
    i = int(np.argmin(np.abs(s[:, 0] - share * total)))
    t, f = s[i]
    eta = t * (1 - f) / f if f > 0 else np.nan
    print(f"  {t/total:6.2f}     | {f:6.3f}   | {eta:8.0f}      | {total - t:8.0f}         | {100*(t+eta)/total:5.0f} %")
msgs = [m for t, f, m in C["series"]]
firsts = {}
for t, f, m in C["series"]:
    key = m.split(":")[1].strip().split(",")[0] if ":" in m else m
    pass_label = m.split(":")[0]
    firsts.setdefault(pass_label, (t, f))
print("  pass starts (time, bar):", [(k.replace('Searching, ', ''), round(v[0]), round(v[1], 2)) for k, v in firsts.items()])
mono = all(b[1] >= a[1] - 1e-12 for a, b in zip(s, s[1:]))
print("  bar never goes back:", mono)
