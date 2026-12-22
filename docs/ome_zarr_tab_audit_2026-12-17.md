# OME-Zarr tab audit (2026-12-17)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Last ribbon-tab audit, after `analysis_tab_audit_2026-12-17.md`. The audit itself changed no code; the fixes are in **Built** at the end. Probes are in the session scratchpad
(`zarr_audit/probe_cancel.py`, `probe_replace.py`, `probe_position.py`); they call the real `export_ome_zarr_dataset` / `PositionTable` on small
synthetic data.

**Scope.** `panels/image/export_tab.py`, `export_preflight.py`, `export_roi_layout.py`, `chunk_style_picker.py`; `DatasetModule.export_to_ome_zarr`
/ `cancel_export` / `set_chunk_grid_preview`; `dataset/io.py` `export_ome_zarr_dataset` and its writer; `storage/session_carry.py`,
`storage/session_carry_task.py`; the File > Export > Dataset as OME-Zarr... entry.

**Checked and fine:**

- Off the GUI thread: the shape probe (plain `threading.Thread`, a zarr read, never a `QThreadPool`), the export (module worker + process pool
  from `lspr_core.perf`, `run.close()` in `finally` on every exit), the session carry (own thread). Estimates are lazy while the tab is hidden.
- Raw data is never written: the export only reads the source; rotation / flip / crop are baked into the *new* dataset's pixels.
- Cancel: the button becomes Cancel, the module raises, the task indicator says "cancelled", a prepared session carry is discarded.
- Session carry: snapshot taken at the click (edits made during a long export do not leak in); a failed / cancelled carry removes its
  half-written session and index entry. ROIs and chromatic models move by the frame origin, masks are resampled as at every use.
- Range and Skip excl. give a shorter stack with its own cube numbers; the dark wavelength is always kept; an empty result is refused.
- The File-menu entry only brings the tab forward.

## Bugs

**B1. Exporting again with the same settings deletes the earlier export, including every session saved in it, without asking.** The folder
name is built from the settings (`build_ome_zarr_export_folder_name`), so a second export of the same dataset with the same chunk / shard /
compression into the same parent folder lands on the same name. `export_ome_zarr_dataset` then writes to a temporary sibling and, on success,
renames the old folder aside and deletes it (`shutil.rmtree(backup_path)`). A dataset's sessions live **inside** its folder (`<name>.ome.zarr/sessions/`),
so they are deleted with it: ROIs, masks, `scan.h5`, everything done on the exported dataset. Probe (`probe_replace.py`): a session saved in
the first export does not survive the second one; nothing is left next to it. The tab's docstring lists "no destination-collision dialog" as
a scoped-down feature, but its consequence (sessions lost) was not written down.
Fix options (decision needed):
  (a) **Never replace**: if the name is taken, add `_2`, `_3`, ... (no dialog, nothing is ever deleted). Simplest, cannot lose data.
  (b) Ask (Replace / Keep both / Cancel), and on Replace keep the old folder's `sessions/` by moving it into the new export.
  (c) Ask, and on Replace delete as today (the dialog then says sessions are deleted).
  Recommendation: (a); it follows "undo instead of guards" and the rule that data is never deleted without explicit approval.

**B2. A cancelled (or failed) first export leaves a broken folder behind.** When the destination does not exist yet, the export writes
straight into it; the temporary-sibling path is used only when replacing. On cancel the folder keeps `zarr.json`, the array and the shards
written so far (`probe_cancel.py`). The loader refuses it with a clear message ("missing its completion metadata"), so nothing is misread,
but the user has to find and delete it by hand, and a later same-named export replaces it via B1's path.
Fix: always write to the temporary sibling and rename at the end (one path for both cases; the cleanup on failure is already there).

**B3. The session carry copies the position correction unchanged, so its rotation centre is wrong in the exported dataset.** The position
table lives in processed space and rotates each cube about the centre of `shape` (the processed plane). The exported grid is processed space
shifted by the frame origin and, with padding, larger, but `carry_session` copies `position_correction` as-is (`dataclasses.replace` leaves
it), and restoring a session does not check the table's `shape` against the image. ROIs and chromatic models *are* moved; this one part is
not. Size (`probe_position.py`, LbL plane 1275 x 799, 64 px padding frame):

| Cube rotation | copied table off by up to |
|---|---|
| 7e-5 rad (LbL measured) | 0.003 px |
| 2e-3 rad (the golden check's synthetic case) | 0.08 px |

The tab always builds lossless (padding) frames, so the larger error of a trimming frame cannot happen from the UI. Negligible on the LbL
data, but silently wrong, which the carry module exists to prevent (its docstring: "it would be wrong, and silently so").
Fix: carry it with the existing exact method: `PositionTable.following_geometry(shift by -origin, stored_shape)` (written for rotate / flip /
crop, 2026-12-16), and record it in the carry report. No change to any stored number of the source session.

## Small

**S1. "No images are left" is said only after the folder dialog and the drive check.** `_on_export_clicked` asks for a folder and may show the
preflight dialog before checking that Range / Skip excl. leave any image. Fix: check first.

**S2. The folder dialog's title still says "Choose export location for Stack to Zarr"**, the old name. Fix: "Export the dataset as OME-Zarr:
choose a folder".

**S3. `export_axes()` is worked out four times per click** (`_check_layout_for_drive` twice, `_build_export_folder_name` twice). Cheap
(list filtering), but the four calls could disagree if the Range changed in between (it cannot today: all on the GUI thread in one call).
Fix: compute once in `_on_export_clicked` and pass it down. Readability only.

## Not changed

- The export writer itself (`_export_ome_zarr_dataset_to_path`): identical files at any worker count is pinned by
  `tests/integration/test_lspri_export_workers.py`; nothing found.
- No name prompt, no plan confirmation: still scoped down on purpose (tab docstring).

## Decisions (maintainer, 2026-12-17)

- B1: **always ask** when the name is used: rename (Keep both) or Replace.
- B2: yes, and a temporary folder left by an interrupted export must be removable too.
- B3, S1-S3: fix.

## Built (2026-12-17)

- **B1** (`panels/image/export_tab.py` `_choose_destination`, `panels/image/export_destination_dialogs.py` `ask_name_taken`): a used name asks
  **Keep both** (default; the first free `<name>_2.ome.zarr`, `_3`, ...) / **Replace** (says how many sessions are deleted with the old
  export, "cannot be undone") / Cancel. The writer itself now **refuses** an existing destination (`FileExistsError`) unless called with
  `replace_existing=True`, so no other caller can replace silently either.
- **B2** (`dataset/export_destination.py`, `dataset/io.py`): every export is written to `<name>.exporting-<pid>-<hex>.ome.zarr` and renamed
  when finished; Cancel and errors delete it. For a folder left by a killed app, before each export the tab lists the chosen folder's
  leftovers (`find_interrupted`; a temporary folder whose writing process still runs is left out, judged by the process id in its name and
  the process's start time, so a reused id does not count) and offers **Delete them** / Keep them / Cancel (`ask_leftovers`; deleted on a
  thread, result in the status bar). A `.replaced-tmp-` folder is offered only when the new export is in place; without it, it is the only
  copy of the old export and the dialog says how to restore it (rename), never deletes it.
- **Found while building B2, fixed:** on Cancel the writer called `shutdown(wait=False, cancel_futures=True)`, after which the pool forgets
  its manager thread, so the `shutdown(wait=True)` in `finally` no longer waited: the export returned with up to 4 workers still writing
  (probe: 4 child processes alive at return, 0 after 0.2 s). Now one `shutdown(wait=True, cancel_futures=True)`: queued shards dropped,
  running ones finished, then the temporary folder is deleted (0 children at return).
- **B3** (`storage/session_carry.py` `carry_position_correction`): the table is moved with `PositionTable.following_geometry` (shift by the
  frame origin, shape = the stored grid); a point lands on the same feature to 1e-9 px. The carry report and `derived_from.json` record the
  number of cubes (`lspri_session_origin` 1.0 -> 1.1, additive).
- **S1** the empty-axes check comes before the folder dialog; **S2** the dialog says "Export the dataset as OME-Zarr: choose a folder";
  **S3** `export_axes()` once per click, passed to the drive check, the folder name and the export (`_exported_part(cubes, wavelengths)`).
- Tests: `tests/integration/test_lspri_ome_zarr_export_destination.py` (new, 13), `tests/unit/test_lspri_session_carry.py`
  (`PositionCorrectionCarryTests`, 3), `test_lspri_cube_wavelength_range.py` follows the new `_exported_part` signature.
- Not looked at by eye: the two dialogs.
