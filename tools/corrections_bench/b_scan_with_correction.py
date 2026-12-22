"""Benchmark B of `docs/corrections_unification_plan_2026-12-06.md` (section 16): a real scan with the optional position correction (PC) on, through
the app's own path, and the q grid (snapping step) it is built with.

One variant per run (a fresh process, so the peak memory is this variant's alone):

* ``--variant off``: the session as it is (chromatic correction only).
* ``--variant on --q Q``: the PC from an A0 result switched on in the app's `CorrectionsModule`, built as the wand builds it
  (`build_table`: per-cube median of the measured frames, re-based on the chromatic correction's cube, snapped to ``Q`` px; ``Q`` = 0: unsnapped).

The scan source is `app_wiring.modules.analysis_scan_source` (masks with the whole-pixel offset, partial reads as in the app). Read-only and in
memory: autosave is suspended (`analysis_stage_timing.build_modules`), nothing is written into the session. Measured:

* the transforms: distinct position matrices, distinct mask offsets, distinct frame affines (= ROI layouts the scan builds);
* the out-of-date check (B4) against the session's ``scan.h5``: snapshot (GUI thread in the app), plan / hash / compare (check process), and
  which cubes it marks out of date;
* the scan: wall time, frames/s, peak memory of this process plus its workers;
* the fits: the session's metric and formula for every sample ROI (in the Sensorgram's helper process, `TracePool`).

    python tools/corrections_bench/b_scan_with_correction.py --dataset <zarr> --session <session> --a0 <a0.npz> --cubes 0-2654 \
        --variant on --q 0.05 --out <b.npz> [--processes N]
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import analysis_stage_timing as st  # noqa: E402  (puts the app's sources on sys.path)
import numpy as np  # noqa: E402
import psutil  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from lspr_imaging_app.app_wiring.modules import analysis_scan_source  # noqa: E402
from lspr_imaging_app.analysis.position_effect import _inputs  # noqa: E402
from lspr_imaging_app.analysis.scan import scan_cubes  # noqa: E402
from lspr_imaging_app.analysis.scan_check_process import StoredHashes, check_staleness  # noqa: E402
from lspr_imaging_app.analysis.scan_jobs import build_scan_plan, take_snapshot  # noqa: E402
from lspr_imaging_app.analysis.scan_store import read_scan  # noqa: E402
from lspr_imaging_app.analysis.trace_pool import TracePool  # noqa: E402
from lspr_imaging_app.image_tools.corrections.position_table import build_table  # noqa: E402

_QT_APP = None


def parse_cubes(text: str) -> list[int]:
    out: list[int] = []
    for part in text.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return sorted(set(out))


class PeakMemory:
    """Peak resident memory of this process plus its children (the scan workers), sampled every 0.25 s on a thread."""

    def __init__(self) -> None:
        self.peak = 0
        self._stop = threading.Event()
        self._me = psutil.Process()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(0.25):
            total = 0
            for p in [self._me, *self._me.children(recursive=True)]:
                try:
                    total += p.memory_info().rss
                except psutil.Error:
                    pass
            self.peak = max(self.peak, total)

    def __enter__(self) -> PeakMemory:
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._stop.set()
        self._thread.join()


def table_from_a0(a0: dict, m, q: float):
    """The table the wand would build from this A0 result (`PositionCheckModule.correction_table`)."""
    cube, dx, dy, ang, ok = (a0[k] for k in ("cube", "dx", "dy", "angle_rad", "measured"))
    cubes = np.unique(cube[ok])
    shift = np.array([[np.median(dx[ok & (cube == c)]), np.median(dy[ok & (cube == c)])] for c in cubes])
    angle = np.array([np.median(ang[ok & (cube == c)]) for c in cubes])
    chromatic = m.chromatic
    base = int(chromatic.settings().reference_spectral_cube_index) if chromatic.has_fitted_models else None
    dataset_cubes = tuple(int(c) for c in m.dataset.spectral_cubes())
    times = {c: m.dataset.cube_start_seconds(c) for c in dataset_cubes}
    return build_table(cubes, shift, angle, dataset_cubes=dataset_cubes, shape=tuple(int(v) for v in a0["shape"]),
                       reference_cube=int(a0["reference_cube"]), base_cube=base, q_px=q,
                       cube_times_s=times if all(t is not None for t in times.values()) else None)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", type=Path, required=True)
    ap.add_argument("--session", type=Path, required=True)
    ap.add_argument("--a0", type=Path, required=True)
    ap.add_argument("--cubes", required=True)
    ap.add_argument("--variant", choices=("off", "on"), required=True)
    ap.add_argument("--q", type=float, default=0.05)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--processes", type=int, default=None)
    args = ap.parse_args()

    global _QT_APP
    _QT_APP = QApplication.instance() or QApplication([])  # the modules are QObjects; kept for the whole run
    dataset = st.load_one(args.dataset)
    tm, _state = st.build_modules(dataset, args.session)
    m = tm._modules
    assert m.session_autosave._suspended, "autosave must be off: an edit would be saved into the real session"
    out: dict[str, np.ndarray] = {}
    if args.variant == "on":
        table = table_from_a0(dict(np.load(args.a0)), m, args.q)
        m.corrections.restore_state(table, True)
        offsets = {table.mask_offset(int(c)) for c in table.cubes}
        out.update(shift_px=table.shift_px, angle_rad=table.angle_rad, table_cubes=table.cubes,
                   mask_offsets=np.array([table.mask_offset(int(c)) for c in table.cubes]))
        print(f"PC on, q {args.q} px: largest shift {table.largest_shift_px():.3f} px, {table.distinct_matrices()} distinct position matrices, "
              f"{len(offsets)} distinct mask offsets {sorted(offsets)}", flush=True)
    label = "off" if args.variant == "off" else f"on q={args.q}"

    # B4: the out-of-date check over the whole dataset, as the app runs it after a change
    source = analysis_scan_source(m)
    t0 = time.perf_counter()
    snapshot = take_snapshot(source)
    snapshot_s = time.perf_counter() - t0
    affines = {np.asarray(a, dtype=np.float64).tobytes() for a in snapshot.affines.values()}
    stored = read_scan(args.session / "analysis" / "scan.h5")
    outcome = check_staleness(snapshot, StoredHashes.of(stored))
    print(f"[{label}] check: snapshot {snapshot_s * 1000:.0f} ms (GUI thread), plan {outcome.plan_ms} / hash {outcome.hash_ms} / compare "
          f"{outcome.compare_ms} ms; {len(snapshot.affines)} frames, {len(affines)} distinct affines; {len(outcome.stale)} cubes out of date "
          f"({outcome.reason})", flush=True)
    out.update(stale=np.array(sorted(outcome.stale)), check_ms=np.array([snapshot_s * 1000, outcome.plan_ms, outcome.hash_ms, outcome.compare_ms]),
               distinct_affines=np.array(len(affines)))

    # the scan of the chosen cubes (in memory)
    cubes = [c for c in parse_cubes(args.cubes) if c in set(int(x) for x in source.cube_indices())]
    t0 = time.perf_counter()
    plan = build_scan_plan(source, cubes=cubes)
    plan_s = time.perf_counter() - t0
    shape = (len(cubes), len(plan.roi_ids), len(plan.wavelength_axis_nm), 2)
    mean = np.full(shape, np.nan)
    valid = np.zeros(shape, dtype=np.int32)
    t0 = time.perf_counter()
    with PeakMemory() as memory:
        for res in scan_cubes(plan.jobs, plan.settings, processes=args.processes):
            cols = list(plan.axis_positions[res.cube_pos])
            mean[res.cube_pos][:, cols, :] = res.values["mean"]
            valid[res.cube_pos][:, cols, :] = res.n_valid
    scan_s = time.perf_counter() - t0
    print(f"[{label}] scan: plan {plan_s:.1f} s, {len(cubes)} cubes / {plan.n_frames} frames / {len(plan.roi_ids)} ROIs in {scan_s:.0f} s "
          f"({plan.n_frames / scan_s:.1f} frames/s), peak memory {memory.peak / 2**30:.2f} GB", flush=True)

    # the fits: the session's metric of every sample ROI
    sample_ids = frozenset(int(i) for i in m.roi_toolbox.sample_ids(list(plan.roi_ids)))
    metric, formula = m.analysis_settings.metric_settings(), m.roi_toolbox.detection_settings().formula_key
    jobs = _inputs(plan, mean, valid, cubes, sample_ids)
    pool = TracePool()
    t0 = time.perf_counter()
    try:
        traces, _stopped = pool.run(jobs, formula, metric)
    finally:
        pool.shutdown()
    ids = sorted(traces)
    print(f"[{label}] fits: {len(ids)} sample ROIs, {metric.fit_method} / template {metric.uses_template}, {time.perf_counter() - t0:.0f} s", flush=True)
    np.savez(args.out, cubes=np.array(cubes), roi_ids=np.array(plan.roi_ids), wl=np.asarray(plan.wavelength_axis_nm), mean=mean, valid=valid,
             trace_ids=np.array(ids), traces=np.array([traces[i] for i in ids]), scan_s=np.array(scan_s), plan_s=np.array(plan_s),
             frames=np.array(plan.n_frames), peak_bytes=np.array(memory.peak), q=np.array(args.q if args.variant == "on" else np.nan), **out)
    print(f"saved {args.out}")


if __name__ == "__main__":
    main()
