"""Analysis of benchmark B (`b_scan_with_correction.py`; `docs/corrections_unification_plan_2026-12-06.md` section 16).

1. **Cross-check against A1** (independent code, `a1_scan_variants.py`): the app's "off" scan must equal A1's ``cc`` (same inputs, partial vs
   whole-plane reads: bit-identical by design), the app's unsnapped "on" (q = 0) must equal A1's ``pc_cube`` up to the table's arithmetic.
2. **Out-of-date marks**: switching the correction on must mark exactly the cubes whose position matrix is not the identity.
3. **Full run, on vs off**: per sample ROI, the trace difference (RMS, largest), the noise (cube-to-cube, `position_effect.noise`) over the run
   and in 40-cube stretches.
4. **q sweep**: cost (distinct transforms, check, scan time, memory) and the result's distance from the unsnapped correction (q = 0).

Traces are the session's metric (template shift: nm), shown in pm.

    python tools/corrections_bench/b_analyse.py --dir <folder with b_*.npz> [--a1 <a1.npz>]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from lspr_imaging_app.analysis.position_effect import noise

PM = 1e3


def load(path: Path) -> dict:
    return dict(np.load(path)) if path.exists() else {}


def cube_rows(run: dict, cubes) -> np.ndarray:
    pos = {int(c): i for i, c in enumerate(run["cubes"])}
    return np.array([pos[int(c)] for c in cubes])


def raw_check(name: str, a: dict, b_mean: np.ndarray, b_cubes: np.ndarray, b_rois: np.ndarray) -> None:
    common = sorted(set(int(c) for c in a["cubes"]) & set(int(c) for c in b_cubes))
    if not common:
        return
    ra, rb = cube_rows(a, common), cube_rows({"cubes": b_cubes}, common)
    assert list(a["roi_ids"]) == list(b_rois), "ROI order differs"
    x, y = a["mean"][ra], b_mean[rb]
    both = np.isfinite(x) & np.isfinite(y)
    rel = np.abs(x[both] - y[both]) / np.abs(y[both])
    same = np.mean(x[both] == y[both])
    print(f"  {name}: {len(common)} cubes, {both.sum()} values; identical {same * 100:.3f} %, relative difference median {np.median(rel):.2e}, "
          f"largest {rel.max():.2e}; NaN pattern equal: {np.array_equal(np.isfinite(x), np.isfinite(y))}")


def trace_matrix(run: dict, cubes=None) -> tuple[np.ndarray, np.ndarray]:
    t = run["traces"]
    if cubes is not None:
        t = t[:, cube_rows(run, cubes)]
    return run["trace_ids"], t


def stretch_noise(t: np.ndarray, length: int = 40) -> np.ndarray:
    """[roi, stretch] noise in consecutive stretches of ``length`` cubes."""
    n = t.shape[1] // length
    return np.array([[noise(row[k * length:(k + 1) * length]) for k in range(n)] for row in t])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", type=Path, required=True)
    ap.add_argument("--a1", type=Path, default=None)
    args = ap.parse_args()
    d = args.dir
    full_off, full_on = load(d / "b_full_off.npz"), load(d / "b_full_on005.npz")
    sub_off = load(d / "b_sub_off.npz")
    qs = ["0", "0.01", "0.02", "0.05", "0.1", "0.2"]
    sub_on = {q: load(d / f"b_sub_on{q}.npz") for q in qs}

    print("1. Cross-check against A1 (raw ROI means, sample and rim)")
    if args.a1 is not None and args.a1.exists():
        a1 = dict(np.load(args.a1))
        for name, key in (("A1 cc", "mean_cc"), ("A1 pc_cube", "mean_pc_cube")):
            a1v = {"cubes": a1["cubes"], "roi_ids": a1["roi_ids"], "mean": a1[key]}
            if key == "mean_cc":
                for label, run in (("app off (full)", full_off), ("app off (0-449)", sub_off)):
                    if run:
                        raw_check(f"{label} vs {name}", a1v, run["mean"], run["cubes"], run["roi_ids"])
            else:
                for label, run in (("app on q=0", sub_on["0"]), ("app on q=0.05", sub_on["0.05"])):
                    if run:
                        raw_check(f"{label} vs {name}", a1v, run["mean"], run["cubes"], run["roi_ids"])

    print("\n2. Out-of-date marks after switching on")
    if full_off:
        print(f"  off: {len(full_off['stale'])} cubes out of date (the session's own state)")
    for label, run in [("on q=0.05 (full)", full_on)] + [(f"on q={q}", sub_on[q]) for q in qs]:
        if not run:
            continue
        moved = {int(c) for c, s, a in zip(run["table_cubes"], run["shift_px"], run["angle_rad"]) if s[0] != 0 or s[1] != 0 or a != 0}
        stale = {int(c) for c in run["stale"]}
        print(f"  {label}: {len(stale)} out of date, {len(moved)} moved; equal sets: {stale == moved} "
              f"(stale not moved {len(stale - moved)}, moved not stale {len(moved - stale)})")

    if full_off and full_on:
        print("\n3. Full run (every cube), on (q 0.05) vs off")
        ids, off = trace_matrix(full_off)
        ids2, on = trace_matrix(full_on)
        assert list(ids) == list(ids2)
        diff = (on - off) * PM
        rms = np.sqrt(np.nanmean(diff ** 2, axis=1))
        n_off = np.array([noise(r) for r in off]) * PM
        n_on = np.array([noise(r) for r in on]) * PM
        print(f"  {len(ids)} sample ROIs, {off.shape[1]} cubes")
        print(f"  trace difference on - off: RMS per ROI median {np.nanmedian(rms):.1f} pm (largest ROI {np.nanmax(rms):.1f}), "
              f"largest single cube {np.nanmax(np.abs(diff)):.0f} pm")
        print(f"  noise over the run: off {np.nanmedian(n_off):.1f} pm, on {np.nanmedian(n_on):.1f} pm; per-ROI ratio median "
              f"{np.nanmedian(n_on / n_off):.4f} (range {np.nanmin(n_on / n_off):.3f}-{np.nanmax(n_on / n_off):.3f})")
        s_off, s_on = stretch_noise(off), stretch_noise(on)
        ratio = np.nanmedian(s_on / s_off, axis=0)
        print(f"  noise in {s_off.shape[1]} stretches of 40 cubes, median ratio on/off per stretch: median {np.nanmedian(ratio):.4f}, "
              f"range {np.nanmin(ratio):.3f}-{np.nanmax(ratio):.3f}; stretches better than 0.97: {(ratio < 0.97).sum()}, worse than 1.03: {(ratio > 1.03).sum()}")
        common = np.nanmedian(diff, axis=0)  # the part shared by all ROIs, per cube
        shift = np.hypot(*full_on["shift_px"][cube_rows({"cubes": full_on["table_cubes"]}, full_on["cubes"])].T)
        ok = np.isfinite(common)
        print(f"  shared difference (median over ROIs) per cube: range {np.nanmin(common):+.1f} to {np.nanmax(common):+.1f} pm; "
              f"correlation with |shift| {np.corrcoef(common[ok], shift[ok])[0, 1]:+.2f}")
        print(f"  cost: off {full_off['scan_s']:.0f} s ({full_off['frames'] / full_off['scan_s']:.1f} frames/s, {full_off['peak_bytes'] / 2**30:.2f} GB), "
              f"on {full_on['scan_s']:.0f} s ({full_on['frames'] / full_on['scan_s']:.1f} frames/s, {full_on['peak_bytes'] / 2**30:.2f} GB), "
              f"+{(full_on['scan_s'] / full_off['scan_s'] - 1) * 100:.0f} %")
        print(f"  check (snapshot / plan / hash / compare ms): off {full_off['check_ms'].round().astype(int).tolist()}, "
              f"on {full_on['check_ms'].round().astype(int).tolist()}; distinct affines off {int(full_off['distinct_affines'])}, "
              f"on {int(full_on['distinct_affines'])}")

    print("\n4. q sweep (cubes 0-449)")
    ref = sub_on["0"]
    if sub_off and ref:
        ids, t_ref = trace_matrix(ref)
        _, t_off = trace_matrix(sub_off)
        n_off = np.array([noise(r) for r in t_off]) * PM
        print(f"  {'q px':>6} {'pos':>5} {'affines':>7} {'check s':>7} {'scan s':>6} {'fr/s':>5} {'GB':>5} | {'RMS vs q=0':>10} {'max':>5} "
              f"{'noise':>6} {'ratio':>6} | {'RMS vs off':>10}")
        print(f"  {'off':>6} {'':>5} {int(sub_off['distinct_affines']):7d} {sub_off['check_ms'][1:].sum() / 1e3:7.1f} {sub_off['scan_s']:6.0f} "
              f"{sub_off['frames'] / sub_off['scan_s']:5.1f} {sub_off['peak_bytes'] / 2**30:5.2f} | {'':>10} {'':>5} {np.nanmedian(n_off):6.1f}")
        for q in qs:
            run = sub_on[q]
            if not run:
                continue
            _, t = trace_matrix(run)
            dq = (t - t_ref) * PM
            rms = np.sqrt(np.nanmean(dq ** 2, axis=1))
            d_off = np.sqrt(np.nanmean(((t - t_off) * PM) ** 2, axis=1))
            n_q = np.array([noise(r) for r in t]) * PM
            positions = len({(s[0], s[1], a) for s, a in zip(run["shift_px"], run["angle_rad"])})
            print(f"  {float(q):6.2f} {positions:5d} {int(run['distinct_affines']):7d} {run['check_ms'][1:].sum() / 1e3:7.1f} {run['scan_s']:6.0f} "
                  f"{run['frames'] / run['scan_s']:5.1f} {run['peak_bytes'] / 2**30:5.2f} | {np.nanmedian(rms):10.2f} {np.nanmax(np.abs(dq)):5.0f} "
                  f"{np.nanmedian(n_q):6.1f} {np.nanmedian(n_q / n_off):6.4f} | {np.nanmedian(d_off):10.2f}")
        print("  pos = distinct position matrices over the whole dataset; affines = distinct frame affines (ROI layouts); check s = plan + hash + compare "
              "(check process); RMS in pm, median over ROIs; ratio = noise on / off per ROI, median.")


if __name__ == "__main__":
    main()
