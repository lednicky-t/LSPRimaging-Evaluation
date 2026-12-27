# Out-of-date marks answered from lookups: Spectra and Sensorgram with thousands of ROIs (2026-12-27)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## What the timed run showed

The maintainer's timed run (`logs/lspri-20261227-150045-10164.jsonl`, LbL session: 2,921 cubes, 3,374 ROIs) had five GUI stalls inside
`scan_store.RoiStaleness.cubes` (0.7 to 12.5 s; the 12.5 s one also held the old Spectra drawing). All came right after a staleness check
finished (`ScanResultsModule.staleness_changed`) or a Sensorgram result arrived:

- **Spectra `_draw_last` -> `ScanResultsModule.stale_rois(cube, shown ROIs)`** asked `is_cube_current(cube, (i,))` once per shown ROI, and each
  of those built the column list with a Python loop over all 3,374 ROIs of the setup: 0.7 s (nothing out of date) to 2.3 s (everything) for
  1,996 shown ROIs, on every Spectra redraw and every "Save data".
- **Sensorgram `_stale_masks`**: one `stale_cubes(line's ROIs)` per line, each with the same full loop.
- **The Update button's face and the step table's note**: one question about the selection each, ~55 ms for 2,000 ROIs (a gather of 2,000
  columns from a cube-by-ROI array).

## What changed

- `RoiStaleness` carries lookups (`scan_store._StaleIndex`): ROI id -> column, cube -> row, and a ROI-by-cube copy of only the ROIs that have
  an out-of-date cell. A question costs the ROIs asked about, not the setup.
- `RoiStaleness.out_of_date_in(cube, roi_ids)` answers all shown ROIs in one pass; `ScanResultsModule.stale_rois` uses it and keeps its meaning
  (a sample is out of date through its linked reference ROIs; without a ROI-by-ROI answer every ROI of a stale cube counts; none while unknown).
- The lookups are built in `__post_init__`, where the answer is made: in the check process (or the check thread when there is none), never on
  the GUI thread. Building them transposes the cells: ~5 ms with nothing out of date, ~90 ms with everything (2,921 x 3,374), plus ~10-25 ms
  more pickling back from the process.

Same answers: a random comparison with the old column-by-column code (300 setups x 10 questions, unknown ROIs and cubes outside the setup)
and the tests `RoiStalenessTests` / `StaleRoisTests` in `tests/integration/test_lspri_scan_selected_rois.py` (a mutation that ignores linked
reference ROIs fails them).

## Numbers (2,921 cubes x 3,374 ROIs, 1,996 ROIs asked about, offscreen benchmark)

| Case | one question about 1,996 ROIs | `stale_rois` for 1,996 ROIs |
|---|---|---|
| nothing out of date | 54.8 -> 0.65 ms | 848 -> 0.58 ms |
| one ROI edited (3 cubes) | 53.9 -> 0.51 ms | 716 -> 0.59 ms |
| 0.1 % of cells | 54.7 -> 4.5 ms | 710 -> 0.66 ms |
| everything | 55.3 -> 4.8 ms | 2,327 -> 1.7 ms |

Not seen in the app yet. The in-app stalls were longer than these numbers (the session ran at ~17 GB, see
[`scan_results_memory_design_2026-12-23.md`](scan_results_memory_design_2026-12-23.md)); a new timed run shows what is left.
