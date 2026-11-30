# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""Why does the SNR-tuned disc not sit exactly on the blob? Synthetic mechanism study with the app's own template-shift fit.

Model: absorbance of a pixel = amp(x, y; wavelength) * T(wavelength - shift) with a Gaussian blob amp. A disc ROI's spectrum is the mean over its pixels (+ white noise: independent
per pixel -> sigma/sqrt(N), plus an optional shared part). Metric = template shift (scale and offset free), as the saved metric of the session.
"""
import sys

import numpy as np

sys.path.insert(0, r"c:\Users\Admin\Documents\GitHub\LSPR-Suite")
from tests._paths import ensure_repo_paths

ensure_repo_paths()
from lspr_imaging_app.analysis.template_shift import build_template, fit_template_shift

rng = np.random.default_rng(1)
WL = np.linspace(520.0, 760.0, 25)  # 25 wavelengths
PEAK, HWHM, SHIFT = 640.0, 55.0, 7.0


def T(wl):
    return 1.0 / (1.0 + ((wl - PEAK) / HWHM) ** 2)


R = 8.0  # disc radius px (ratios matter, not the unit)
yy, xx = np.mgrid[-20:21, -20:21].astype(float)


def disc_mean_amp(dx, dy, sigma_b, blob_shift=(0.0, 0.0)):
    """Mean blob amplitude inside a disc centred at (dx, dy); the blob sits at blob_shift. Returns (mean amplitude, pixels)."""
    inside = (xx - dx) ** 2 + (yy - dy) ** 2 <= R**2
    g = np.exp(-((xx - blob_shift[0]) ** 2 + (yy - blob_shift[1]) ** 2) / (2 * sigma_b**2))
    return g[inside].mean(), int(inside.sum())


def measure(amp_fn, n_pix, n_cubes=4000, pix_noise=0.02, shared_noise=0.0):
    """amp_fn(step) -> amplitude per wavelength (array) of the ROI mean in step 'base' / 'sig'. Returns delta (nm), noise (nm, SD of the baseline shifts)."""
    sig = np.sqrt(pix_noise**2 / n_pix + shared_noise**2)
    def spectra(step, shift):
        a = amp_fn(step)
        clean = a * T(WL - shift)
        return clean[None, :] + rng.normal(0, sig, (n_cubes, WL.size))
    base = spectra("base", 0.0)
    signal = spectra("sig", SHIFT)
    ref_clean = amp_fn("base") * T(WL)
    tmpl = build_template(WL, np.tile(ref_clean, (10, 1)) + rng.normal(0, sig / np.sqrt(10), (10, WL.size)), np.ones((10, WL.size), bool), np.ones(10, bool))
    fb = fit_template_shift(tmpl, WL, base, np.ones_like(base, bool), diagnostics=False).shift_nm
    fs = fit_template_shift(tmpl, WL, signal, np.ones_like(signal, bool), diagnostics=False).shift_nm
    return float(np.nanmean(fs) - np.nanmean(fb)), float(np.nanstd(fb))


print("=== 1. disc moved off a blob that does not move; white pixel noise only ===")
for sigma_b in (2.5, 4.0):
    print(f"blob sigma {sigma_b} px (FWHM {2.355 * sigma_b:.1f}), disc radius {R} px (blob/disc: the blob is {'much smaller than' if sigma_b < 3 else 'about as wide as'} the disc)")
    print("  offset px | mean amp inside disc | delta nm | noise nm | SNR | SNR/SNR(0) | closed form sum(g)/sqrt(N) / same(0)")
    rows = []
    for d in (0, 1, 2, 3, 4, 6, 8):
        a, n = disc_mean_amp(d, 0, sigma_b)
        delta, noise = measure(lambda step, a=a: np.full(WL.size, a), n)
        rows.append((d, a, delta, noise, delta / noise, a * np.sqrt(n)))
    s0, c0 = rows[0][4], rows[0][5]
    for d, a, delta, noise, snr, cf in rows:
        print(f"  {d:5.0f}     | {a:8.3f}             | {delta:7.3f}  | {noise:7.4f}  | {snr:6.1f} | {snr / s0:6.3f}     | {cf / c0:6.3f}")

print()
print("=== 2. the same, but half of the noise is shared between pixels (does not average down with N; rim study: shared noise exists) ===")
sigma_b = 4.0
rows = []
for d in (0, 2, 4, 8):
    a, n = disc_mean_amp(d, 0, sigma_b)
    delta, noise = measure(lambda step, a=a: np.full(WL.size, a), n, shared_noise=0.004, pix_noise=0.02)
    rows.append((d, delta, noise, delta / noise))
for d, delta, noise, snr in rows:
    print(f"  offset {d} px: delta {delta:.3f} nm, noise {noise:.4f} nm, SNR/SNR(0) {snr / rows[0][3]:.3f}")

print()
print("=== 3. how well can the noise be estimated from a 30-cube baseline? ===")
a, n = disc_mean_amp(0, 0, 4.0)
est = []
for _ in range(300):
    _, noise = measure(lambda step: np.full(WL.size, a), n, n_cubes=30)
    est.append(noise)
est = np.array(est)
print(f"  noise estimate from 30 cubes: relative scatter {100 * est.std() / est.mean():.1f} %  (so SNR differences of a few % between positions are not resolvable one position at a time)")

print()
print("=== 4. chromatic misregistration + drift: does the disc position change delta (nm) although the blob has not changed? ===")
sigma_b = 4.0
SLOPE = 1.0 / 120.0  # blob centre moves 1 px per 120 nm in x (an imperfect chromatic correction)
DRIFT = (1.0, 0.0)  # the blob drifts 1 px between baseline and signal step
def amp_series(dx, dy, step):
    sh = (0.0, 0.0) if step == "base" else DRIFT
    out = []
    for w in WL:
        c = (sh[0] + SLOPE * (w - 640.0), sh[1])
        out.append(disc_mean_amp(dx, dy, sigma_b, blob_shift=c)[0])
    return np.array(out)
print("  offset (dx) px | delta nm | noise nm | SNR | note")
res = []
for d in (-4, -3, -2, -1, 0, 1, 2, 3, 4):
    a, n = disc_mean_amp(d, 0, sigma_b)
    delta, noise = measure(lambda step, d=d: amp_series(d, 0, step), n, n_cubes=4000)
    res.append((d, delta, noise, delta / noise))
best = max(res, key=lambda r: abs(r[3]))
for d, delta, noise, snr in res:
    print(f"  {d:5.0f}          | {delta:7.3f}  | {noise:7.4f}  | {snr:6.1f} | {'<- best SNR' if (d, delta, noise, snr) == best else ''}{'  (blob centre at baseline = 0)' if d == 0 else ''}")
print("  true shift is", SHIFT, "nm; any offset-dependence of delta here is an artefact of drift x chromatic misregistration.")
