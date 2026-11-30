# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""C: blob centroids measured in the real frames: where is each blob relative to its ROI, does it move with wavelength (chromatic), does it drift between the steps."""
import sys, time
sys.path.insert(0, r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad")
from common import BASE, OUT, SIGNAL, load, np, st
from lspr_imaging_app import plane_reader
from lspr_imaging_app.dataset import io
from lspr_imaging_app.image_tools import preprocess as pp
from lspr_imaging_app.image_tools.chromatic.affine import apply_affine_to_points

HALF = 48  # window half-size px


def centroid(window, rmax=32.0, bg_r=(38.0, 47.0)):
    """Dark-blob centroid of a mean frame window (float, centre pixel at HALF): contrast C = -log10(I / local background); returns (cx, cy, contrast_sum, second-moment radius)."""
    yy, xx = np.mgrid[-HALF:HALF + 1, -HALF:HALF + 1].astype(float)
    rr = np.hypot(xx, yy)
    bg = np.nanmedian(window[(rr >= bg_r[0]) & (rr <= bg_r[1])])
    with np.errstate(all="ignore"):
        c = -np.log10(np.clip(window, 1e-6, None) / bg)
    noise = np.nanstd(c[(rr >= bg_r[0]) & (rr <= bg_r[1])])
    c = np.nan_to_num(c, nan=0.0)
    w = np.where(rr <= rmax, np.clip(c - 1.0 * noise, 0, None), 0.0)
    s = w.sum()
    if s <= 0:
        return np.nan, np.nan, 0.0, np.nan
    cx, cy = (w * xx).sum() / s, (w * yy).sum() / s
    rad = np.sqrt((w * ((xx - cx) ** 2 + (yy - cy) ** 2)).sum() / s)
    return float(cx), float(cy), float(s), float(rad)


def main():
    ids = eval(sys.argv[1]); tag = sys.argv[2]
    ds, m, inner = load()
    geometry = inner.geometry.settings()
    records = io.dataset_record_map(inner.dataset.dataset() if hasattr(inner.dataset, "dataset") else ds)
    rois = {r.area_roi_id: r for r in inner.roi_toolbox.rois()}
    spectral = {int(c) for c in inner.dataset.spectral_cubes()}
    base = [c for c in range(BASE[0], BASE[1] + 1) if c in spectral][::3]
    sig = [c for c in range(SIGNAL[0], SIGNAL[1] + 1) if c in spectral][::2]
    wls = [w for w in st.spectral_wavelengths(inner, base[0])]
    print("cubes", len(base), len(sig), "wavelengths", wls[0], "..", wls[-1], len(wls), flush=True)
    sums = {}  # (roi, step, wl) -> [sum window, n]
    t0 = time.perf_counter()
    for step, cubes in (("base", base), ("sig", sig)):
        for c in cubes:
            for wl in wls:
                key = (c, wl)
                if key not in records:
                    continue
                aff = inner.chromatic.affine_for(key)
                raw = plane_reader.load_image_array_uncached(str(records[key].path))
                img = pp.apply_spatial_preprocessing(raw, geometry).astype(np.float64)
                if img.ndim == 3:
                    img = img[..., 0]
                padded = np.pad(img, HALF, constant_values=np.nan)
                for rid in ids:
                    r = rois[rid]
                    mx, my = apply_affine_to_points(np.array([[r.center_x, r.center_y]]), aff)[0]
                    ix, iy = int(round(mx)), int(round(my))
                    win = padded[iy: iy + 2 * HALF + 1, ix: ix + 2 * HALF + 1]  # padded by HALF: the window around (ix, iy)
                    if win.shape != (2 * HALF + 1, 2 * HALF + 1):
                        continue
                    k = (rid, step, wl)
                    if k not in sums:
                        sums[k] = [np.zeros_like(win), 0, (mx - ix, my - iy)]
                    sums[k][0] += win; sums[k][1] += 1
    print("frames read in %.0f s" % (time.perf_counter() - t0), flush=True)
    rows = {}
    for (rid, step, wl), (acc, n, frac) in sums.items():
        cx, cy, s, rad = centroid(acc / n)
        r = rois[rid]
        # centroid is relative to the integer window centre; the ROI (mapped) sits at ``frac`` from it  =>  blob - roi (px, in this frame)
        rows[(rid, step, wl)] = (cx - frac[0], cy - frac[1], s, rad)
    out = {"ids": ids, "wls": wls, "rows": rows}
    import pickle
    pickle.dump(out, open(OUT / f"blobs_{tag}.pkl", "wb"))
    # report
    print("\nROI  diam(px) rim(gap,thick) | at resonance: blob - ROI centre (dx,dy px), contrast sum, blob radius | chromatic slope (px per 100 nm) x,y | drift base->signal (dx,dy px)")
    for rid in ids:
        r = rois[rid]
        spec = np.array([rows.get((rid, "base", w), (np.nan,) * 4)[2] for w in wls])
        iw = int(np.nanargmax(spec)); wr = wls[iw]
        dx, dy, s, rad = rows[(rid, "base", wr)]
        good = [w for w, sv in zip(wls, spec) if np.isfinite(sv) and sv > 0.4 * np.nanmax(spec)]
        px = np.polyfit(good, [rows[(rid, "base", w)][0] for w in good], 1)[0] * 100 if len(good) > 3 else np.nan
        py = np.polyfit(good, [rows[(rid, "base", w)][1] for w in good], 1)[0] * 100 if len(good) > 3 else np.nan
        sd = rows.get((rid, "sig", wr), (np.nan,) * 4)
        d = getattr(r.border, "gap_px", np.nan) if getattr(r, "border", None) is not None else np.nan
        print(f"{rid:3d}  {r.shape.diameter_px:6.1f}  ({d:.1f},{getattr(r.border,'thickness_px',np.nan):.1f}) | wl {wr:5.0f}: ({dx:+5.2f},{dy:+5.2f}) c={s:6.2f} r={rad:4.1f} | ({px:+5.2f},{py:+5.2f}) | ({sd[0]-dx:+5.2f},{sd[1]-dy:+5.2f})")


if __name__ == "__main__":
    main()
