"""Run from apps/LSPRi/eva; the session paths below are the maintainer's local test data (Desktop/Data_PyTest).

How far a chromatic fit made before a rotate / flip / crop puts the ROIs when it is not re-expressed afterwards.

Stale (what the app does now): ROI at new position p' = G p is mapped with the old fit A: A p'.
Correct: the same physical point, i.e. G applied to A p (the fit re-expressed: G A G^-1).
Error = |A (G p) - G (A p)| in pixels, per ROI and per fitted wavelength run."""
import glob
import json
import re
import sys
from dataclasses import replace
import numpy as np
sys.path.insert(0, "src")
from lspr_imaging_app.image_tools.geometry.model import GeometrySettings, CropDefinition
from lspr_imaging_app.image_tools.geometry.transform import combined_geometry_affine_xy
from lspr_imaging_app.dataset import chunk_plan as cp

ROOT = "C:/Users/Admin/Desktop/Data_PyTest/"
SESSIONS = {
    "Bulk": glob.glob(ROOT + "04*/images/images_*.ome.zarr/sessions/2026-10-22_172035/session/session.json")[0],
    "LbL": glob.glob(ROOT + "LbL/*/sessions/2026-11-20_174644/session/session.json")[0],
    "Tomas": glob.glob(ROOT + "Images_Tomas/Images_Tomas_*.ome.zarr/sessions/*/session/session.json")[0],
}

def h(m):  # 2x3 -> 3x3
    return np.vstack([np.asarray(m, float)[:2, :3], [0, 0, 1]])

for name, path in SESSIONS.items():
    w, hgt = map(int, re.search(r"_(\d+)x(\d+)_\d+x\d+_", path).groups())
    raw = (hgt, w)
    d = json.load(open(path, encoding="utf-8"))
    runs = [(r["wavelength_nm"], h(r["affine_matrix"]), r["rmse_px"]) for r in d["chromatic"]["model_runs"]]
    rois = d["roi"]["rois"]
    P = np.array([[r["center_x"], r["center_y"], 1.0] for r in rois]).T
    diam = np.median([r["shape"].get("diameter_px", np.nan) for r in rois])
    scales = [np.sqrt(abs(np.linalg.det(A[:2, :2]))) for _, A, _ in runs]
    base = GeometrySettings(**{k: v for k, v in d["geometry"].items() if k in ("rotation_angle_deg", "flip_horizontal", "flip_vertical")})
    centers = P[:2].T
    lc = cp.lattice_crop(centers, raw)
    tilt = cp.lattice_tilt_deg(centers)
    edits = {}
    if lc is not None:
        edits["Auto crop"] = replace(base, crop=CropDefinition(lc.x, lc.y, lc.width, lc.height, True))
    edits[f"rotate by lattice tilt ({tilt:+.3f} deg)"] = replace(base, rotation_angle_deg=float(tilt or 0.0))
    edits["rotate 1 deg"] = replace(base, rotation_angle_deg=1.0)
    edits["flip H"] = replace(base, flip_horizontal=True)
    edits["flip V"] = replace(base, flip_vertical=True)
    print(f"\n== {name}: raw {w}x{hgt}, {len(rois)} ROIs (median diameter {diam:.1f} px), {len(runs)} fitted runs, "
          f"scale {min(scales):.5f}..{max(scales):.5f}, fit RMSE {min(r for *_, r in runs):.2f}..{max(r for *_, r in runs):.2f} px")
    if lc is not None:
        print(f"   Auto crop would be {lc.width}x{lc.height} at ({lc.x}, {lc.y})")
    for label, new in edits.items():
        G = h(combined_geometry_affine_xy(raw, base, new))
        worst = []
        for wl, A, _ in runs:
            err = np.linalg.norm((A @ (G @ P) - G @ (A @ P))[:2], axis=0)
            worst.append((err.max(), np.sqrt((err ** 2).mean()), wl))
        mx, rms, wl = max(worst)
        print(f"   {label:34s} worst ROI {mx:6.2f} px (at {wl:g} nm), RMS over ROIs at that wl {rms:5.2f} px")
