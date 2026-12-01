# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""I: Find* vs image-space overlap vs centroid vs the ROIs as placed vs the scan's amplitude optimum, on the real LbL baseline image (all ROIs).

Image = mean of 19 baseline cubes (every 3rd of 67-123) at the resonance wavelength 580 nm, processed as the scan sees it. Everything is in that frame's pixel-index coordinates;
ROI centres are carried into it by the chromatic affine, as the scan does.
"""
import sys, pickle, time
sys.path.insert(0, r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad")
from common import BASE, OUT, load, np
from lspr_imaging_app import plane_reader
from lspr_imaging_app.dataset import io
from lspr_imaging_app.image_tools import preprocess as pp
from lspr_imaging_app.image_tools.chromatic.affine import apply_affine_to_points
from lspr_imaging_app.roi.array_finder import FinderSeed, FinderSettings, find_candidates, build_array

WL = 580.0
RB = (44.0, 56.0)  # background annulus around a ROI centre (neighbours are 80 px away, their blobs start at 60)


def mean_images(ds, inner, cubes):
    geometry = inner.geometry.settings()
    records = io.dataset_record_map(ds)
    halves = [0, 0]
    n = [0, 0]
    for k, c in enumerate(cubes):
        raw = plane_reader.load_image_array_uncached(str(records[(c, WL)].path))
        img = pp.apply_spatial_preprocessing(raw, geometry).astype(np.float64)
        if img.ndim == 3:
            img = img[..., 0]
        halves[k % 2] = halves[k % 2] + img
        n[k % 2] += 1
    return halves[0] / n[0], halves[1] / n[1]


def local_contrast(img, cx, cy, half=64):
    """-log10(I / local background) in a window around (cx, cy); window origin is round(c) - half. Returns (C, fx, fy): the centre's place inside the window."""
    ix, iy = int(round(cx)), int(round(cy))
    pad = np.pad(img, half, constant_values=np.nan)
    win = pad[iy: iy + 2 * half + 1, ix: ix + 2 * half + 1]
    fx, fy = cx - ix, cy - iy
    yy, xx = np.mgrid[-half:half + 1, -half:half + 1].astype(float)
    far = np.hypot(xx - fx, yy - fy)
    bg = np.nanmedian(win[(far >= RB[0]) & (far <= RB[1])])
    with np.errstate(all="ignore"):
        C = -np.log10(np.clip(win, 1e-6, None) / bg)
    return C, fx, fy, xx, yy


def est_centroid(C, fx, fy, xx, yy, rmax=32.0):
    far = np.hypot(xx - fx, yy - fy)
    ring = (far >= RB[0]) & (far <= RB[1])
    noise = np.nanstd(C[ring])
    w = np.where((far <= rmax) & np.isfinite(C), np.clip(C - noise, 0, None), 0.0)
    s = w.sum()
    return (w * xx).sum() / s - fx, (w * yy).sum() / s - fy


def est_overlap(C, fx, fy, xx, yy, r_disc, gap, thick, span=3.0, step=0.25):
    """The image analogue of the scan's amplitude: mean contrast in the disc minus mean contrast in the ring, maximised over sub-pixel shifts of the ROI (as the scan would see it)."""
    Cn = np.nan_to_num(C, nan=0.0)
    offs = np.arange(-span, span + 1e-9, step)
    best = np.full((len(offs), len(offs)), np.nan)
    for a, dy in enumerate(offs):
        for b, dx in enumerate(offs):
            d = np.hypot(xx - (fx + dx), yy - (fy + dy))
            disc = d <= r_disc
            ring = (d >= r_disc + gap) & (d <= r_disc + gap + thick)
            best[a, b] = Cn[disc].mean() - Cn[ring].mean()
    a, b = np.unravel_index(np.nanargmax(best), best.shape)
    a, b = int(np.clip(a, 1, len(offs) - 2)), int(np.clip(b, 1, len(offs) - 2))
    # parabola through the 3 points on each axis around the maximum
    def top(v0, v1, v2):
        den = v0 - 2 * v1 + v2
        return 0.0 if abs(den) < 1e-15 else 0.5 * (v0 - v2) / den
    dx = offs[b] + top(best[a, b - 1], best[a, b], best[a, b + 1]) * step
    dy = offs[a] + top(best[a - 1, b], best[a, b], best[a + 1, b]) * step
    return dx, dy


def run_find(image, seed, settings):
    cand = find_candidates(image, (seed,), settings)
    res = build_array(cand, settings)
    return res, cand


def main():
    ds, m, inner = load()
    rois = [r for r in inner.roi_toolbox.rois() if r.role == "sample"]
    spectral = {int(c) for c in inner.dataset.spectral_cubes()}
    cubes = [c for c in range(BASE[0], BASE[1] + 1) if c in spectral][::3]
    aff = inner.chromatic.affine_for((cubes[0], WL))
    xy = np.array([[r.center_x, r.center_y] for r in rois])
    mapped = apply_affine_to_points(xy, aff)
    print("ROIs:", len(rois), "| affine at 580 nm differs from identity by", np.round(np.abs(aff - np.array([[1, 0, 0], [0, 1, 0]])).max(), 4), flush=True)
    t = time.perf_counter()
    imgA, imgB = mean_images(ds, inner, cubes)
    full = 0.5 * (imgA + imgB)
    print("images %.0f s" % (time.perf_counter() - t), flush=True)

    # --- per-ROI estimators on the whole image and on each half ---
    out = {"roi_id": [r.area_roi_id for r in rois], "mapped": mapped}
    for tag, img in (("full", full), ("A", imgA), ("B", imgB)):
        cen, ov = [], []
        for r, (cx, cy) in zip(rois, mapped):
            C, fx, fy, xx, yy = local_contrast(img, cx, cy)
            cen.append(est_centroid(C, fx, fy, xx, yy))
            gap, thick = r.border.gap_px, r.border.thickness_px
            ov.append(est_overlap(C, fx, fy, xx, yy, r.shape.diameter_px / 2, gap, thick))
        out["centroid_" + tag] = np.array(cen)
        out["overlap_" + tag] = np.array(ov)
        print(tag, "centroid and overlap estimators done", flush=True)

    # --- the app's own: matched filter + refine (what Find* uses on a seed) and Find* itself ---
    for tag, img in (("full", full), ("A", imgA), ("B", imgB)):
        seed_r = rois[[r.area_roi_id for r in rois].index(19)]
        seed = FinderSeed(float(mapped[[r.area_roi_id for r in rois].index(19), 0]), float(mapped[[r.area_roi_id for r in rois].index(19), 1]), seed_r.shape.diameter_px, None, None)
        settings = FinderSettings()
        t = time.perf_counter()
        res, cand = run_find(img, seed, settings)
        print(f"Find* on {tag}: {len(res.member_xy)} spots placed, funnel {getattr(res, 'funnel', None)}, {time.perf_counter() - t:.1f} s", flush=True)
        found = np.full((len(rois), 2), np.nan)
        for i, (cx, cy) in enumerate(mapped):
            d = np.hypot(res.member_xy[:, 0] - cx, res.member_xy[:, 1] - cy)
            j = int(np.argmin(d))
            if d[j] < 6.0:
                found[i] = res.member_xy[j] - (cx, cy)
        out["find_" + tag] = found
        if tag == "full":
            out["find_lattice"] = {"rows": getattr(res, "rows", None), "cols": getattr(res, "cols", None), "pitch": getattr(res, "pitch", None), "residual": getattr(res, "residual_px", None)}
    pickle.dump(out, open(OUT / "finder_i.pkl", "wb"))
    print("saved")


if __name__ == "__main__":
    main()
