# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""G: one ROI, a wide spread of positions (+-32 px): overlap geometry, peak shape, S/N of given cubes, shared noise."""
import sys, pickle
sys.path.insert(0, r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad")
from common import BASE, OUT, load, np
from lspr_imaging_app import plane_reader
from lspr_imaging_app.dataset import io
from lspr_imaging_app.image_tools import preprocess as pp
from lspr_imaging_app.analysis.query import formula_values
from scipy.interpolate import CubicSpline

HALF = 90
SEL = [(0, 0), (8, 0), (16, 0), (20, 0), (24, 0), (28, 0), (32, 0), (16, 16), (24, 24), (-24, 0)]


def blob_images(ids, wl=580.0):
    """Mean contrast image C = -log10(I / background) around each ROI at the resonance wavelength (baseline cubes, every 3rd), plus the ROI geometry."""
    ds, m, inner = load()
    geometry = inner.geometry.settings()
    records = io.dataset_record_map(ds)
    rois = {r.area_roi_id: r for r in inner.roi_toolbox.rois()}
    spectral = {int(c) for c in inner.dataset.spectral_cubes()}
    base = [c for c in range(BASE[0], BASE[1] + 1) if c in spectral][::3]
    acc = {rid: 0 for rid in ids}
    for c in base:
        raw = plane_reader.load_image_array_uncached(str(records[(c, wl)].path))
        img = pp.apply_spatial_preprocessing(raw, geometry).astype(np.float64)
        if img.ndim == 3:
            img = img[..., 0]
        pad = np.pad(img, HALF, constant_values=np.nan)
        for rid in ids:
            r = rois[rid]
            ix, iy = int(round(r.center_x)), int(round(r.center_y))
            acc[rid] = acc[rid] + pad[iy: iy + 2 * HALF + 1, ix: ix + 2 * HALF + 1]
    out = {}
    yy, xx = np.mgrid[-HALF:HALF + 1, -HALF:HALF + 1].astype(float)
    for rid in ids:
        r = rois[rid]
        win = acc[rid] / len(base)
        fx, fy = r.center_x - round(r.center_x), r.center_y - round(r.center_y)  # the ROI centre inside the window
        far = np.hypot(xx - fx, yy - fy)
        bg = np.nanmedian(win[(far >= 44) & (far <= 56)])
        with np.errstate(all="ignore"):
            C = -np.log10(np.clip(win, 1e-6, None) / bg)
        out[rid] = {"C": C, "fx": fx, "fy": fy, "r_disc": r.shape.diameter_px / 2, "gap": r.border.gap_px, "thick": r.border.thickness_px}
    return out


YY, XX = np.mgrid[-HALF:HALF + 1, -HALF:HALF + 1].astype(float)


def disc_ring_means(I, dx, dy):
    d = np.hypot(XX - (I["fx"] + dx), YY - (I["fy"] + dy))
    disc = d <= I["r_disc"]
    ring = (d >= I["r_disc"] + I["gap"]) & (d <= I["r_disc"] + I["gap"] + I["thick"])
    ok = np.isfinite(I["C"])
    return np.nanmean(I["C"][disc & ok]), np.nanmean(I["C"][ring & ok])


def detr(y):
    x = np.arange(len(y))
    good = np.isfinite(y)
    if good.sum() < 5:
        return np.full(len(y), np.nan)
    c = np.polyfit(x[good], y[good], 1)
    return y - np.polyval(c, x)


def main():
    D = np.load(OUT / "wide2.npz")
    ids = [int(r) for r in D["roi_ids"]]
    off, mean, traces, cubes, wl = D["offsets"], D["mean"], D["traces"], D["cubes"], D["wl"]
    nvalid = D["n_valid"]
    delta, noise = D["delta"], D["noise"]
    base = D["baseline"]
    P = len(off)
    centre = int(np.flatnonzero((off == 0).all(axis=1))[0])
    bm = np.isin(cubes, base)
    absorb = formula_values(mean[..., 0], mean[..., 1], "absorbance")  # [P, C, R, W]
    imgs = blob_images(ids)
    fine = np.linspace(wl.min(), wl.max(), 2001)

    def pos(dx, dy):
        return int(np.flatnonzero((off[:, 0] == dx) & (off[:, 1] == dy))[0])

    for j, rid in enumerate(ids):
        I = imgs[rid]
        spec = np.nanmean(absorb[:, bm, j], axis=1)  # [P, W] mean absorbance spectrum of the baseline step
        amp = np.nanstd(spec, axis=1)
        a0 = amp[centre]
        dm = np.array([disc_ring_means(I, *off[p]) for p in range(P)])
        pred = dm[:, 0] - dm[:, 1]
        ok = np.isfinite(pred) & np.isfinite(amp)
        k = np.polyfit(pred[ok], amp[ok], 1)
        r2 = np.corrcoef(pred[ok], amp[ok])[0, 1] ** 2
        print(f"\n================ ROI {rid} at ({D['roi_xy'][j][0]:.0f},{D['roi_xy'][j][1]:.0f}); disc r {I['r_disc']:.1f} px, ring {I['r_disc'] + I['gap']:.1f}-{I['r_disc'] + I['gap'] + I['thick']:.1f} px ================")
        print(f"1. GEOMETRY  measured spectrum amplitude vs the image's (mean contrast in the disc - mean contrast in the ring), {P} positions: R^2 = {r2:.3f}; amplitude = {k[0]:.3f} x image {k[1]:+.4f}")
        print("   offset (dx,dy) | disc contrast | ring contrast | image prediction (rel) | measured amplitude (rel) | measured amplitude (A)")
        for dx, dy in SEL:
            p = pos(dx, dy)
            print(f"   ({dx:+4d},{dy:+4d})     | {dm[p, 0]:11.3f}   | {dm[p, 1]:11.3f}   | {pred[p] / pred[centre]:12.2f}          | {amp[p] / a0:12.2f}             | {amp[p]:.4f}")
        # ---- 2. peak shape ----
        print("2. PEAK SHAPE  (mean absorbance spectrum of the 57 baseline cubes at that position)")
        t = spec[centre]
        print("   offset (dx,dy) | amplitude std (A) | peak top (nm) | FWHM (nm) | shape residual after free scale+offset vs the centre's (% of std) | corr with centre shape")
        for dx, dy in SEL:
            p = pos(dx, dy)
            y = spec[p]
            if not np.isfinite(y).all():
                print(f"   ({dx:+4d},{dy:+4d})     | no spectrum")
                continue
            yf = CubicSpline(wl, y)(fine)
            top = fine[np.argmax(yf)]
            half = yf.min() + 0.5 * (yf.max() - yf.min())
            above = fine[yf >= half]
            fwhm = above.max() - above.min() if above.size else np.nan
            A = np.column_stack([t, np.ones_like(t)])
            coef, *_ = np.linalg.lstsq(A, y, rcond=None)
            resid = np.sqrt(np.mean((A @ coef - y) ** 2)) / max(np.std(y), 1e-12) * 100
            print(f"   ({dx:+4d},{dy:+4d})     | {np.std(y):.4f}            | {top:6.1f}        | {fwhm:6.1f}   | {resid:6.1f}                                                    | {np.corrcoef(t, y)[0, 1]:+.3f}")
        # ---- 3. S/N of the given cubes ----
        tr = traces[:, j]  # [P, cube] template-shift trace (nm)
        absb = absorb[:, bm, j]  # [P, nb, W]
        iw = int(np.nanargmax(spec[centre]))
        a_t = absb[:, :, iw]  # absorbance at the centre's peak wavelength vs baseline cube
        sig_A = np.array([np.nanstd(detr(a_t[p])) for p in range(P)])  # noise of the absorbance at the peak (A)
        nb = np.nanmean(nvalid[:, bm][:, :, j, :, 0].astype(float), axis=(1, 2))
        print(f"3. S/N of the given cubes (noise from the baseline step, 57 cubes; delta from the signal step, 17 cubes; peak wavelength column {wl[iw]:.0f} nm)")
        print("   offset (dx,dy) | amp (rel) | pixels in disc | sigma_A at the peak (mA) | sigma_A x sqrt(N) (mA) | delta (nm) | noise (nm) | SNR  | noise(nm) x amp(rel)")
        for dx, dy in SEL:
            p = pos(dx, dy)
            print(f"   ({dx:+4d},{dy:+4d})     | {amp[p] / a0:7.2f}   | {nb[p]:8.0f}       | {1e3 * sig_A[p]:8.3f}                 | {1e3 * sig_A[p] * np.sqrt(nb[p]):8.2f}               | {abs(delta[p, j]):7.3f}   | {noise[p, j]:7.3f}   | {abs(delta[p, j]) / noise[p, j]:5.1f} | {noise[p, j] * amp[p] / a0:7.3f}")
        good = np.isfinite(noise[:, j]) & (noise[:, j] > 0) & (amp / a0 > 0.05) & np.isfinite(sig_A) & (sig_A > 0)
        sl = np.polyfit(np.log(amp[good] / a0), np.log(noise[good, j]), 1)[0]
        sl_A = np.polyfit(np.log(amp[good] / a0), np.log(sig_A[good]), 1)[0]
        sl_n = np.polyfit(np.log(nb[good] / nb[centre]), np.log(sig_A[good]), 1)[0]
        print(f"   log-log slopes over the {good.sum()} positions with amplitude > 5 % of the centre's: noise(nm) vs amplitude {sl:+.2f} (-1 = noise grows as 1/amplitude, 0 = does not care);")
        print(f"   sigma_A (absorbance noise) vs amplitude {sl_A:+.2f}, vs number of pixels {sl_n:+.2f} (-0.5 = independent pixel noise, 0 = shared)")
        # ---- 4. shared noise ----
        c_tr = np.array([detr(tr[p][bm]) for p in range(P)])  # detrended template-shift trace over the baseline cubes [P, nb]
        ref = c_tr[centre]
        cells = []
        for dx, dy in [(8, 0), (16, 0), (24, 0), (32, 0), (16, 16), (24, 24), (-24, 0), (0, 24)]:
            p = pos(dx, dy)
            g = np.isfinite(ref) & np.isfinite(c_tr[p])
            cells.append(f"({dx:+d},{dy:+d}): r={np.corrcoef(ref[g], c_tr[p][g])[0, 1]:+.2f} (amp {amp[p] / a0:.2f})" if g.sum() > 5 else f"({dx:+d},{dy:+d}): n/a")
        print("4. SHARED NOISE  correlation of the detrended template-shift trace at a position with the trace at the centre (same ROI, same cubes)")
        print("   " + "   ".join(cells))
        pickle.dump({"c_tr": c_tr, "amp": amp, "off": off}, open(OUT / f"wide_{rid}.pkl", "wb"))
    c1, c2 = pickle.load(open(OUT / f"wide_{ids[0]}.pkl", "rb")), pickle.load(open(OUT / f"wide_{ids[1]}.pkl", "rb"))
    g = np.isfinite(c1["c_tr"][centre]) & np.isfinite(c2["c_tr"][centre])
    print(f"\nTwo ROIs 1000 px apart (both at the centre): correlation of the detrended traces r = {np.corrcoef(c1['c_tr'][centre][g], c2['c_tr'][centre][g])[0, 1]:+.2f}")


if __name__ == "__main__":
    main()
