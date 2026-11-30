# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""P: where does Find*'s offset enter? (a) synthetic flat-top discs WITH a plateau tilt, (b) on the real image: the refined seed centre vs the blob's edge-circle centre, per seed diameter."""
import sys, pickle
sys.path.insert(0, r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad")
from common import BASE, OUT, load, np
from finder_i import mean_images, WL
from lspr_imaging_app.image_tools.chromatic.affine import apply_affine_to_points
from lspr_imaging_app.roi.array_finder import FinderSeed, FinderSettings, find_candidates, build_array, _refined
from lspr_imaging_app.roi.array_detection import matched_filter, refine_nodes, prepare_contrast

rng = np.random.default_rng(7)


def render(h, w, centres, radius, tilt=0.0, edge=1.0, depth=0.32, noise=0.003, bg_slope=0.0):
    yy, xx = np.mgrid[0:h, 0:w].astype(float)
    img = 1.0 + bg_slope * (xx - w / 2) / w
    for cx, cy in centres:
        d = np.hypot(xx - cx, yy - cy)
        local = depth * (1.0 - tilt * (xx - cx) / 39.0)          # plateau deeper on the left when tilt > 0 (as the real blobs: 0.328 left, 0.317 right)
        img = img * (1.0 - local / (1.0 + np.exp(np.clip((d - radius) / edge, -50, 50))))
    return (img + rng.normal(0, noise, img.shape)).astype(np.float32)


def main():
    print("(a) synthetic flat-top discs (39 px, edge 4 px) with a plateau tilt; Find* error of the found centres (mean dx, dy) by seed diameter")
    truth = np.array([(70.3 + c * 80.0, 70.6 + r * 80.0) for r in range(5) for c in range(7)])
    print("  tilt (plateau change across the blob) | seed 33 | 35 | 37.1 | 39 | 41 | 43")
    for tilt in (0.0, 0.035, 0.07):
        cells = []
        img = render(520, 700, truth, 19.5, tilt=tilt)
        for dia in (33.0, 35.0, 37.1, 39.0, 41.0, 43.0):
            seed = FinderSeed(float(truth[8, 0] + 0.6), float(truth[8, 1] - 0.5), dia, None, None)
            s = FinderSettings()
            res = build_array(find_candidates(img, (seed,), s), s)
            err = np.array([p - truth[int(np.argmin(np.hypot(*(truth - p).T)))] for p in res.member_xy])
            cells.append(f"({err[:, 0].mean():+.2f},{err[:, 1].mean():+.2f})")
        print(f"  {tilt * 100:4.1f} %                                | " + " | ".join(cells))

    ds, m, inner = load()
    rois = [r for r in inner.roi_toolbox.rois() if r.role == "sample"]
    spectral = {int(c) for c in inner.dataset.spectral_cubes()}
    cubes = [c for c in range(BASE[0], BASE[1] + 1) if c in spectral][::3]
    aff = inner.chromatic.affine_for((cubes[0], WL))
    mapped = apply_affine_to_points(np.array([[r.center_x, r.center_y] for r in rois]), aff)
    ids = [r.area_roi_id for r in rois]
    a, b = mean_images(ds, inner, cubes)
    img = 0.5 * (a + b)
    E = pickle.load(open(OUT / "edge_n.pkl", "rb"))["full"]
    i19 = ids.index(19)
    truth19 = mapped[i19] + E[i19, :2]
    contrast, _ = prepare_contrast(img, 18.5, smooth_sigma=0.7)
    usable = np.ones(img.shape, bool)
    print("\n(b) real image, ROI 19 as the seed: the seed centre after Find*'s own refinement (matched filter within half a diameter) minus the blob's edge-circle centre")
    print("  seed diameter | refined seed - blob centre (dx, dy) | score")
    for dia in (33.0, 35.0, 37.1, 38.0, 39.0, 40.0, 41.0, 43.0):
        seed = FinderSeed(float(mapped[i19, 0]), float(mapped[i19, 1]), dia, None, None)
        (rs,) = _refined((seed,), prepare_contrast(img, 0.5 * dia, smooth_sigma=0.7)[0], usable)
        mf = matched_filter(prepare_contrast(img, 0.5 * dia, smooth_sigma=0.7)[0], 0.5 * dia)
        _c, score = refine_nodes(mf, np.array([[seed.x, seed.y]]), 0.5 * dia, usable)
        print(f"  {dia:5.1f}         | ({rs.x - truth19[0]:+.3f}, {rs.y - truth19[1]:+.3f})                    | {float(score[0]):.3f}")
    print("\n(c) the matched-filter response around ROI 19's blob (kernel diameter 37.1): response relative to its maximum, sampled every 1 px along x through the blob centre")
    mf = matched_filter(prepare_contrast(img, 18.55, smooth_sigma=0.7)[0], 18.55)
    cx, cy = int(round(truth19[0])), int(round(truth19[1]))
    row = mf[cy, cx - 4: cx + 5]
    print("   dx = -4..+4: " + " ".join(f"{v / mf[cy - 4: cy + 5, cx - 4: cx + 5].max():.4f}" for v in row))
    print("   argmax at dx =", int(np.argmax(mf[cy - 4: cy + 5, cx - 4: cx + 5].max(axis=0))) - 4, " dy =", int(np.argmax(mf[cy - 4: cy + 5, cx - 4: cx + 5].max(axis=1))) - 4)


if __name__ == "__main__":
    main()
