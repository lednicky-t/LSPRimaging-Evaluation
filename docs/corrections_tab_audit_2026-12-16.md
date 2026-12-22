# Corrections tab audit (2026-12-16)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Fourth ribbon-tab audit, after `image_tools_tab_audit_2026-12-16.md`, `mask_tab_audit_2026-12-16.md` and `roi_tab_audit_2026-12-16.md`.
This audit changed no code. The probes are in the session scratchpad (`corr_audit/probe_tab.py`, `probe_tab2.py`, `probe_ignored.py`,
`probe_perf.py`); they drive the real `ImagePanel` with the synthetic chromatic sweep of `tests/_lspri_chromatic_synthetic.py`.

**Scope.** The Corrections ribbon tab and what its buttons call:

- Chromatic group: `panels/image/chromatic_tab.py` (Run, settings popover, Clear, wand, landmark view toggles),
  `image_tools/chromatic_auto_task.py` (the run's thread and how its result is installed), `image_tools/chromatic/module.py`,
  `chromatic/stability.py`, `panels/image/chromatic_stability_dialog.py` (skimmed).
- Position group: `panels/image/position_group.py`, `position_presenter.py`, `selection/position_check_module.py`,
  `image_tools/corrections/module.py`, the top of `corrections/position_table.py`.

**Not read line by line:** the landmark method (`chromatic/auto_landmarks.py`, `wavelength_interpolation.py`, `affine.py`), the position
engine (`image_tools/position/`, `analysis/position_check.py` apart from its pool), `position_window.py`, `position_effect_*`,
`landmark_overlay.py`.

**Checked and fine:**

- The run reads planes on a plain `threading.Thread` (zarr rule), reports progress, and can be cancelled; a cancelled run installs nothing.
- Installing a result is one undo step ("Automatic chromatic correction"), all-or-nothing on a `ValueError`.
- The wand is one undo step and really switches the correction off for every consumer (`affine_for` gate).
- The chromatic fit and the position table follow rotate / flip / crop made **after** the run (`follow_geometry`, exact algebra).
- The position check: worker processes take their count from `lspr_core.perf` and close the run in a `finally`; a run of an earlier
  dataset or session is dropped (epoch); a result is out of date after a geometry change or a reference-cube change, and an out-of-date
  result is never turned into a correction.
- A session's position block that cannot be read is left out and the correction stays off.
- Cost on the GUI thread: installing a result on a 2,655-cube x 26-wavelength dataset takes 31 ms (26 runs stored, not 69,030 records).

## Bugs

**B1. Run refuses without any visible message.** The tab's status label and progress bar were hidden when the status bar's task indicator
took over (`_status.setVisible(False)`). The checks made before a run starts (no reference frame yet, reference frame is the dark or an
ignored frame, reference cube with fewer than two wavelengths) only write that hidden label, and they never reach the task indicator. The same
holds for `ChromaticAutoDetect.start`'s own "needs at least two wavelengths" (`failed` without `task_finished`). Probe: Run with no reference
frame: status text "Choose a reference frame first ...", label visible `False`, task indicator told nothing. In the app: you press play and
nothing happens. This is likely in Find-reference mode, where the reference is `None` while it is still being found.
Fix: send these messages to the status bar (`status_message`, as the Position group does). Then the hidden label and bar can go (C1).

**B2. "Check stability across dataset" makes the whole Run fail on a dataset whose last cube is incomplete.** The check loads the
reference cube's sampled wavelengths in each probe cube. The probe at 100 % is the last cube, which is short of wavelengths when an
acquisition was stopped. `DatasetModule.wavelengths_for_cube` calls that "an ordinary occurrence". `load_plane` raises `KeyError`, which is not
an `AutoLandmarkError`, so `run_stability_check` does not catch it per cube. The thread's catch-all turns it into "Unexpected error: 'No
record found for spectral_cube_index=2, wavelength=580.0'". **The reference cube's correction, already computed, is thrown away** (probe:
`fitted False`). Fix: a probe cube that cannot be read gets an error row (as a cube whose landmarks cannot be followed already does), and the
check never stops the reference fit from being installed. Possibly also probe only cubes that have every sampled wavelength.

**B3. A run that finishes while you are dragging (a ROI, a crop, a rotate line) is lost, and the task indicator stays "running".**
`apply_automatic_result` opens its own undo batch, and `begin_batch` raises when a batch is already open (a drag keeps one open from press to
release). The `RuntimeError` is not the `ValueError` that `_on_finished` catches, so it escapes the slot. `running_changed(False)` has already
gone out, but `task_finished` never does. Probe: Run, `begin_batch("Move ROIs")`, wait: error `Undo batch 'Move ROIs' is already open`,
`fitted False`, `task_finished` never emitted, status "Not computed". Run takes tens of seconds, so a drag at the moment it ends is quite
possible. Fix: if a batch is open when the result arrives, hold the result and install it when the batch closes (or at the next event-loop
turn after it). Always emit `task_finished`.

**B4. A rotate / flip / crop made while Run is running gives a correction measured in the old image.** The thread takes the geometry
when Run starts. `follow_geometry` moves what is stored at the time of the edit, and that is not yet the new result. The result then lands
unchanged on the new geometry. Probe (horizontal flip): the 610 nm translation is −1.373 px if the flip came during the run, and −1.847 px if it
came before. **The correction is ~0.5 px off, with no warning.** Fix: when the geometry differs from the one the run started with, either refuse to
install ("the image was rotated / flipped / cropped during the run: run again") or carry the result through the same conjugation that
`follow_geometry` uses. Refusing is simpler and cannot be wrong.

**B5. Opening another dataset (or closing this one) while Run is running mixes the datasets.** The thread reads planes through the live
`DatasetModule.load_plane`, so after the switch it reads the **new** dataset's frames, under the old dataset's keys. Probe: switching to a
blank dataset mid-run made the run fail with "Only 0 of 15 landmarks could be followed". With a second real dataset of the same size it could
install a correction made from two datasets. Closing gives "Unexpected error: No dataset is loaded." The position check already handles this
(epoch, `clear` on `dataset_cleared`). Fix: cancel the run on `dataset_cleared` / `dataset_loaded` / session change, and drop a result whose
dataset is gone.

**B6. Frames ignored when Run is pressed get no chromatic correction, even after they are un-ignored.** `image_keys` (the frames a model
is made for) leaves out every frame that `is_spectral` refuses, so the ignored ones get none. `affine_for` then returns the identity for
them. Probe: cube 5 and 600 nm ignored at Run time, then un-ignored: `a00` 1.0255 on cube 4 at 610 nm, **1.0 on cube 5** and 1.0 at 600 nm.
These frames are then scanned uncorrected next to corrected ones, and nothing says so. The correction is static per wavelength and is
interpolated between the sampled wavelengths anyway, so nothing is gained by leaving these frames out. Fix: keep ignored frames out of the
landmark **tracking** (reference cube) only, and make models for every non-dark frame of the dataset.

**B7. Clear leaves the correction in place when there are no landmarks.** `_on_clear` calls `clear_landmarks`, which is a no-op without
landmarks, so the fitted models stay. The wand then turns the "cleared" correction back on. Probe: models without landmarks, then Clear:
`fitted True`. This is rare: a session holding models but not their landmarks, or a future import. Fix: a `clear_correction` command that
drops models and landmarks together (one undo step).

**B8. Switching the position correction on makes two undo steps.** `PositionPresenter._apply_toggled` calls `set_position_table`
(the step "Position correction table") and then `set_position_enabled` (the step "Position correction on/off"). Each pushes its own step.
The first Ctrl+Z switches it off; the second Ctrl+Z seemingly does nothing (it takes away a table that is no longer applied). Found by
reading the code, not probed. This is the same class as the Image tools audit's "one step per command". Fix: wrap both in one batch.

**B9 (minor). The settings popover's "N of M wavelengths" can disagree with what Run tracks.** `_refresh_spread_hint` leaves out only the
dark frame. Run also leaves out ignored frames (`_is_spectral`). With an ignored wavelength in the reference cube the hint counts one too many.
Fix: use `_is_spectral` in the hint.

## Performance

Nothing slow found on the tab itself. Building the run's frame list and installing the result are 2 ms and 31 ms on a 2,655 x 26 dataset.
The cost after a result is installed is in the listeners of `chromatic_model_changed` / `transform_changed` (ROI overlay, staleness). That
belongs to the audits of those parts and was not measured here.

## Behaviour worth a decision

**D1. The position correction is not re-based when the chromatic correction is re-run on another cube.** The table is built so that
the chromatic correction's cube is not moved (`base_cube`, `P'(c) = P(c) o P(k)^-1`). A chromatic Run on a reference frame in another cube
changes that cube. The applied position table keeps the old base, so the cube where the new landmarks were measured is now moved by its
own position shift (up to the table's largest shift). The position check also goes out of date (the reference cube changed), and the wand's
tooltip says so, but the old table stays applied. Options: (a) re-base the applied table on the new cube (the same exact algebra
`build_table` uses, in the same undo step as the Run); (b) switch the position correction off, with a status-bar message; (c) leave it as
it is today. Recommended: (a). Science-relevant, so this is your decision.

**D2. A second stability check opens a second result window and leaves the first one open.** Should the new window replace the old one,
or should both stay open so the two can be compared? Today both stay.

## Code refinement

- **C1.** Remove the hidden status label, the hidden progress bar, the hidden trailing `_separator` and `_StatusLabel` from `chromatic_tab.py`
  once B1 sends messages to the status bar. Update the module docstring: it still describes "Status states the last result in one line" and
  the three groups / gear button of before 2026-12-15.
- **C2.** `ChromaticModule.add_landmark`, `remove_landmark`, `set_grid_bounds` and `clear_grid_bounds` have no caller in the app. They are the
  old app's manual landmark editing and search rectangle; automatic Run has no search rectangle. `set_grid_bounds` is used only in
  `test_lspri_chromatic_follows_geometry.py`. The `chromatic_grid_bounds` **field** stays (it is in the session file). Removing the commands
  is about 120 lines. The test would set the field through `restore_state` instead.
- **C3.** `ChromaticModule`'s module docstring (~110 lines) is mostly build history from 2026-09; a short "what it owns, what it exposes"
  with a pointer to the build log would read better.
- **C4.** `sample_wavelengths_for_cube` drops `0.0` by literal; use `is_dark_frame_wavelength` like the rest of the app.

## Suggested order

B3, B2, B5, B4 (lost or wrong results), then B6 (science correctness on un-ignored frames), B1 (invisible refusals) with C1, then
B8, B7, B9. D1 needs your choice before it is built.

## Built (same day)

Maintainer: D1 (a), D2 leave both windows open; "continue with fixes", then "do C2-3". Built: B1-B9, D1 (a), C1-C3. Not built: C4 (it would need a second copy of the dark-frame constant, because
`image_tools` may not import `dataset`; the literal now carries a comment naming the constant instead).

- **B1:** `ChromaticCorrectionTab.status_message`, connected to the panel's status bar (`ribbon_build`). `_refuse` is used for the checks
  before a run.
- **B2:** the tab probes only cubes that have every wavelength of the reference cube, so the last probe is the last complete cube.
  `run_stability_check` turns a `KeyError` (missing image) into an error row. The thread catches any other failure of the check, logs it
  and installs the reference correction anyway (`AutoDetectSummary.stability_error`, also in the task indicator's message).
- **B3:** `ChromaticAutoDetect` holds a finished result while `undo_manager.batch_open` and installs it on `undo_manager.changed`. Until
  then `is_running()` stays true. Stop drops the held result.
- **B4, B5:** `ChromaticAutoDetect.abandon(reason)`. The tab calls it on `dataset_loaded` / `dataset_cleared`, on `geometry_changed` and on
  a session restore. The run then ends as **failed** with the reason, so you know to run again.
- **B6:** Run passes `model_keys` (every non-dark frame) next to `image_keys` (the spectral frames, for the landmarks).
  `ChromaticModule.refit` / `apply_automatic_result` make a model for every `model_keys` frame. A wavelength outside the followed ones
  takes the nearest followed wavelength's correction (`np.interp` holds the end values; this is what already happened for wavelengths only
  other cubes have).
- **B7:** `ChromaticModule.clear_correction`: landmarks, models and the switch together, one undo step ("Clear chromatic correction").
- **B8:** `PositionPresenter._apply_toggled` runs inside `undo_manager.step`.
- **B9:** the hint uses `_is_spectral`.
- **D1 (a):** `PositionTable.rebased(base_cube)` (exact, not snapped again, like `following_geometry`). `CorrectionsModule` re-bases on a
  chromatic `refit` whose cube differs from the table's base, inside the Run's undo batch: one Ctrl+Z undoes both. It does not re-base
  during undo / redo replay or on a session restore.
- **C1:** removed the hidden status label, the hidden progress bar, `_StatusLabel` and the hidden trailing divider. `status_text()` keeps the
  words. Docstring brought up to date.

Tests: `test_lspri_rewrite_chromatic_tab.py` (`test_b1` ... `test_b9`, 10 new), `test_lspri_corrections_module.py`
(`RebaseOnChromaticRunTests`, 3 new), `test_lspri_position_window.py` (`test_the_wand_is_one_undo_step`).
- **C2:** removed `ChromaticModule.add_landmark`, `remove_landmark`, `clear_landmarks` (no caller once Clear used `clear_correction`),
  `set_grid_bounds` and `clear_grid_bounds`. `chromatic_grid_bounds` stays in the settings and still follows rotate / flip / crop: session
  files hold it. `test_lspri_chromatic_follows_geometry.py` now sets it through `restore_state`.
- **C3:** the module docstring is now what it owns, what it exposes, its commands and one history paragraph (was ~110 lines of build
  history; the build log keeps that).

The LSPRi suite passed after B1-B9 / D1 / C1 (6644 tests, 378 files; `test_lspri_mask_edit_preview.py` crashed natively once under load and
passed alone). After C2 / C3 only the chromatic test files were run (88 tests, all passed).
