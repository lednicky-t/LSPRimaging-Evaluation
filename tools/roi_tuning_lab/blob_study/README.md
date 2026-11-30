# Blob vs tuning objective: real-data study (2026-11-30)
Record: `docs/roi_tuning_objective_vs_blob_2026-11-30.md`. Read-only (autosave suspended by `analysis_stage_timing.build_modules`); nothing is written to the session.
Order: `dump_req.py` -> `run_lattice.py NAME "<roi ids>" 9 2.0` (9 x 9 at 2 px, saves `NAME.npz`) -> `analyse_a/b/d/e.py NAME`, `images_c.py "<roi ids>" NAME` (blob centroids from the frames), `run_compass.py NAME "<roi ids>" 1.0` + `analyse_f.py` (real compass run, bar / ETA).
The paths at the top of `common.py` (LbL zarr, session, scratch folder) are those of the maintainer's machine; the steps are the saved session's template metric with baseline cubes 67-123, signal cubes 159-175.
Scripts that start worker processes need their `if __name__ == "__main__":` guard (Windows spawn).

**Position tuning was removed on 2026-11-30** (git tag `roi-tuning-final` in the eva repository). `run_lattice.py`, `run_compass.py`, `dump_req.py` and `analyse_*` that read a lattice `.npz` need that tag (or a saved `.npz`); `images_c.py`, `finder_*.py`, `wide_g.py` / `wide_h.py` (on a saved `wide2.npz`) need only the current code.
