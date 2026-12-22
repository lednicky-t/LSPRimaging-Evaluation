# Session save and load audit (2026-12-17)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

First of the non-tab audits (after the seven ribbon tabs). The audit itself changed no code. Probes are in the session scratchpad
(`probe_session.py`: the Qt-free format layer on temp folders; `test_probe_session_wiring.py`: the real `SessionParts` /
`SessionCoordinator` / `SessionAutosave` / `SessionLoadTask` wiring of `tests/integration/test_lspri_rewrite_session_autosave.py`, with a
logging-only `sys.excepthook` like the app's `applog` hook).

**Scope.** `storage/session.py` (format 1.22, encode / decode, `SessionWriter`), `storage/session_autosave.py`,
`storage/session_coordinator.py`, `storage/session_index.py`, `storage/session_load_task.py`, `app_wiring/session.py` (capture / apply /
autosave signals / coordinator wiring), the mask PNG writer (`analysis/provenance.py` `persist_mask_snapshot_with_status`), and a skim of
`storage/app_settings.py` / `storage/workspace.py`. Not in scope: session carry and session packages (audited 2026-10-22 / 2026-12-15),
`scan.h5` (scan audits).

**Checked and fine:**

- Every `SessionState` field set to a non-default value comes back equal after save -> load (probe P8).
- The JSON is replaced atomically (temp file + `os.replace`); mask PNGs are written *before* the JSON that names them, so a crash between
  the two leaves the old JSON pointing at old, complete files.
- A half-written mask PNG left by a crash is harmless to the next save: the writer sees it as unreadable, writes that version again with
  the new pixels, and the reload gets them (probe P3).
- Newer-minor session files open and are never saved over (`refuse_to_overwrite_newer_session`); other majors and other schema names are
  refused with a clear message; a failed or cancelled load leaves autosave off for that session.
- Restoring a session schedules no save; a pending edit is flushed into the session it belongs to before a switch; reopening the same
  session waits for its own background write.

## Bugs

**B1. A dataset whose `sessions/index.json` cannot be read opens with the previous dataset's session still attached, and edits are saved
into the previous dataset.** `SessionCoordinator.bind_dataset` sets `_home` and then raises in `load_session_index` (corrupt or
newer-major index). The exception is logged by the app's hook, but `active_session_changed` is never emitted, so the modules keep
dataset A's ROIs, masks and settings over dataset B's images, and the autosave root stays A's session. Probe: A saved with 1 ROI, B
opened with a corrupt index, one ROI added "in B" -> A's `session.json` now holds 2 ROIs. Nothing on screen says anything went wrong.
(Without the app's hook, as in pytest, the same exception aborts the process.)
Fix: `bind_dataset` catches the index error, unbinds (blank modules, autosave root None), says so in the status bar, and leaves the
index file untouched. Test: the probe as a regression test.

**B2. File > Import metadata reloads the whole session from disk and clears Undo** (and stops a running scan).
`DatasetModule.set_acquisition_metadata` re-emits `dataset_loaded` (by design, so the info panels refresh). The coordinator treats it
as a new dataset: flush, blank every module, read `session.json` again (seconds with hundreds of masks), clear the undo stack; and
`app_rewrite` line 452 invalidates the analysis scan on the same signal. Probe: edit -> can undo True; re-emit -> session re-read,
can undo False. No data is lost (the flush runs first), but Undo history and a running scan are.
Fix (long-run): a separate `metadata_changed` signal for "same dataset, new metadata"; subscribers that need it (info bar, summary,
experiment plan, plan panel, Sensorgram, ...) connect to both; the session coordinator and the scan stay on `dataset_loaded` only.
Needs a pass over the 27 `dataset_loaded` subscribers to decide which ones also mean "metadata".

**B3. Anything the loader skips is deleted from the file by the next autosave, and the user is never told.** The decoder is
deliberately lenient: a ROI it cannot decode, a mask whose PNG is missing, an unreadable RI or spectral block are skipped with a log
WARNING, and the rest of the session opens. But the first edit then autosaves the session without them, and there is no copy of the
previous file (probe P1: 3 ROIs in the file, 1 damaged -> 2 after the next save, `session/` holds only `session.json`; P2: missing PNG ->
mask change gone). The WARNING reaches only the log. This is the one path where the app itself deletes user work.
Fix proposal: (a) the load counts what it skipped and the app shows it (status bar, and a line in the task indicator's "done" text,
e.g. "1 ROI and 2 masks could not be read - see the log"); (b) before the first save after such a load, keep the file as read
(`session.json.loaded-<time>.bak`, never deleted by the app). (b) alone also covers bugs in a future decoder.

**B4. An edit made while a session is still loading is silently thrown away.** While `SessionLoadTask` reads (seconds for a mask-heavy
session) the modules are blank and fully editable; when the load lands, `apply_session` replaces everything. Probe: ROI drawn during
the load -> gone afterwards, no message. Fix options: (a) block edits (the ROI toolbox, mask, plan commands) while a load is running and
say "Loading session..." on the canvas; (b) keep the edits and merge them in (not recommended: two states of one session). (a) is the
honest one.

## Durability

**S1. Writes are not flushed to disk before the rename.** `write_json_file` (and its copy in `storage/workspace.py`) does
`write` + `os.replace` with no `fsync`; mask PNGs go straight to their final name through `cv2.imwrite`. Atomic replace protects
against the app crashing, not against power loss or a Windows crash: NTFS journals the rename, not the data, so after a power cut the
renamed `session.json` (or a PNG) can be zero-filled. Fix: `flush()` + `os.fsync()` before `os.replace` in one shared writer, and PNGs
written to a temp name, fsynced and renamed. Cost lands on the autosave thread (the GUI does not wait); to be measured on the
maintainer's disk (44 MB JSON).

**S2. Two app windows (or two copies of the app) on one dataset write the same session; the last save wins, without a warning.**
Nothing locks a session. Fix proposal: a lock file in the session folder (pid + process start time, as the OME-Zarr export's leftover
check already does); a second opener gets the session read-only with a message, or is offered a new session.

**S3. `session.json` does not say which app version wrote it, or when.** The Suite rule (`.claude/rules/hdf5.md`,
`format_versioning.md` "where the format has room") asks for `app_name`, `app_version`, `created_at_utc`; the session file has room and
has none (probe P4). For reproducibility ("which build made this ROI layout / these settings?") the session file is the one that
matters most. Fix: three top-level keys, schema 1.23 (additive; older builds ignore them; the writer also keeps the first
`created_at_utc` and adds `saved_at_utc`).

## Smaller

- **S4.** An index with sessions but no active one (`active_session_id: null`, hand-edited or a future build) opens the dataset with
  **no session**: autosave has no root and every edit is silently unsaved (probe P5). Fix: fall back to the newest session and say so.
  An active id that is not in the list opens a fresh empty folder of that name; the same fallback covers it.
- **S5.** A session id from the index is used as a folder name unchecked (`"../../x"` resolves outside the dataset, probe P5). Only
  reachable through a hand-edited or foreign index; fix: accept only the `YYYY-MM-DD_HHMMSS[_n]` form.
- **S6.** The session index has no newer-minor guard: `create_session` / `set_active_session` on an index written by a newer build
  rewrite it as 1.0 and drop its unknown keys (probe P7). Fix: the same `refuse_to_overwrite_newer_session` rule as `session.json`.
- **S7.** A save that fails at quit is reported on the status bar of a window that is closing: the user never sees it (only the log).
  Fix: at quit, a failed flush shows a message box ("Session not saved: ... Retry / Quit anyway").
- **S8.** After a failed load, autosave is off for the session for good, and the user is told once (task indicator). An hour of edits
  after that is never saved, without any further sign. Fix: a lasting status-bar mark ("Session not saved - read failed") for as long as
  autosave is off, plus the S7 prompt at quit.
- **S9.** `storage/workspace.py` holds a second copy of `write_json_file`. One writer (the S1 fix lands in one place).
- **S10.** Leftover `.session.json.*.tmp` files (a crash between write and replace) are never removed; harmless, they pile up. Old mask
  PNG versions are kept for ever (by design, they are cheap); noted only.

## Tests missing

- **T1.** No test that a field added to `SessionState` is saved and loaded (P8 was a one-off probe). A guard test that sets every field
  to a non-default value and compares after a round trip would catch a field forgotten in `prepare_session` or `load_session`.
- **T2.** B1, B2, B4, S4 as regression tests (the wiring probes become tests).

## Questions for the maintainer

- **D1 (B3).** What should happen to a session with parts that cannot be read: (a) tell + keep a `.bak` copy of the file as read
  (recommended), (b) tell only, (c) refuse to autosave until the user confirms?
- **D2 (B4).** Block edits during a session load (recommended), or leave it?
- **D3 (S2).** Second opener of a locked session: read-only with a message (recommended), or offered a new session?
- **D4 (S3).** Add `app_version` / `created_at_utc` / `saved_at_utc` to `session.json` (schema 1.23, additive)? A format change, so yours.
- **D5 (B2).** OK to add a `metadata_changed` signal and sort the `dataset_loaded` subscribers?

## Decisions (maintainer, 2026-12-17)

D1 (a): tell what was left out and keep a copy of the file as read. D2: pause editing while a session loads. D3: read-only with a message,
and offer a new session. D4: add `app_version` / `created_at_utc` / `saved_at_utc` (schema 1.23). D5: a `metadata_changed` signal.

## Built (2026-12-17)

- **B1** `storage/session_coordinator.py`: `bind_dataset` catches an unreadable index (and a first session that cannot be created), sets no
  home, emits `active_session_changed(None)`, `failed` (message box) and `no_session_reason_changed` (the lasting mark). `switch_to` /
  `create_new` report through `failed` instead of raising into a slot. `app_wiring/session.restore(None)` now blanks the modules (also
  when a dataset is closed).
- **B2 / D5** `DatasetModule.metadata_changed`, emitted by `set_acquisition_metadata` instead of `dataset_loaded`. Also connected to it:
  experiment plan module (plan, clock), frame order (mask recording order), position-check order, cube display mode, info bar, Dataset
  Manager summary and plan page, Image panel (`_on_metadata_changed`: frame times, navigation). Left on `dataset_loaded` only: session
  coordinator, scan invalidate, export tab, chromatic tab, range controls, Sensorgram zoom (same dataset: the zoom stays), and the rest.
- **B3 / D1** `session.LoadNotes` collects the WARNINGs the decoding thread logs (every lenient reader already logs one; added to the three
  that were silent: plot line order, frame roles, mask pointers) into `SessionState.load_notes`; `file_version` too. The load task copies
  the file to `session/session_as_read_<UTC time>.json` (`keep_copy_as_read`, never deleted) and the app shows a message listing them.
- **B4 / D2** `wire_session_coordinator(on_loading=...)` brackets a running load; `panels/session_prompts.SessionPrompts.set_loading`
  disables every dock's contents (not the Log panel) and Edit, File > Import, File > Export. Checked: a window-wide shortcut of an action
  owned by a disabled panel does not fire (test), and the Image panel owns the ROI shortcuts.
- **S1 / S9** `atomic_files.py` (new, bottom layer): one writer with fsync; both old `write_json_file` copies removed and every caller moved;
  mask PNGs `cv2.imencode` + atomic write (bytes identical to `cv2.imwrite`, checked); provenance chromatic / settings JSON too. Measured: 44 MB
  JSON 52-93 ms without, 59-65 ms with fsync.
- **S2 / D3** `storage/session_lock.py` + `process_identity.py` (new, bottom layer; the OME-Zarr leftover check uses it too). The wiring asks
  `SessionPrompts.ask_when_locked` (New session / Read-only / Take over, the last only for another computer); released at quit after the
  last save.
- **S3 / D4** schema **1.23**: `app_name`, `app_version`, `created_at_utc` (kept; for an older file from its index record, else null),
  `saved_at_utc`. `format_versioning.md`, `CHANGELOG.md`, `DATA.md` updated; version pins in tests moved to 1.23.
- **S4-S6** `session_index.py`: ids must be the app's own form (`is_valid_session_id`; `session_dir_for` refuses others), a newer index is
  not saved over (`NewerIndexError`), no usable active session opens the newest (`notice`).
- **S7 / S8** `SessionAutosave`: `set_root(..., reason=)`, `not_saving_changed`, `has_unsaved_changes`, `last_problem`, `flush() -> bool`;
  a newer build's file opens read-only. `SessionPrompts`: red "Session not saved" status-bar mark (reason in tooltip) and a close check on
  the window (Retry / Close without saving / Cancel).
- **S10** not changed (leftover temporary files are harmless; removing them would mean deleting files).
- **Tests** `tests/integration/test_lspri_session_save_load_audit.py` (25, incl. T1 every-field round trip and a real second process holding
  a lock); `tests/_session_files.without_save_time` for the tests that compared two saves byte for byte.
- Not run: `lint-imports` (rule: only on request). New modules are in the bottom layer of the umbrella `.importlinter`; every new import
  points downwards. Unseen by eye: the three message boxes, the lasting mark and the paused panels.
