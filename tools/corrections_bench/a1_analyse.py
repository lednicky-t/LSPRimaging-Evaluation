"""Analysis of `a1_scan_variants.py`: does the position correction (PC) lower the noise or drift of the ROI signals?

Per sample ROI (own rim as reference, as stored by the scan), per window of cubes and per variant:
- peak position (the session's metric settings: `analysis.query.fit_and_metric` on the absorbance spectrum) and absorbance at the ROI's peak
  wavelength;
- noise = SD of successive cube differences / sqrt(2) (insensitive to slow real signal);
- drift = mean of the last 20 % of the window minus the first 20 % (meaningful only in windows without a solution change);
- how much of the CC-only peak position follows the measured shift: least squares of the peak position on (dx, dy) per cube (the cube median
  from A0), after removing a straight line in time (slow real signal).

    python tools/corrections_bench/a1_analyse.py --a1 <a1.npz> --a0 <a0.npz> --session-json <session>/session/session.json --windows 1-144,600-700
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from lspr_imaging_app.analysis import query
from lspr_imaging_app.analysis.settings import MetricSettings
from lspr_imaging_app.analysis.template_shift import build_template


def sig_diff(x: np.ndarray) -> float:
    x = x[np.isfinite(x)]
    return float(np.std(np.diff(x), ddof=1) / math.sqrt(2)) if len(x) > 4 else np.nan


def drift(x: np.ndarray) -> float:
    x = x[np.isfinite(x)]
    k = max(len(x) // 5, 1)
    return float(np.mean(x[-k:]) - np.mean(x[:k])) if len(x) > 4 else np.nan


def parse_windows(text: str) -> list[tuple[int, int]]:
    return [tuple(int(v) for v in w.split("-")) for w in text.split(",")]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--a1", type=Path, required=True)
    ap.add_argument("--a0", type=Path, required=True)
    ap.add_argument("--session-json", type=Path, required=True)
    ap.add_argument("--windows", required=True)
    ap.add_argument("--out", type=Path, default=None, help="optional .npz with the per-ROI, per-cube peak positions")
    ap.add_argument("--template-cubes", default="1-10", help="cubes the template shift's reference spectrum is built from (the session's own may not be scanned)")
    args = ap.parse_args()
    args.template_cubes = tuple(int(v) for v in args.template_cubes.split("-"))

    d = np.load(args.a1)
    a0 = np.load(args.a0)
    metric = MetricSettings(**json.loads(args.session_json.read_text(encoding="utf-8"))["analysis"]["metric"])
    wl, cubes, ids = d["wl"], d["cubes"], [int(i) for i in d["roi_ids"]]
    samples = set(int(i) for i in d["sample_ids"])
    rows = [i for i, r in enumerate(ids) if r in samples]
    variants = [k[5:] for k in d.files if k.startswith("mean_")]
    print(f"{len(cubes)} cubes, {len(rows)} sample ROIs, {len(wl)} wavelengths, variants {variants}; metric {metric.fit_method} "
          f"order {metric.poly_order}, {metric.metric_key}")

    # per-cube median shift from A0
    pcx, pcy = np.full(len(cubes), np.nan), np.full(len(cubes), np.nan)
    for i, c in enumerate(cubes):
        s = (a0["cube"] == c) & a0["measured"]
        if s.any():
            pcx[i], pcy[i] = np.median(a0["dx"][s]), np.median(a0["dy"][s])

    pos, amp = {}, {}
    for v in variants:
        M = d[f"mean_{v}"]
        P = np.full((len(cubes), len(rows)), np.nan)
        A = np.full((len(cubes), len(rows)), np.nan)
        for j, r in enumerate(rows):
            S, R = M[:, r, :, 0], M[:, r, :, 1]
            absorb = np.log10(np.maximum(R, 1e-9) / np.maximum(S, 1e-9))
            k = int(np.nanargmax(np.nanmean(absorb, axis=0)))
            A[:, j] = absorb[:, k]
            spectra = [query.formula_spectrum(wl, S[c], R[c], "absorbance") for c in range(len(cubes))]
            template = None
            if metric.uses_template:  # the ROI's reference spectrum from its own variant's cubes `--template-cubes`
                vals = np.array([sp.values for sp in spectra])
                tsel = (cubes >= args.template_cubes[0]) & (cubes <= args.template_cubes[1])
                template = build_template(wl, vals, np.isfinite(vals), tsel)
            for c in range(len(cubes)):
                try:
                    _f, x, _y = query.fit_and_metric(spectra[c], metric, template=template)
                except Exception:  # noqa: BLE001 - a spectrum the fit cannot handle counts as no value
                    x = None
                if x is not None:
                    P[c, j] = x
        pos[v], amp[v] = P, A
    if args.out is not None:
        np.savez(args.out, cubes=cubes, roi_ids=np.array([ids[r] for r in rows]), **{f"pos_{v}": pos[v] for v in variants},
                 **{f"amp_{v}": amp[v] for v in variants}, pcx=pcx, pcy=pcy)

    for lo, hi in parse_windows(args.windows):
        sel = (cubes >= lo) & (cubes <= hi)
        n = int(sel.sum())
        if n < 5:
            continue
        span_x, span_y = np.nanmax(pcx[sel]) - np.nanmin(pcx[sel]), np.nanmax(pcy[sel]) - np.nanmin(pcy[sel])
        jit_x, jit_y = sig_diff(pcx[sel]), sig_diff(pcy[sel])
        print(f"\n== cubes {lo}-{hi} ({n} cubes): position range x {span_x:.3f} / y {span_y:.3f} px; cube-to-cube jitter x {jit_x:.3f} / y {jit_y:.3f} px")
        base = {}
        for v in variants:
            ns_p = np.array([sig_diff(pos[v][sel, j]) for j in range(len(rows))])
            ns_a = np.array([sig_diff(amp[v][sel, j]) for j in range(len(rows))])
            dr_p = np.array([drift(pos[v][sel, j]) for j in range(len(rows))])
            dr_a = np.array([drift(amp[v][sel, j]) for j in range(len(rows))])
            base[v] = (ns_p, ns_a, dr_p, dr_a)
            print(f"  {v:9s} peak noise median {np.nanmedian(ns_p) * 1e3:6.1f} pm | abs noise median {np.nanmedian(ns_a):.2e} | "
                  f"|drift| peak median {np.nanmedian(np.abs(dr_p)) * 1e3:6.1f} pm, abs {np.nanmedian(np.abs(dr_a)):.2e}")
        if "cc" in base:
            for v in variants:
                if v == "cc":
                    continue
                r_p = base[v][0] / base["cc"][0]
                r_a = base[v][1] / base["cc"][1]
                rd = np.abs(base[v][2]) - np.abs(base["cc"][2])
                rng = np.random.default_rng(1)
                ok = r_p[np.isfinite(r_p)]
                bs = [np.median(rng.choice(ok, len(ok))) for _ in range(2000)]
                print(f"  {v} / cc: peak-noise ratio median {np.median(ok):.3f} [95 % {np.percentile(bs, 2.5):.3f}..{np.percentile(bs, 97.5):.3f}], "
                      f"ROIs better (<0.97) {int(np.sum(ok < 0.97))}, worse (>1.03) {int(np.sum(ok > 1.03))}; abs-noise ratio median {np.nanmedian(r_a):.3f}; "
                      f"|drift| change peak median {np.nanmedian(rd) * 1e3:+.1f} pm")
            # does the CC-only peak position follow the measured shift?
            t = np.arange(n, dtype=float)
            X = np.column_stack([pcx[sel], pcy[sel], t, np.ones(n)])
            good_rows = np.isfinite(X).all(axis=1)
            coef = []
            for j in range(len(rows)):
                y = pos["cc"][sel, j]
                ok = good_rows & np.isfinite(y)
                if ok.sum() > 10:
                    beta, *_ = np.linalg.lstsq(X[ok], y[ok], rcond=None)
                    coef.append(beta[:2])
            coef = np.array(coef) * 1e3
            if len(coef):
                print(f"  CC-only peak position vs shift (detrended), pm per px: x median {np.median(coef[:, 0]):+.1f} (|.| median {np.median(np.abs(coef[:, 0])):.1f}), "
                      f"y median {np.median(coef[:, 1]):+.1f} (|.| median {np.median(np.abs(coef[:, 1])):.1f})")


if __name__ == "__main__":
    main()
