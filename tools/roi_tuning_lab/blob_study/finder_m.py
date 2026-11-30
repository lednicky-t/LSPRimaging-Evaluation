# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""M: why is Find* 1.5 px left of the other estimators on the real blobs?  Profile of the blob, and Find*'s matched filter on different contrast maps."""
import sys, pickle
sys.path.insert(0, r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad")
from common import BASE, OUT, load, np
from finder_i import mean_images, local_contrast, est_centroid, WL
from lspr_imaging_app.image_tools.chromatic.affine import apply_affine_to_points
from lspr_imaging_app.roi.array_detection import matched_filter, refine_nodes, prepare_contrast


def main():
    ds, m, inner = load()
    rois = [r for r in inner.roi_toolbox.rois() if r.role == "sample"]
    spectral = {int(c) for c in inner.dataset.spectral_cubes()}
    cubes = [c for c in range(BASE[0], BASE[1] + 1) if c in spectral][::3]
    aff = inner.chromatic.affine_for((cubes[0], WL))
    xy = np.array([[r.center_x, r.center_y] for r in rois])
    mapped = apply_affine_to_points(xy, aff)
    a, b = mean_images(ds, inner, cubes)
    img = 0.5 * (a + b)
    ids = [r.area_roi_id for r in rois]
    P = pickle.load(open(OUT / "finder_i.pkl", "rb"))
    O = {k: v for k, v in P.items()}
    rows = [ids.index(i) for i in (19, 91, 3, 123)]
    for i in rows:
        rois[i]
        cx, cy = mapped[i]
        C, fx, fy, xx, yy = local_contrast(img, cx, cy)
        # profiles through the ROI centre, averaged over +-3 px across, contrast units
        prof_x = np.nanmean(C[int(round(64 + fy)) - 3: int(round(64 + fy)) + 4, :], axis=0)
        prof_y = np.nanmean(C[:, int(round(64 + fx)) - 3: int(round(64 + fx)) + 4], axis=1)
        xs = np.arange(-64, 65) - fx
        ys = np.arange(-64, 65) - fy
        def edges(p, x):
            top = np.nanmax(p)
            half = 0.5 * top
            inside = np.flatnonzero((p >= half) & (np.abs(x) <= 40))
            # sub-pixel half-depth crossings
            i0, i1 = inside[0], inside[-1]
            l = x[i0 - 1] + (half - p[i0 - 1]) / (p[i0] - p[i0 - 1]) * (x[i0] - x[i0 - 1])
            rr = x[i1] + (p[i1] - half) / (p[i1] - p[i1 + 1]) * (x[i1 + 1] - x[i1])
            return l, rr, top
        lx, rx, tx = edges(prof_x, xs)
        ly, ry, ty = edges(prof_y, ys)
        cxm, cym = est_centroid(C, fx, fy, xx, yy)
        print(f"\nROI {ids[i]}: half-depth edges in x: {lx:+.2f} .. {rx:+.2f} (middle {(lx + rx) / 2:+.2f}, width {rx - lx:.1f}); in y: {ly:+.2f} .. {ry:+.2f} (middle {(ly + ry) / 2:+.2f}, width {ry - ly:.1f}); contrast centroid ({cxm:+.2f}, {cym:+.2f}); Find* {O['find_full'][i][0]:+.2f}, {O['find_full'][i][1]:+.2f}")
        print("   contrast along x at -26 -22 -18 -14 -10 -6 -2 +2 +6 +10 +14 +18 +22 +26 (relative to the ROI centre):")
        print("   " + " ".join(f"{prof_x[int(round(64 + fx + k))]:.3f}" for k in range(-26, 27, 4)))
        print("   mirror (+26 ... -26), i.e. the same positions mirrored: ")
        print("   " + " ".join(f"{prof_x[int(round(64 + fx - k))]:.3f}" for k in range(-26, 27, 4)))
    # the app's matched filter on different maps, for all ROIs
    radius = np.median([r.shape.diameter_px for r in rois]) / 2
    contrast_app, _ = prepare_contrast(img, radius, smooth_sigma=0.7)
    contrast_app07, _ = prepare_contrast(img, radius, smooth_sigma=0.01)
    mf = matched_filter(contrast_app, radius)
    usable = np.ones(img.shape, bool)
    cen, score = refine_nodes(mf, mapped, radius, usable)
    print("\nthe app's matched filter (disc kernel on the app's contrast map), refined from the ROI centres: blob - ROI  mean (%+.3f, %+.3f), sd (%.3f, %.3f)" % ((cen - mapped)[:, 0].mean(), (cen - mapped)[:, 1].mean(), (cen - mapped)[:, 0].std(), (cen - mapped)[:, 1].std()))
    mf2 = matched_filter(contrast_app07, radius)
    cen2, _ = refine_nodes(mf2, mapped, radius, usable)
    print("   with no smoothing of the contrast map:                                          mean (%+.3f, %+.3f)" % ((cen2 - mapped)[:, 0].mean(), (cen2 - mapped)[:, 1].mean()))
    for scale in (0.8, 0.9, 1.0, 1.1, 1.2):
        cen3, _ = refine_nodes(matched_filter(contrast_app, radius * scale), mapped, radius * scale, usable)
        print(f"   disc kernel radius x{scale:.1f}:                                                      mean ({(cen3 - mapped)[:, 0].mean():+.3f}, {(cen3 - mapped)[:, 1].mean():+.3f})")
    # contrast map symmetry: the app's contrast map around a blob
    i = ids.index(19)
    cx, cy = mapped[i]
    ix, iy = int(round(cx)), int(round(cy))
    w = contrast_app[iy - 30: iy + 31, ix - 30: ix + 31]
    prof = w[27:34, :].mean(axis=0)
    print("\napp contrast map along x through ROI 19 (-30 .. +30 step 4), and mirrored about the ROI centre:")
    print("   " + " ".join(f"{prof[30 + k]:+.3f}" for k in range(-28, 29, 4)))
    print("   " + " ".join(f"{prof[30 - k]:+.3f}" for k in range(-28, 29, 4)))


if __name__ == "__main__":
    main()
