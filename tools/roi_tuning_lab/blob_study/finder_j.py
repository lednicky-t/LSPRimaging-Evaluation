# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""J: compare the estimators (positions relative to the ROIs as placed, px) and their repeatability, on all 160 ROIs."""
import pickle
import numpy as np

SP = r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad"
O = pickle.load(open(rf"{SP}\finder_i.pkl", "rb"))
ids = np.array(O["roi_id"])
est = {"image centroid": "centroid", "image overlap (disc - ring)": "overlap", "Find* (app)": "find"}
print("position of the blob minus the ROI as placed (px), 160 ROIs, mean image of 19 baseline cubes at 580 nm")
print("estimator                     | mean dx, dy        | scatter (sd) dx, dy | repeatability: sd of (half A - half B)/sqrt2 : dx, dy | valid")
res = {}
for label, key in est.items():
    F, A, B = O[key + "_full"], O[key + "_A"], O[key + "_B"]
    ok = np.isfinite(F).all(axis=1) & np.isfinite(A).all(axis=1) & np.isfinite(B).all(axis=1)
    res[key] = F
    d = (A[ok] - B[ok]) / np.sqrt(2)
    print(f"{label:29s} | ({F[ok, 0].mean():+.3f}, {F[ok, 1].mean():+.3f}) | ({F[ok, 0].std():.3f}, {F[ok, 1].std():.3f})      | ({d[:, 0].std():.3f}, {d[:, 1].std():.3f})                                         | {ok.sum()}")
print("\npairwise: RMS distance between two estimators' positions (px) [after removing nothing]; and after removing each one's mean offset")
keys = list(est.values())
for i, a in enumerate(keys):
    for b in keys[i + 1:]:
        ok = np.isfinite(res[a]).all(1) & np.isfinite(res[b]).all(1)
        dd = res[a][ok] - res[b][ok]
        print(f"  {a:9s} vs {b:9s}: RMS {np.sqrt((dd ** 2).sum(1).mean()):.3f} px; mean difference ({dd[:, 0].mean():+.3f}, {dd[:, 1].mean():+.3f}); scatter of the difference {np.sqrt(((dd - dd.mean(0)) ** 2).sum(1).mean()):.3f} px")

# lattice test: do the blobs sit on a lattice better than the ROIs do?
mapped = O["mapped"]
def lattice_residual(P):
    # integer node indices from the dominant spacing: fit by least squares on rounded indices of a 2-vector lattice found from the ROIs as placed
    np.array([80.0, 0.0]); np.array([0.0, 80.0])
    return None
ref = mapped
for label, key in est.items():
    P = ref + res[key]
    ok = np.isfinite(P).all(1)
    # fit a lattice by regressing positions on (col, row) with the indices taken from the ROIs as placed (rounded in units of the median spacing)
    x0, y0 = ref[:, 0].min(), ref[:, 1].min()
    # nearest-neighbour spacing in x and y from the ROIs
    sx = np.median(np.diff(np.unique(np.round(ref[:, 0] / 10) * 10)))
    col = np.round((ref[:, 0] - x0) / 80.0)
    row = np.round((ref[:, 1] - y0) / 80.0)
    A = np.column_stack([np.ones(len(P)), col, row])
    cx, *_ = np.linalg.lstsq(A[ok], P[ok, 0], rcond=None)
    cy, *_ = np.linalg.lstsq(A[ok], P[ok, 1], rcond=None)
    r = np.column_stack([P[ok, 0] - A[ok] @ cx, P[ok, 1] - A[ok] @ cy])
    print(f"  lattice fit residual of {label:29s}: RMS {np.sqrt((r ** 2).sum(1).mean()):.3f} px (2 vectors + origin; a regular array should leave only the position noise)")
P = ref
x0, y0 = ref[:, 0].min(), ref[:, 1].min()
col = np.round((ref[:, 0] - x0) / 80.0); row = np.round((ref[:, 1] - y0) / 80.0)
A = np.column_stack([np.ones(len(P)), col, row])
cx, *_ = np.linalg.lstsq(A, P[:, 0], rcond=None); cy, *_ = np.linalg.lstsq(A, P[:, 1], rcond=None)
r = np.column_stack([P[:, 0] - A @ cx, P[:, 1] - A @ cy])
print(f"  lattice fit residual of the ROIs as placed:               RMS {np.sqrt((r ** 2).sum(1).mean()):.3f} px;  pitch x {cx[1]:.3f}, y {cy[2]:.3f} px;  array {int(col.max()) + 1} x {int(row.max()) + 1}")

# does the offset of the blob depend on the place in the field? (drift of the pitch)
for label, key in est.items():
    F = res[key]
    ok = np.isfinite(F).all(1)
    X = np.column_stack([np.ones(ok.sum()), (mapped[ok, 0] - mapped[:, 0].mean()) / 1000, (mapped[ok, 1] - mapped[:, 1].mean()) / 1000])
    bx, *_ = np.linalg.lstsq(X, F[ok, 0], rcond=None)
    by, *_ = np.linalg.lstsq(X, F[ok, 1], rcond=None)
    print(f"  offset vs place in the field, {label:29s}: dx = {bx[0]:+.3f} {bx[1]:+.3f}*X {bx[2]:+.3f}*Y ; dy = {by[0]:+.3f} {by[1]:+.3f}*X {by[2]:+.3f}*Y   (X, Y in 1000 px from the field centre)")
