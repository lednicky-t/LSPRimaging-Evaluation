"""Benchmark A0 of `docs/corrections_unification_plan_2026-12-06.md`: the position check on every frame of a dataset, outside the app.

Reports wall time and frames/s; the distribution of x, y, angle and scale; how far the rotation moves the image edge and corner; whether the
wavelengths of one cube agree (per frame vs one shift per cube); and whether the rotation is real (per-cube median following time, above the
scatter inside a cube) or measurement scatter. Read-only: the session is loaded but nothing is written into the dataset or session folder;
the per-frame numbers go to ``--out`` (an .npz) for later benchmarks (A1-A3).

    python tools/corrections_bench/a0_position_full.py --dataset <...ome.zarr> --session <dataset>/sessions/<name> --out <file.npz>
        [--every 1] [--processes N]   (processes: default automatic from lspr_core.perf; 1 = in this process)
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from lspr_imaging_app.analysis.position_check import PositionCheckRequest, recording_order, run_position_check, sample_frames  # noqa: E402
from lspr_imaging_app.dataset import io  # noqa: E402
from lspr_imaging_app.dataset.model import compact_dataset_image_timings, is_dark_frame_wavelength  # noqa: E402
from lspr_imaging_app.storage.session import load_session  # noqa: E402


def load_one(folder: Path):
    result = io.load_dataset(folder)
    if isinstance(result, io.DatasetLoadChoice):
        result = result.candidates[0]
    return result


def pct(values: np.ndarray, qs=(0, 1, 5, 50, 95, 99, 100)) -> str:
    v = values[np.isfinite(values)]
    if not v.size:
        return "n/a"
    return "  ".join(f"p{q}={np.percentile(v, q):+.4f}" for q in qs)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", type=Path, required=True)
    ap.add_argument("--session", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--every", type=int, default=1)
    ap.add_argument("--processes", type=int, default=None)
    args = ap.parse_args()

    dataset = load_one(args.dataset)
    state = load_session(args.session)
    if state is None:
        raise SystemExit(f"No session in {args.session}")
    paths = {k: str(r.path) for k, r in io.dataset_record_map(dataset).items() if not is_dark_frame_wavelength(k[1])}
    cubes = sorted({c for c, _w in paths})
    reference = state.frame_roles.reference_cube
    reference = int(reference) if reference is not None and int(reference) in cubes else cubes[0]
    times = dict(compact_dataset_image_timings(dataset).per_frame_ms) if dataset.acquisition_metadata is not None else {}
    sampling = sample_frames(recording_order(paths, times), args.every, times)
    print(f"dataset: {len(cubes)} cubes, {len(paths)} spectral frames; measuring {len(sampling.frames)} (every {sampling.every}); "
          f"reference cube {reference}; frame times: {'yes' if times else 'no'}; geometry: {state.geometry}", flush=True)

    last = [0.0]

    def progress(fraction: float, message: str) -> None:
        now = time.perf_counter()
        if now - last[0] > 30:
            last[0] = now
            print(f"  {fraction * 100:5.1f} %  {message}  ({now - started:.0f} s)", flush=True)

    started = time.perf_counter()
    request = PositionCheckRequest(paths, tuple(sorted(sampling.frames)), reference, state.geometry)
    run = run_position_check(request, processes=args.processes, progress=progress)
    wall = time.perf_counter() - started

    recs = run.records
    cube = np.array([r.cube_index for r in recs])
    wl = np.array([r.wavelength_nm for r in recs])
    pos = [r.position for r in recs]
    dx = np.array([p.shift[0] for p in pos])
    dy = np.array([p.shift[1] for p in pos])
    ang = np.array([p.angle_rad if p.measured else np.nan for p in pos])
    scale = np.array([p.scale if p.measured else np.nan for p in pos])
    n_used = np.array([p.n_used for p in pos])
    spread = np.array([p.spread_px for p in pos])
    measured = np.array([p.measured for p in pos])
    flagged = np.array([bool(p.flags) for p in pos])
    t_ms = np.array([times.get((int(c), float(w)), -1) for c, w in zip(cube, wl)], dtype=np.int64)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    np.savez(args.out, cube=cube, wavelength_nm=wl, dx=dx, dy=dy, angle_rad=ang, scale=scale, n_used=n_used, spread_px=spread,
             measured=measured, flagged=flagged, time_ms=t_ms, reference_cube=reference, shape=np.array(run.shape), wall_s=wall,
             tiles=np.array([(t.x, t.y, t.size) for t in run.tiles]))

    h, w = run.shape
    half_w, half_diag = (w - 1) / 2.0, float(np.hypot((w - 1) / 2.0, (h - 1) / 2.0))
    print(f"\n== A0: {len(recs)} frames in {wall:.1f} s = {len(recs) / wall:.1f} frames/s ({wall / len(recs) * 1e3:.1f} ms/frame); "
          f"plane {w} x {h}, {len(run.tiles)} patches")
    print(f"measured {measured.sum()} / {len(recs)}; flagged {flagged.sum()}; mean patches used {n_used[measured].mean():.2f}")
    print(f"x px      {pct(dx)}")
    print(f"y px      {pct(dy)}")
    print(f"angle rad {pct(ang)}")
    print(f"scale-1   {pct(scale - 1)}")
    edge = np.abs(ang) * half_w
    corner = np.abs(ang) * half_diag
    print(f"rotation, edge displacement (|angle| x {half_w:.0f} px), per frame: median {np.nanmedian(edge):.4f}, p95 {np.nanpercentile(edge, 95):.4f}, "
          f"max {np.nanmax(edge):.4f} px; corner (x {half_diag:.0f} px) max {np.nanmax(corner):.4f} px")

    # -- one cube: do its wavelengths agree? ----------------------------------------------------------------------------------------
    m = measured & (cube != reference)
    ucubes = np.unique(cube[m])
    med = {k: np.full(len(ucubes), np.nan) for k in ("dx", "dy", "ang")}
    sd = {k: np.full(len(ucubes), np.nan) for k in ("dx", "dy", "ang")}
    tmed = np.full(len(ucubes), np.nan)
    arr = {"dx": dx, "dy": dy, "ang": ang}
    order = np.argsort(cube[m], kind="stable")
    cs, idx = cube[m][order], np.flatnonzero(m)[order]
    bounds = np.searchsorted(cs, ucubes, side="left"), np.searchsorted(cs, ucubes, side="right")
    for i, (a, b) in enumerate(zip(*bounds)):
        sel = idx[a:b]
        for k, v in arr.items():
            med[k][i] = np.median(v[sel])
            sd[k][i] = np.std(v[sel], ddof=1) if len(sel) > 1 else np.nan
        tt = t_ms[sel]
        tmed[i] = np.median(tt) if (tt >= 0).all() else np.nan
    print(f"\n== per cube ({len(ucubes)} cubes, reference left out)")
    for k, unit in (("dx", "px"), ("dy", "px"), ("ang", "rad")):
        dm = np.abs(np.diff(med[k]))
        print(f"{k:3s}: SD over wavelengths median {np.nanmedian(sd[k]):.4g} / p95 {np.nanpercentile(sd[k], 95):.4g} / max {np.nanmax(sd[k]):.4g} {unit}; "
              f"cube median range {np.nanmax(med[k]) - np.nanmin(med[k]):.4g}; cube-to-cube change median {np.nanmedian(dm):.4g}, p95 {np.nanpercentile(dm, 95):.4g}")

    # -- is the rotation real? ------------------------------------------------------------------------------------------------------
    # Per-cube median angle: its error is about SD_inside / sqrt(n). If it moves over the run by much more than that, and smoothly
    # (neighbouring cubes agree), the rotation is real; if it only scatters around a constant, it is measurement noise.
    n_per = bounds[1] - bounds[0]
    err = np.nanmedian(sd["ang"] / np.sqrt(n_per))
    a = med["ang"]
    dm = np.diff(a)
    smooth_noise = np.nanmedian(np.abs(dm)) / np.sqrt(2)  # scatter estimate of one per-cube value from neighbour differences
    print(f"\n== rotation: per-cube median angle range {np.nanmin(a):+.3e} .. {np.nanmax(a):+.3e} rad "
          f"(edge {np.nanmax(np.abs(a)) * half_w:.4f} px, corner {np.nanmax(np.abs(a)) * half_diag:.4f} px)")
    print(f"   expected error of one per-cube median (SD/sqrt n) {err:.2e} rad; neighbour-difference scatter {smooth_noise:.2e} rad; "
          f"SD of per-cube medians over the run {np.nanstd(a):.2e} rad")
    for window in (25, 100):
        if len(a) > 3 * window:
            k = np.ones(window) / window
            sm = np.convolve(a, k, mode="valid")
            print(f"   running mean over {window} cubes: range {sm.min():+.3e} .. {sm.max():+.3e} rad = edge {np.abs(sm).max() * half_w:.4f} px")
    if np.isfinite(tmed).all():
        hours = (tmed - tmed[0]) / 3.6e6
        for k in ("dx", "dy", "ang"):
            c = np.corrcoef(hours, med[k])[0, 1]
            print(f"   corr({k} per cube, time) = {c:+.3f}")
        print(f"   run length {hours[-1]:.2f} h")
    print(f"\nsaved {args.out}")


if __name__ == "__main__":
    main()
