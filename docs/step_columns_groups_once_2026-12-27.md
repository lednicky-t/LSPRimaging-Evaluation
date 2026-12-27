# Step columns with groups: every trace processed once (2026-12-27)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## What the timed run showed

`step_table.compute` took 27.5 s with 136 groups (the fit 1.8 s; the second time 0.3 ms) and 3.1 s with no groups
(`logs/lspri-20261227-150045-10164.jsonl`, 1,996 ROIs, 1,973 cubes, ~90 plan steps; Hampel spike rejection, Savitzky-Golay smoothing inside each step,
Range baseline).

## Cause

`compute_step_numbers` called `scan_trace.build_series` once for the ROI rows and once per group. Each call runs spike rejection, smoothing and the
baseline (`filter_traces`): with "smooth inside steps" one Savitzky-Golay call per plan step (~3 ms each, mostly scipy's fixed cost), so ~0.3 s per call
whatever the number of ROIs, 137 times. Then `step_statistics` per call: ~50 ms, a Python loop over the plan steps.

## Change

- `scan_trace.build_series` is now `process_traces` (each ROI's trace processed: spikes, smoothing, its own baseline; a ROI's result does not depend on
  the others in the batch) + `series_from` (the lines of one request from processed traces) + `add_step_values` (the per-step numbers of a list of lines in
  one `step_statistics` call). `build_series` calls the three and gives the same lines as before.
- `compute_step_numbers` processes the union of all ROIs it needs once, makes the ROI rows and each group's line from it, and computes the groups'
  per-step numbers in one `add_step_values` call.

## Numbers

Benchmark at the session's size (1,996 ROIs, 1,710 ROI rows, 136 groups + Ungrouped, 1,973 cubes, 90 steps, the session's statistics), on an idle
machine: **18.1 s -> 2.5 s** (the ROI rows alone: 2.0 s, unchanged).

Compared with the code before, all 9,235 arrays of the result: the ROI rows and everything up to the groups' per-step numbers are identical to the
bit; batching the groups' `step_statistics` changes 411 arrays by at most **8.9e-16** (summation order). Approved by the maintainer ("1e-16 is fine").
Processing once without the batched statistics gave identical numbers in 10 s.

Tests: `tests/unit/test_lspri_step_table.py` (`test_every_trace_is_processed_once_however_many_groups_are_asked`,
`test_the_rows_equal_the_sensorgram_lines_made_one_request_at_a_time`: ROI rows bit for bit, groups to 1e-12); the test of a ROI in two groups compares to
1e-12 instead of bit for bit.
