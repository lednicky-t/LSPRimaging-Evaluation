# ruff: noqa: E402  (lab script: dense one-line style, imports follow the sys.path set-up)
"""Time the real analysis scan (`scan_cubes`, worker processes) on a slice of a real OME-Zarr export, and save what it computed.

Read-only: nothing is written to the dataset or the session (autosave is suspended by `build_modules`). Made for the read-ahead and
whole-count sums work of 2026-12-01 (docs/scan_speed_2026-12-01.md).

    python bench_scan_speed.py run --zarr <export> --session <session folder> --start 0.20 --cubes 80 --workers 4 --out a.npz
    python bench_scan_speed.py compare a.npz b.npz

`run` scans cubes [start * n, start * n + cubes) and prints wall time, frames per second and the busy time per stage (per frame, summed over
workers). A slice that was read before is in the OS file cache: give each timed run its own slice, and compare numbers on the same slice.
`compare` checks that two saved runs hold the same bytes for every array (mean, std, n_valid, n_nominal, n_masked).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import numpy as np


def run(args) -> int:
    import analysis_stage_timing as st  # puts the app sources on sys.path, offscreen Qt
    from PyQt6.QtWidgets import QApplication

    from lspr_imaging_app.analysis import scan as scan_module
    from lspr_imaging_app.analysis.scan import scan_cubes
    from lspr_imaging_app.analysis.scan_jobs import build_scan_plan, source_from_modules
    from lspr_imaging_app.dataset import io

    app = QApplication.instance() or QApplication([])
    print(f"Qt app ready ({type(app).__name__}; offscreen, needed by the app modules)")
    print(f"app source: {Path(scan_module.__file__).resolve()}")
    dataset = st.load_one(args.zarr)
    modules, _ = st.build_modules(dataset, args.session)
    source = source_from_modules(
        dataset=modules.dataset, frame_roles=modules.frame_roles, roi_toolbox=modules.roi_toolbox, geometry=modules.geometry,
        background=modules.background, chromatic=modules.corrections, mask=modules.mask, records=io.dataset_record_map(dataset),
    )
    engine = modules.reference_inputs
    plan = build_scan_plan(source, exclusion_mode=engine.reference_exclusion_mode(), trimmed_fraction=engine.trimmed_mean_fraction)
    n = len(plan.jobs)
    first = int(args.start * n)
    jobs = list(plan.jobs[first:first + args.cubes])
    masked = sum(f.ignore is not None for j in jobs for f in j.frames)
    print(f"plan: {n} cubes, {len(plan.roi_ids)} ROIs; scanning cubes {first}..{first + len(jobs) - 1} ({sum(len(j.frames) for j in jobs)} frames, "
          f"{masked} with an ignore mask), {args.workers} workers, background {plan.settings.background.flatten_background_enabled}")
    seconds: dict[str, float] = {}
    frames = partial = 0
    results = {}
    t0 = time.perf_counter()
    for r in scan_cubes(jobs, plan.settings, processes=args.workers):
        frames += r.values["mean"].shape[1]
        partial += r.partial_frames
        for k, v in r.seconds.items():
            seconds[k] = seconds.get(k, 0.0) + v
        results[r.cube_pos] = r
    wall = time.perf_counter() - t0
    per = {k: round(1000 * v / frames, 2) for k, v in seconds.items()}
    summary = {"wall_s": round(wall, 2), "frames": frames, "frames_per_s": round(frames / wall, 1), "chunk_read_frames": partial, "busy_ms_per_frame": per}
    print(json.dumps(summary))
    if args.out:
        order = sorted(results)
        arrays = {"cube_pos": np.asarray(order)}
        for name in ("std", "n_valid", "n_nominal", "n_masked"):
            arrays[name] = np.concatenate([getattr(results[p], name) for p in order], axis=1)
        arrays["mean"] = np.concatenate([results[p].values["mean"] for p in order], axis=1)
        np.savez(args.out, **arrays)
        print(f"saved {args.out}")
    return 0


def compare(args) -> int:
    a, b = np.load(args.a), np.load(args.b)
    ok = True
    for name in ("cube_pos", "mean", "std", "n_valid", "n_nominal", "n_masked"):
        same = a[name].shape == b[name].shape and a[name].dtype == b[name].dtype and a[name].tobytes() == b[name].tobytes()
        ok &= same
        print(f"{name:<10} {'identical bytes' if same else 'DIFFERENT'}  shape {a[name].shape}")
    print("ALL IDENTICAL" if ok else "DIFFERENCES FOUND")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--zarr", type=Path, required=True)
    r.add_argument("--session", type=Path, required=True)
    r.add_argument("--start", type=float, default=0.2)
    r.add_argument("--cubes", type=int, default=80)
    r.add_argument("--workers", type=int, default=4)
    r.add_argument("--out", type=Path)
    c = sub.add_parser("compare")
    c.add_argument("a", type=Path)
    c.add_argument("b", type=Path)
    args = ap.parse_args()
    return run(args) if args.cmd == "run" else compare(args)


if __name__ == "__main__":
    raise SystemExit(main())
