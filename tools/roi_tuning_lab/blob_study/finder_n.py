# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""N: an edge-based centre (circle fitted to the blob's edge) vs the scan optimum; and does Find*'s offset depend on the seed's size?"""
import sys, pickle
sys.path.insert(0, r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad")
from common import BASE, OUT, load, np
from scipy import ndimage
from finder_i import mean_images, local_contrast, WL
from lspr_imaging_app.image_tools.chromatic.affine import apply_affine_to_points
from lspr_imaging_app.roi.array_finder import FinderSeed, FinderSettings, find_candidates, build_array

ANG = np.linspace(0, 2 * np.pi, 72, endpoint=False)
RAD = np.arange(17.0, 22.01, 0.5)
OFF = np.arange(-3.0, 3.01, 0.25)


def est_edge_circle(C, fx, fy):
    """Centre of the circle (radius free, 17-22 px) on which the inward gradient of the contrast is largest: it follows the blob's *edge*, so a tilted plateau does not move it."""
    S = ndimage.gaussian_filter(np.nan_to_num(C, nan=0.0), 1.0)
    gy, gx = np.gradient(S)
    cos, sin = np.cos(ANG), np.sin(ANG)
    h = S.shape[0] // 2
    best = np.full((len(OFF), len(OFF)), -np.inf)
    arg_r = np.zeros_like(best)
    for a, dy in enumerate(OFF):
        for b, dx in enumerate(OFF):
            px = (fx + dx) + RAD[:, None] * cos[None, :] + h       # [R, A] sample points (array index coordinates)
            py = (fy + dy) + RAD[:, None] * sin[None, :] + h
            gxs = ndimage.map_coordinates(gx, [py.ravel(), px.ravel()], order=1).reshape(px.shape)
            gys = ndimage.map_coordinates(gy, [py.ravel(), px.ravel()], order=1).reshape(px.shape)
            inward = -(gxs * cos[None, :] + gys * sin[None, :])      # gradient of C pointing toward the centre
            score = inward.mean(axis=1)
            k = int(np.argmax(score))
            best[a, b], arg_r[a, b] = score[k], RAD[k]
    a, b = np.unravel_index(np.argmax(best), best.shape)
    a, b = int(np.clip(a, 1, len(OFF) - 2)), int(np.clip(b, 1, len(OFF) - 2))
    def top(v0, v1, v2):
        den = v0 - 2 * v1 + v2
        return 0.0 if abs(den) < 1e-15 else 0.5 * (v0 - v2) / den
    return OFF[b] + top(best[a, b - 1], best[a, b], best[a, b + 1]) * 0.25, OFF[a] + top(best[a - 1, b], best[a, b], best[a + 1, b]) * 0.25, arg_r[a, b]


def main():
    ds, m, inner = load()
    rois = [r for r in inner.roi_toolbox.rois() if r.role == "sample"]
    spectral = {int(c) for c in inner.dataset.spectral_cubes()}
    cubes = [c for c in range(BASE[0], BASE[1] + 1) if c in spectral][::3]
    aff = inner.chromatic.affine_for((cubes[0], WL))
    xy = np.array([[r.center_x, r.center_y] for r in rois])
    mapped = apply_affine_to_points(xy, aff)
    ids = [r.area_roi_id for r in rois]
    a, b = mean_images(ds, inner, cubes)
    out = {}
    for tag, img in (("full", 0.5 * (a + b)), ("A", a), ("B", b)):
        res = []
        for (cx, cy) in mapped:
            C, fx, fy, xx, yy = local_contrast(img, cx, cy, half=64)
            res.append(est_edge_circle(C, fx, fy))
        out[tag] = np.array(res)
        print(tag, "edge circle done", flush=True)
    pickle.dump(out, open(OUT / "edge_n.pkl", "wb"))
    E = out["full"]
    d = (out["A"][:, :2] - out["B"][:, :2]) / np.sqrt(2)
    print(f"\nedge-circle centre, 160 ROIs: blob - ROI mean ({E[:, 0].mean():+.3f}, {E[:, 1].mean():+.3f}), scatter ({E[:, 0].std():.3f}, {E[:, 1].std():.3f}), radius {E[:, 2].mean():.2f} px (sd {E[:, 2].std():.2f}); repeatability between cube halves ({d[:, 0].std():.3f}, {d[:, 1].std():.3f}) px")
    # --- Find*: does its offset depend on the seed's size?  (seed ROI 19, diameters around the blob's 39 px) ---
    i19 = ids.index(19)
    pickle.load(open(OUT / "finder_i.pkl", "rb"))
    print("\nFind* on the same image, seed = ROI 19 with a different diameter (the blob is 39.0 px across; the ROI is 37.1):")
    print("  seed diameter | blob - ROI as placed, mean over 160 spots (dx, dy) | scatter | spots placed")
    for dia in (33.0, 35.0, 37.1, 38.0, 39.0, 40.0, 41.0, 43.0):
        seed = FinderSeed(float(mapped[i19, 0]), float(mapped[i19, 1]), dia, None, None)
        s = FinderSettings()
        try:
            cand = find_candidates(0.5 * (a + b), (seed,), s)
            res = build_array(cand, s)
        except Exception as exc:
            print(f"  {dia:5.1f}         | failed: {exc}")
            continue
        found = np.full((len(rois), 2), np.nan)
        for i, (cx, cy) in enumerate(mapped):
            dd = np.hypot(res.member_xy[:, 0] - cx, res.member_xy[:, 1] - cy)
            j = int(np.argmin(dd))
            if dd[j] < 6.0:
                found[i] = res.member_xy[j] - (cx, cy)
        ok = np.isfinite(found).all(1)
        print(f"  {dia:5.1f}         | ({found[ok, 0].mean():+.3f}, {found[ok, 1].mean():+.3f})                                   | ({found[ok, 0].std():.3f}, {found[ok, 1].std():.3f}) | {ok.sum()}")


if __name__ == "__main__":
    main()
