# App settings file written off the GUI thread (2026-12-27)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## What the logs showed

Six `gui.stall` records (2026-12-25 and 2026-12-27, 405-1003 ms) all had the same stack:
`atomic_files.write_bytes_atomic` < `storage.app_settings.save_app_settings` < `SettingsWriter.persist` < the `UiStateStore` lambda in
`app_rewrite.build_main_window` < `panels/ui_state.UiStateStore.flush` (its 400 ms save timer).

- Every one came **about 2 s after the window was built**, while the last dataset was reopening (`dataset.scan` of the 1,973-cube
  OME-Zarr folder, 1.9-2.6 s, ends just after). The GUI thread spent `cpu_ms=0` in those stretches: it was waiting for the disk.
- The sampled line moved between every step of the write: folder `mkdir`, `mkstemp`, `write`, `fsync`, `os.replace`. So the whole
  file operation was slow on the busy disk, not only the fsync. Dropping the fsync would not have fixed it.
- The file is small (22 KB, 347 `ui_state` values; largest `dataset/file_stats` 1.7 KB, `sessions/recent` 1.4 KB). On a quiet disk a
  write takes 3.2 ms median (max 13 ms, 30 writes).

## What changed

`storage/app_settings.py` `BackgroundSettingsFile`, passed by `app_rewrite.main` as `on_settings_changed` (it used to be
`save_app_settings`):

- `save(state)` runs on the GUI thread and only builds the bytes (`settings_file_bytes`: `asdict` copies nested dicts and lists, then
  `json.dumps`). The live settings are read there and nowhere else.
- One plain `threading.Thread` ("app-settings-writer", a daemon) writes them with `write_bytes_atomic` (temporary file, fsync,
  rename: unchanged). One waiting slot, newest wins: a save made during a write replaces the one waiting behind it.
- A failed write is a WARNING with the reason; the next save writes everything again. Before, the exception went up into the Qt slot.
- Quit: `app.aboutToQuit.connect(settings_file.close)` is connected after `build_main_window`, so it runs after `_persist_on_quit`
  hands over the window layout. `close()` waits up to 5 s (`SAVE_AT_QUIT_TIMEOUT_S`), then logs a WARNING and lets the app close.
  A save after `close()` is written at once on the caller's thread.
- The file's bytes are identical to before (a test compares them with `save_app_settings`'s output). No format change.

## Measured

| | median | max |
|---|---|---|
| GUI thread per save, before (quiet disk) | 3.2 ms | 13.4 ms |
| GUI thread per save, after | 0.6 ms | 1.7 ms |
| GUI thread per save, before, disk busy at launch | 405-1003 ms (6 stalls) | |

After: the disk wait is on the writer thread whatever the disk does. Each write logs `app_settings.write` (DEBUG, `write_ms`), so the
next timed run shows how long the busy-disk writes take there.

Tests: `tests/integration/test_lspri_rewrite_app_settings.py` `BackgroundSettingsFileTest` (off the calling thread, newest wins,
copied when saved, quit wait and timeout, failed write logged, save after close). Two deliberate breaks (no wait at quit; settings
read on the writer thread) each failed the tests.
