# Start-up staleness check: why 32-37 s, why every cube out of date (2027-01-01)

> **Status: open.** A1, A2 and B1 built 2027-01-02 (maintainer's choice; unseen in the app); B2 and C not built. All open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## What the logs show

Every start of the LbL session (`2026-12-23_163051`, 3,754 ROIs x 1,973 cubes = 7,406,642 cells) since 2026-12-27 logs
`analysis.scan_checked stale_cubes=1973 cubes=1973 reason=-`, taking 32-46 s (`cpu_ms` 30-42 s) in the check process; start-up is "ready"
only after it (42-58 s). Parts in the 12-31 run: plan 3.8 s, `hash_ms` 17.5 s, `compare_ms` 13.5 s.

## Why every cube is out of date: the numbers really are

Reproduced outside the app (scratchpad `stale_check_real.py`, `stale_recipe_diff.py`; read-only, autosave suspended): **every one of the
7.4 million cells differs**, none is "never computed", none is an old-formula stamp. The file holds one recipe; against the current one:

| Recipe field | In `scan.h5` | Now | From |
|---|---|---|---|
| `algorithm_version` | 2 | 3 | ignore-mask edge strip (`ignore_mask_edge_extension`, 2026-12-24) |
| `background.working_field_version` | absent | 1 | working field (`field_of_view_mask`, 2026-12-25) |
| `geometry.measurement_anchor*` | e.g. x 213.52 | x 160.52 (-53, -58 px) | measured area only, no padding (reader crop, 2026-12-25) |

The ROIs moved by the same (-53, -58) px (ROI 1: stored centre (57.5, 199.5), now (4.5, 141.5)), so they still cover the same camera pixels.
The check is right: the scan was written before these three changes and has not been updated since. **The numbers shown in this session
come from the version-2 scan**; Update (all cells) makes them current.

## Why it costs 30 s

- **Hash pass, ~14 s.** `scan_fingerprint.cell_hashes` makes one blake2b per cell in a Python list: 7.4 million calls. cProfile: 15.4 s in
  the loop itself, 4.8 s `digest`, 2.1 s `int.from_bytes`. In this session background removal excludes the ROIs and the masks
  (`layout_is_global` and `masks_are_global` both true), so each cell is `blake2b(cube digest 16 B + roi id 8 B + position 8 B)`.
- **Second pass, ~13 s ("compare").** `scan_store.compare_staleness` calls `stamped_by_previous_formula` when any cell differs: a whole
  second `cell_hashes(plan, local_masks=False)`. That pass can find something only when the masks are hashed locally. With
  `masks_are_global` true (this session), `local_masks=False` gives **the same hashes as the first pass**, so it can never find a cell.
  It also can never match a cell whose stored recipe differs from the current one: the recipe digest is the first input of every cell hash.

## Options

| | What | Answer | Gain on this session | Cost / risk |
|---|---|---|---|---|
| A1 | Cells whose stored recipe (`state/recipe_id` -> its stored digest) is not the current one are out of date without hashing | same | now: 37 s -> ~5 s (snapshot + plan) | small; only when the recipe changed (any change to a scan setting, version bump) |
| A2 | Second pass only when it can find something: masks hashed locally, only cubes with a differing stored cell | same | -13 s at every check where anything differs (ROI edit, start-up after edits) | small |
| B1 | Same-bits hash loop: one prefix hasher per cube, `copy()` per cell, digests joined and read as one uint64 array | same bits | hash pass 14.4 -> 8.7 s (measured, synthetic 3,754 ROIs) | small |
| B2 | Cubes spread over a few processes (`lspr_core.perf`) | same bits | est. ~3 s on 4 cores with B1 (not measured) | ~150 MB per extra process; a pool to register |
| C | Cheaper hash formula (numpy mixing of cube digest and ROI part) | new stamps | hash pass -> < 0.5 s (estimate) | **format change**: every existing file needs old-stamp recognition (one slow check per file) or a rescan; needs approval |

Suggested: A1 + A2 + B1 (exact, no format change). After an Update the check would cost the hash pass alone (~9 s with B1, ~3 s with B2
too) instead of 14 s, plus 13 s more after any edit today.

## Built: A1 + A2 + B1 (2027-01-02)

- **A1** `scan_store.cubes_to_hash`: the header now carries each recipe's `digest` attribute (`ScanHeader.recipe_digests`, also on
  `StoredScan` and the display's header); `StoredHashes` carries `recipes_in_rows` (which recipes each cube row holds, ~10 ms) and the digests
  to the check process; `cell_hashes(plan, cubes=...)` hashes only those cubes; `compare_staleness(..., hashed=...)` marks every cell of the
  others out of date. A recipe without a digest attribute is hashed as before.
- **A2** `scan_fingerprint.previous_formula_is_the_same`; `stamped_by_previous_formula` returns at once when it holds, and otherwise hashes
  only the cubes with a differing stamp. The scan task's restamp step gains the same.
- **B1** in `cell_hashes`: one prefix hasher per cube, `copy()` per cell, digests joined and read as `<u8` (0 -> 1). Bit for bit the same
  hashes as before (pinned by digests of the fixture's hashes made with the old loop).
- Log: `analysis.scan_checked` has `hashed_cubes`.

Real LbL session, outside the app (scratchpad `stale_after.py`; "before" from `stale_check_real.py` the day before, same machine):

| Case | Before | After | Answer |
|---|---|---|---|
| The file as it is (every cube another recipe) | ~29 s (plan 1.6, hash 13.9, second pass 13.1) | 3.5 s (plan 3.3, hash 0, compare 0.2) | same: all 7,406,642 cells |
| A current file (as after an Update; simulated stamps) | ~15.5 s | 13.8 s (hash 11.5) | nothing out of date |
| A current file after one ROI edit (simulated) | ~28.6 s | 15.1 s | that ROI in every cube |

The hash pass on real plans gained less than the synthetic loop (13.9 -> 11.5 s, not 8.7 s); B2 (processes) would be the next step.

## Late check answer after the window closed (2027-01-02)

The LSPRi suite run after the build had `test_lspri_cube_wavelength_range.py` crash once at exit (passed on retry): the check's answer
(`staleness_changed`) reached `show_out_of_date` in `app_wiring/analysis_scan.py` after the Analysis tab was deleted (`RuntimeError: wrapped
C/C++ object of type QToolButton has been deleted`). Every wiring closure there that touches the tab now connects through
`app_wiring/owned_connections.connect_while_alive`: the slot does nothing once the tab is destroyed (the connection stays: `disconnect` on a
signal whose sender was deleted first crashes PyQt). Pinned by `test_lspri_owned_connections.py` and `test_lspri_analysis_scan_row.py`
(`test_a_late_signal_after_the_tab_is_gone_reaches_nothing`, which gives the same errors with a plain connect). Other `app_wiring` modules
with closures that touch widgets were not changed.
