# Pieces of the retired ROI position tuning that were never committed (2026-11-30)

- `roi_tuning_forecast.py.txt`: the progress forecast of the compass search (work + time model; checked on 40 real ROIs: predicted / true total 0.99-1.03 from 30 to 60 % of the run).
- `uncommitted_forecast_and_relay_fix.patch`: its wiring into `roi_tuning_search.py` and the fix of `roi_tuning_task._search` (the task relayed the scan's own fraction, so the bar ran 0 -> 0.9 in every pass). Made against the tag `roi-tuning-final`; apply with `git apply --ignore-whitespace` (the commit hook trimmed trailing spaces).

Everything else of the feature is in the git tag `roi-tuning-final` (3855edd). Why it was retired: `../roi_tuning_objective_vs_blob_2026-11-30.md`.
