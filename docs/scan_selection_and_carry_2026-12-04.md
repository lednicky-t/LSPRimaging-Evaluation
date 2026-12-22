# Scan of selected ROIs; results kept when the ROI list changes (2026-12-04)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Maintainer request: Update and Complete scan work on the selected ROIs (all when nothing is selected), and adding or removing a ROI must not
make the whole dataset be read again.

## Selected ROIs

- `analysis/scan_scope.roi_scope`: the selection, plus the reference ROIs linked to selected samples. Empty selection = every ROI.
- `ScanTask.start(roi_ids=...)`: only those rows are written, in the cubes that need it (Update) or in every cube (Complete scan). A cube is
  computed whole when more than half its ROIs need computing; still only the wanted rows are written.
- Other rows stay as they were. Out-of-date ones keep their old hash, so they are still marked. `state/layout_id` and the acquisition times
  of such a cube describe the latest write only.
- The Update button's tooltip, menu entries and "i" text say when a scan is limited.
- A session restores its ROI selection, so a reopened session can start limited.

## Changed ROI list

Before: any change of the ROI ids moved `scan.h5` to `scan.previous.h5` and everything was read again. Now `ScanStore.prepare` carries a cell
into the new file when its stored hash matches the hash of the ROI's current inputs, remade under its old number and row
(`cell_hashes(identities=...)`): "same hash => same numbers" (`analysis/scan_carry.py`). Reordering (same ids, other ROIs) is covered too.
The stored layout JSON only suggests which row to test.

Not carried (scanned again; the old file stays in `scan.previous.h5`, one backup slot):

- cells that were already out of date;
- everything, when background removal cuts the ROIs out of its estimate (every number then depends on every ROI);
- cells whose hash differs for any other reason, e.g. a ROI whose neighbours inside its ring changed;
- changed wavelength or cube lists (behaviour unchanged).

No change of the file format and of any computed number (`SCAN_ALGORITHM_VERSION` stays 1).

Known, not changed: group averages skip missing values (`statistics.aggregate_traces`), so where some members of a group have no numbers
the average is made of the others. Scans of selected ROIs make that state easier to reach.

## Out-of-date marks per ROI, and the affected neighbours (built the same day)

Found by the test run: marks were kept per cube. Moving ROI 1 can also put a neighbour out of date (its ring leaves out ROI 1's pixels);
Update with only ROI 1 selected left the neighbour stale, so the plots still said ROI 1 was "OUT OF DATE, press Update" and pressing did
nothing. The maintainer chose both fixes.

**A. A selected scan reads the ROIs the edit put out of date** (`analysis/scan_neighbours.py`). A cell outside the selection is added when
it is out of date, had numbers before, a selected ROI is out of date in the same cube, and that ROI can reach its ring, where it is now or
where any layout recorded in the file puts it (the "moved away" case). With background removal that cuts the ROIs out of its estimate this
is every ROI. Never-scanned ROIs are not filled in. The reach test only chooses extra work: every number is still the scan's own, and a ROI
missed stays marked. Old layouts are looked up by ROI number, so after a deletion or reordering it can take too many or too few. The status
line says how many were added.

**B. Marks per ROI** (`scan_store.RoiStaleness`, `ScanResultsModule.stale_cubes(roi_ids)`): each display judges the ROIs it shows, a
sample's linked references counting with it. Spectra dims only the stale ROIs and names them; each Sensorgram line carries its own marks
(the status line and the exported `out_of_date` column mean "any line shown"); the ROI table's note is about its rows; the Update button
answers for what a click would read and its tooltip says how many cubes are out of date for other ROIs only. After a ROI is added, the file
still has to be made again, but ROIs whose stored hash fits are no longer shown as out of date.

Tests: `tests/integration/test_lspri_scan_selected_rois.py` (numbers compared with a full scan from scratch),
`test_lspri_analysis_scan_row.py`, `test_lspri_spectra_panel.py`, `test_lspri_sensorgram_panel.py`, `test_lspri_reference_roi_wiring.py`.
Not checked by eye, not tried on a real dataset; the extra time of the new reach test and per-line marks was not measured on a large one.
