"""Benchmark A1 of `docs/corrections_unification_plan_2026-12-06.md`: scan the session's ROIs over chosen cubes with the chromatic correction (CC)
only, with CC + the position correction (PC) per frame (E1, exact), and with CC + one PC per cube (median over the cube's measured wavelengths).

Read-only and in memory: autosave is suspended (`analysis_stage_timing.build_modules`), the scan writes no file, the result goes to ``--out``.
The PC comes from an A0 result (``a0_position_full.py --out``).

Composition: the frame's matrix is T(c, l) = P(c, l) o C(l), CC first (reference wavelength -> l in the CC's reference cube), then PC (position
reference cube -> cube c at l). Both are "reference pixel -> frame pixel" in processed image space. If the CC was fitted on another cube k than the
position reference r, PC is re-based on k: P'(c, l) = P(c, l) o P(k, l)^-1, so the CC's own cube gets no position correction. Ignore masks follow
the CC only (see `with_pc`: per-frame mask warps ran out of memory). An unmeasured frame gets its cube's median; a cube with none, no PC.

    python tools/corrections_bench/a1_scan_variants.py --dataset <zarr> --session <session> --a0 <a0.npz> --cubes 1-144,600-700 --out <a1.npz>
        [--variants cc,pc_frame,pc_cube] [--processes N]
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
import analysis_stage_timing as st  # noqa: E402  (puts the app's sources on sys.path)
import numpy as np  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from lspr_imaging_app.analysis.scan import scan_cubes  # noqa: E402
from lspr_imaging_app.analysis.scan_jobs import build_scan_plan, source_from_modules  # noqa: E402
from lspr_imaging_app.dataset import io  # noqa: E402
from lspr_imaging_app.image_tools.chromatic.affine import compose_affine_matrices, invert_affine_matrix  # noqa: E402
from lspr_imaging_app.image_tools.position.rigid import rigid_matrix  # noqa: E402

_QT_APP = None


def parse_cubes(text: str) -> list[int]:
    out: list[int] = []
    for part in text.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return sorted(set(out))


def position_tables(a0: dict) -> tuple[dict, dict]:
    """(per frame, per cube) -> 2x3 PC matrices from an A0 result. Per cube: median shift and angle of the cube's measured frames."""
    h, w = (int(v) for v in a0["shape"])
    centre = ((w - 1) / 2.0, (h - 1) / 2.0)  # the engine's rotation centre (`rigid.py`: o = the image centre)
    cube, wl, dx, dy, ang, ok = (a0[k] for k in ("cube", "wavelength_nm", "dx", "dy", "angle_rad", "measured"))
    per_cube: dict[int, np.ndarray] = {}
    for c in np.unique(cube):
        sel = (cube == c) & ok
        if sel.any():
            per_cube[int(c)] = rigid_matrix((float(np.median(dx[sel])), float(np.median(dy[sel]))), float(np.median(ang[sel])), centre)
    per_frame: dict[tuple[int, float], np.ndarray] = {}
    for i in range(len(cube)):
        key = (int(cube[i]), float(wl[i]))
        if ok[i]:
            per_frame[key] = rigid_matrix((float(dx[i]), float(dy[i])), float(ang[i]), centre)
        elif int(cube[i]) in per_cube:
            per_frame[key] = per_cube[int(cube[i])]
    return per_frame, per_cube


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", type=Path, required=True)
    ap.add_argument("--session", type=Path, required=True)
    ap.add_argument("--a0", type=Path, required=True)
    ap.add_argument("--cubes", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--variants", default="cc,pc_frame,pc_cube")
    ap.add_argument("--processes", type=int, default=None)
    args = ap.parse_args()

    global _QT_APP
    _QT_APP = QApplication.instance() or QApplication([])  # the modules are QObjects; kept for the whole run
    dataset = st.load_one(args.dataset)
    modules, _state = st.build_modules(dataset, args.session)
    assert modules.session_autosave._suspended, "autosave must be off: an edit would be saved into the real session"
    source = source_from_modules(
        dataset=modules.dataset, frame_roles=modules.frame_roles, roi_toolbox=modules.roi_toolbox, geometry=modules.geometry,
        background=modules.background, chromatic=modules.chromatic, mask=modules.mask, records=io.dataset_record_map(dataset),
    )  # CC only, on purpose: this bench composes its own PC variants on top (the docstring); never `modules.corrections` here
    eng = modules.reference_inputs
    mode, trimmed = eng.reference_exclusion_mode(), eng.trimmed_mean_fraction
    cc = modules.chromatic.settings()
    a0 = dict(np.load(args.a0))
    reference = int(a0["reference_cube"])
    cc_cube = int(cc.reference_spectral_cube_index)
    print(f"CC applied: {cc.chromatic_correction_enabled}; CC reference cube {cc_cube}; position reference cube {reference}; "
          f"exclusion {mode}; timeline {source.has_timeline()}", flush=True)
    if not cc.chromatic_correction_enabled:
        print("WARNING: the session does not apply the chromatic correction; 'cc' below means no correction at all.")
    frame_pc, cube_pc = position_tables(a0)

    def rebased(table: dict) -> dict:
        """P'(x) = P(x) o P(k)^-1 with k the CC's cube (per frame: same wavelength), when the CC's cube differs from the position reference."""
        if cc_cube == reference:
            return table
        out = {}
        for x, m in table.items():
            base = table.get((cc_cube, x[1]) if isinstance(x, tuple) else cc_cube)
            if base is None:
                base = cube_pc.get(cc_cube)
            out[x] = m if base is None else compose_affine_matrices(m, invert_affine_matrix(base))
        return out

    frame_pc, cube_pc = rebased(frame_pc), rebased(cube_pc)

    def with_pc(lookup):
        def affine(cube, wl):
            c = np.asarray(source.chromatic_affine(cube, wl), dtype=np.float64)
            p = lookup(int(cube), float(wl))
            return c if p is None else compose_affine_matrices(p, c)

        # Ignore masks keep the CC-only warps (2026-12-06): warping them with the per-frame matrix made one full-plane mask per frame
        # (11,544 masks, 12.1 GB for 444 cubes) and ran out of memory. Same masks in every variant, so the variants differ only in the ROI
        # layout; the masks lag the position by at most ~0.45 px here.
        return dataclasses.replace(source, chromatic_affine=affine)

    variants = {
        "cc": source,
        "pc_frame": with_pc(lambda c, w: frame_pc.get((c, w), cube_pc.get(c))),
        "pc_cube": with_pc(lambda c, w: cube_pc.get(c)),
    }
    cubes = [c for c in parse_cubes(args.cubes) if c in set(int(x) for x in source.cube_indices())]
    out: dict[str, np.ndarray] = {}
    roi_ids = wl_axis = None
    for name in args.variants.split(","):
        plan = build_scan_plan(variants[name], cubes=cubes, exclusion_mode=mode, trimmed_fraction=trimmed)
        if roi_ids is None:
            roi_ids, wl_axis = list(plan.roi_ids), np.array(plan.wavelength_axis_nm)
        assert list(plan.roi_ids) == roi_ids
        shape = (len(cubes), len(roi_ids), len(wl_axis), 2)
        mean, std = np.full(shape, np.nan), np.full(shape, np.nan)
        nval = np.zeros(shape, dtype=np.uint32)
        t0 = time.perf_counter()
        # Whole-plane reads (same numbers, `lspri-scan.md`): the worker's read-plan cache (`scan.py` `_read_plan`) has no size limit and keeps
        # each ~9 MB layout alive, so one layout per frame ran out of memory (2026-12-06).
        settings = dataclasses.replace(plan.settings, partial_reads=False)
        for res in scan_cubes(plan.jobs, settings, processes=args.processes):
            cols = list(plan.axis_positions[res.cube_pos])
            mean[res.cube_pos][:, cols, :] = res.values["mean"]
            std[res.cube_pos][:, cols, :] = res.std
            nval[res.cube_pos][:, cols, :] = res.n_valid
        took = time.perf_counter() - t0
        print(f"{name}: {len(plan.jobs)} cubes, {plan.n_frames} frames, {len(roi_ids)} ROIs in {took:.0f} s ({plan.n_frames / took:.1f} frames/s)", flush=True)
        out[f"mean_{name}"], out[f"std_{name}"], out[f"nval_{name}"], out[f"seconds_{name}"] = mean, std, nval, np.array(took)
    np.savez(args.out, roi_ids=np.array(roi_ids), wl=wl_axis, cubes=np.array(cubes),
             sample_ids=np.array(sorted(int(i) for i in modules.roi_toolbox.sample_ids(roi_ids))), **out)
    print(f"saved {args.out}")


if __name__ == "__main__":
    main()
