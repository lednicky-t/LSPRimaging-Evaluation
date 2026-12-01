# Blob vs tuning objective: real-data study (2026-11-30)
Record: `docs/roi_tuning_objective_vs_blob_2026-11-30.md`. Read-only (autosave suspended by `analysis_stage_timing.build_modules`); nothing is written to the session.
The paths at the top of `common.py` (LbL zarr, session, scratch folder) are those of the maintainer's machine; the steps are the saved session's template metric with baseline cubes 67-123, signal cubes 159-175.
Scripts that start worker processes need their `if __name__ == "__main__":` guard (Windows spawn).

**Position tuning was removed on 2026-11-30** (git tag `roi-tuning-final` in the eva repository), and with it the scripts that scanned a lattice (`run_lattice`, `run_compass`, `dump_req`, `analyse_a/b/e`, `../lattice_scan.py`): they exist only on that tag. What is left runs on the current code: `images_c.py` (blob centroids from the frames), `finder_*.py`, `wide_g.py` / `wide_h.py` (on a saved `wide2.npz`), and `analyse_d.py` / `analyse_f.py` (on a lattice `.npz` saved earlier).
