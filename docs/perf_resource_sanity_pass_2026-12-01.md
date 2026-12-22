# Performance / resource sanity pass, 2026-12-01

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Static pass over `src/lspr_imaging_app` (527 files) for idle CPU, memory growth, leaks, and wasted work. No code changed.

## Found and fixed (same day)

1. **Decoded-plane cache was counted in planes, not bytes** (`dataset/io.py` `_load_image_array_cached`, `lru_cache(maxsize=160)`; item 6
   of `maintainability_audit_2026-11-01.md`). float32 planes: 900x1300 = 0.75 GB, 2048x2048 = 2.7 GB, **3840x2160 (planned primary camera,
   IMX334) = 5.3 GB**, 5472x3648 (IMX183) = 12.8 GB. Every other image-sized cache already had a byte budget.
   **Fix:** `dataset/plane_cache.py` `PlaneCache`: drops the least recently used plane while over 160 planes **or** over a byte budget
   (10 % of installed RAM, 0.75-3 GB; `LSPR_PLANE_CACHE_MB` overrides), never below 32 planes (one 27-wavelength cube + Play read-ahead).
   Logged once as `dataset.plane_cache`. Same interface (`cache_info`, `cache_clear`). Tests: `tests/unit/test_lspri_plane_cache.py`.
   **Measured** (`tools/plane_cache_policy_check.py`: the panel's own read pattern, view + `prefetch_order` / Play read-ahead, 314 cubes x 27 wl):
   - 900x1300: identical to before in every scenario (waits, disk reads, memory).
   - 3840x2160, 32 GB RAM: peak 4.94 -> 3.00 GB. User-visible waits unchanged in 6 of 7 scenarios; "compare 2 cubes, sweep each" 2 -> 10 waits
     of 270 views. Background read-ahead reads +0 to +150 % (wavelength scrub 135 -> 335; random walk 5307 -> 5438): planes of neighbour
     cubes that read-ahead fetched, dropped and fetches again; idle-time I/O, not waiting.
   - 5472x3648: peak 11.9 -> 2.97 GB; same waits as 3840x2160.
   **Then (same day): used planes are kept before read-ahead guesses** (segmented LRU). Planes read by `ImageRenderer`'s reader threads
   (`mark_read_ahead_thread`) start in probation; the first other use moves them to protected. Protected may fill the cache less a
   reserve of 64 planes (its oldest move back to probation); planes leave only from the old end of probation. When the cache is no
   bigger than the reserve (large frames at the 32-plane floor) this is plain LRU. Tests: `ReadAheadTests` in the same test file.
   Final numbers, waits / disk reads (old `lru_cache(160)` -> byte budget, plain LRU -> byte budget + segmented, 32 GB RAM):
   | scenario | 900x1300 | 3840x2160 | 5472x3648 |
   |---|---|---|---|
   | compare 2 cubes | 2/1182 -> 2/1182 -> 2/1134 | 2/1182 -> 10/1350 -> **2/1206** | 2/1182 -> 10/1350 -> 10/1350 |
   | compare 4 cubes | 12/1620 -> 12/1620 -> **4/1404** | 12/1620 -> 12/1620 -> 12/1620 | same |
   | random walk 600 | 67/5307 -> 67/5307 -> 66/5696 | 67/5307 -> 67/5438 -> 66/5811 | 67/5307 -> 67/7986 -> 67/7986 |
   | peak memory | 0.70 GB (all) | 4.94 -> 3.00 GB | 11.9 -> 2.97 GB |
   No scenario waits more than with plain LRU at any size. Cost: background read-ahead reads +7-9 % in the random walk.
   **Tried and rejected:** (a) "never drop the newest 32 guesses before a used plane": with large frames at the floor it kept guesses over
   viewed planes (wavelength scrub 1 -> 6 waits, random walk 67 -> 85); (b) a fixed protected *share* of the cache (0.25-0.75): whenever
   probation got smaller than one read-ahead list (~31 planes) the read-ahead dropped its own planes before they were shown (random walk
   67 -> ~270 waits at 3840x2160 with 16 GB, at 5472x3648). The reserve in planes (32 / 48 / 64 / 96 compared) avoids that by construction;
   32-48 gave the same waits as 64 with +30 % background reads, 96 lost the gains.
   Still open: the 5472x3648 / 16 GB-RAM cases are budget-bound (cache = floor), so comparing cubes waits 10 instead of 2 there; only a
   bigger budget helps (`LSPR_PLANE_CACHE_MB`). Not measured: real disk read times at 4K (the policy check counts reads, not ms).
2. **`shard_crc._crc32c` fell back silently** to a pure-Python loop (~5000x slower) when `crc32c` was missing, and retried the failed import on
   every call. `crc32c` is declared and installed, so this was a guard: the package is now imported once and the fallback warns once.

## GUI pass from the logs (same day)

Source: every `gui.stall` record (GUI thread blocked > 300 ms, `applog/gui_stall.py`) in `logs/`: 434 stalls in 20 sessions; the current state = the two sessions after the
12:32 commits (snapshot copy `4272eff`, ROI table rows `460aff6`): 63 stalls. Grouping script: by stack, line numbers stripped.

3. **Fixed: new step numbers repainted the ROI table at full layout cost.** `RoiTreeModel._repaint_steps` (after every finished calculation, `refresh_numbers`) sent one plain
   `dataChanged` per row; Qt's handler of a plain one asks the delegate for every cell's size: **1.85-2.1 s -> 0.29-0.36 s** with 160 ROIs and 161 step columns
   (`tools/roi_table_timing.py`, new line "step numbers changed"; pixel hashes unchanged). Now one `VALUES_ONLY_ROLE` range per level, as `_adopt` does. Test:
   `StepNumbersChangedTest` (fails on the old code). In the logs: 0.56-1.7 s stalls at `_repaint_steps`, also after today's fixes.
   The remaining ~0.3 s is `_refresh_decimals` (the common decimals over every step cell, ~28 000 lookups); legitimately recomputed when numbers change. Not changed
   (it decides what the table shows). Could move to the step table's worker if it shows up again.

**Found, not fixed (need a decision or the real data):**

- **Full garbage collections: 3-10 per session, 0.27-0.86 s each**, mostly on the GUI thread (Python 3.14's incremental collector, threshold (2000, 10, 10)). About
  16 % of the stall time of the latest session lines up with them; a GC pause shows up in `gui.stall` under whatever line was running (an icon render, a header paint).
  The size means a large number of long-lived tracked objects. Option: `gc.freeze()` once a dataset and session are loaded (`gc.unfreeze()` before the next load),
  so full collections skip what was there at load time. App-wide behaviour: check in first, and count the heap by type on the real session before choosing.
- **Image zoom / canvas paint: 0.4-0.8 s per wheel notch, 0.6-1.1 s at `LayerCacheEffect.draw`'s offscreen render** in the real session. Offscreen
  (`tools/bench_image_zoom.py`, new: 160 ROIs, 2400x1300) a notch is ~90 ms (repaint 50, events 40), almost all of it Qt's own drawing (one polyline per ROI, the image),
  and the overlay cache makes no offscreen render. So the session's cost comes from what the bench lacks (real data size, chromatic shift, groups and labels, display
  ratio 1.5, other threads holding the interpreter lock). Needs `play_bench.py`-style measurement on the real window, with permission. Idea to test then: the overlay
  pictures are keyed by the view, so each zoom step that admits a picture renders one offscreen that the next step throws away; admitting only after the view was the
  same for two paints would avoid that.
- **Dataset open: one 6.1 s stall** while the modules restore their session state (`GeometryModule` / `BackgroundModule` / `MaskModule.restore_*`, `roi_table.rebuild`,
  `sensorgram.stats_table`) in one event-loop pass. Not broken down further.
- **Scan check snapshot still 0.6-1.1 s** in the latest session (`snapshot_source.copy_of`, `RoiToolbox.rois_at` -> `resolved_at`) after the 5.0 -> 0.26 s fix; the
  fix's own measurement was on other data.
- Not real costs: `transforms_settings._glyph_with_paths` 1.0 s and `SubscriptHeader._is_compare` 0.57 s do almost nothing; the GUI thread was waiting there (the
  interpreter lock or a GC pause).
- `load_tabler_icon` has no cache (0.14 ms per icon), but no caller rebuilds icons per frame or per paint (the plan bar keeps its own); not worth a shared cache.

## Real-session bench and fixes (same day, afternoon)

`tools/session_bench.py` (new): the real main window on a **copy** of the LbL dataset (`Data_PyTest/bench_copy/...`, images through a junction;
2,655 cubes x 27 wl, 160 ROIs, 4 with a timeline), phases open / snapshot + check work / gc / zoom (idle and while a scan check runs),
`--profile build|snapshot|zoom`. Findings and fixes, each measured there (two clean runs per setting, nothing else running):

4. **Zoom / paint stalls = interpreter-lock starvation by the scan check.** The check (`ScanResultsModule._check`: plan, hashes, compare;
   4-13 s in the real logs, 35 checks, up to 40 s) is pure Python on a thread; every Qt -> Python return of a GUI paint waited up to the
   5 ms switch interval. The stalls at `LayerCacheEffect.draw:247` (`drawSource`), `TimedLayoutWidget.paintEvent`, a 1 s icon render, a
   header paint were all this. (cProfile since Python 3.12 records other threads too: its `nt.scandir` / `threading.wait` "in the zoom" were
   other threads'.) **Fix:** `analysis/gil_yield.py` `let_gui_run()` in the plan and hash loops: a background thread sleeps 1 ms after every
   2 ms of its work (sleep(0) was tried: no help, the same thread takes the lock straight back). Zoom notch while a check runs:
   p95 372 / 397 -> **96 / 111 ms**, worst 853 / 1,031 -> 408 / 532 ms; idle 41-51 ms median, unchanged. The check: 4.2-4.8 -> 6.2-6.3 s.
   Remaining tail: the compare step's second hashing (`stamped_by_previous_formula`) and numpy calls. The real fix would be the check in a
   process (its snapshot holds lambdas: needs a picklable form; not done, a design decision).
5. **Scan check snapshot 1.1-3.5 s -> 85-160 ms.** With timeline ROIs `snapshot_source` asked `rois_at` per cube: 425,000 `resolved_at` and
   as many copies (4 timeline ROIs of 160). `RoiToolbox.rois_for_cubes` resolves each timeline ROI once per geometry and gives cubes with
   equal ROIs one tuple; the snapshot copies once per tuple (`ScanSource.rois_for_cubes`, optional). Same ROIs on every cube, checked on
   the real session against the per-cube path (`same ROIs on every cube: True`); test `RoisForCubesTests`.
6. **Scan check plan 3.8 s -> 1.0-1.3 s** (on the GUI thread, uncontended): `build_scan_plan` built a `RoiSet` per cube with a timeline
   (2,655); now one per distinct ROI tuple (3). **Cell hashes bit-identical** (`120a02d862865d5d` in every run before and after);
   scan tests incl. the circle golden and local-mask keys pass.
7. **Full garbage collections 440-670 ms -> 0.0-2 ms**: `gc_freeze.py` freezes the 1.24-1.69 million objects alive after a session load and
   after startup (`TaskIndicator.task_done`; 58-117 ms once), unfreezes when another dataset is loaded. On only from `app_rewrite.main`
   (tests build the window too), `LSPR_GC_FREEZE=0` turns it off. Cost: cyclic garbage among frozen objects waits for the next dataset
   load. One bench run hung at quit (not responding after the last aboutToQuit slot); the next eight with the freeze quit normally. Watch it.
8. **Dataset open, summary 3.5 s -> gone**: `DatasetSummarySection` reopened the zarr group (15.5 MB `zarr.json` parsed again on the GUI
   thread); `read_existing_ome_zarr_summary(..., loaded=True)` uses the readers' cached group. 0 summary stalls in four runs.
9. **Step pickers**: `StepPicker.set_steps` 9-16 ms -> 1.2-1.3 ms per fill (241 steps), 0.2 ms when the steps are unchanged (only selects);
   one `appendRows`, one swatch icon per colour; content and sizes identical. The Evaluation pop-up has 2 pickers per pair.

10. **The scan check runs in a worker process** (`analysis/scan_check_process.py`, maintainer's go-ahead). The GUI thread takes the snapshot
    as before (`scan_jobs.take_snapshot`, now a picklable `ScanSnapshot`; `snapshot_source` = `take_snapshot(...).source()`); the check thread
    packs it (`PackedSnapshot`: per-frame tables as flat arrays, distinct affines / masks + an index, paths as folder index + file name) and
    hands it with `StoredHashes` (4 fields of the file) to one spawned process (`CheckProcess`, `pool_threads(1)`, parent watch, closed after
    10 min idle, ~150 MB), which runs `check_staleness`, the function the thread ran. `MaskRef.load` / `digest` are picklable objects now
    (`_ChangePixels`, `_ChangeDigest`), and `source_from_modules` gives one `MaskRef` per mask change instead of one per frame. Switched on from
    `app_rewrite.main` only (tests check on the thread); a process that cannot be used leaves the check to the thread with one WARNING.
    Log: `analysis.scan_checked` has `where` (process / thread) and `app_cpu_ms`.
    Pickling the snapshot as it was: **4.6 s, 41 MB** with the app's lock held (the same freeze moved); packed: pack 0.9 s (hands the lock
    back every 1,024 frames), pickle **37 ms, 15 MB**. Every table equal after the trip; the same stale cubes as the thread on the real
    session; tests `tests/unit/test_lspri_scan_check_process.py` (round trip, a real process = the thread, fallback, ValueError).
    **Measured, 2 runs each:** the app's CPU per check **4.8-4.9 s -> 0.53-0.66 s**. Zoom while a check runs: p95 79-115 ms (thread + hand-back)
    vs 115-164 ms (process), worst 411-516 vs 386-533 ms: **no zoom gain beyond item 4**, because what remains is not the check: when its
    result arrives the Sensorgram rebuilds its plan bar and step overlays (0.7-1.0 s stalls at `bar_model.section_levels_per_step` /
    `AxisMap.build`, while its own compute thread runs). The process frees the app for everything else during the 4-7 s of a check (Play, a ROI
    drag, the Sensorgram), which the zoom series does not show. Next lever if zoom right after a check matters: what the Sensorgram redraws on
    `staleness_changed`.

Still open from the real session: startup builds the window in 4.6-5 s and the app is ready after 15-18 s; remaining open-phase stalls of
0.7-1.8 s are mostly the GUI thread waiting for the loading threads (dataset load, session apply, Sensorgram compute, frame-cache warm-up),
plus the ROI table's `_expand_all` (0.9 s) and step decimals (0.8 s). Same lever as item 4 for the Python-heavy ones.

## Checked and fine (do not re-investigate)

- Repeating timers: Log panel stops when hidden; GUI-stall watchdog (50 ms beat / 100 ms check) and `gc.summary` (5 s) are documented and cheap;
  combine badge (60 ms) runs only while armed; `StackSampler` (10 ms) only during an explicit profile; `_GilProbe` only during a fit run.
- In-memory caches: all bounded (Spectra `_CACHE_MAX`, step-table `_bulk_cache` cleared past 4096, mask/rasterize `lru_cache`s, overlay budgets).
- Display panels with a redraw timer all use `HiddenPanelGate` (Image is the central view). `StepTableModule` computes only on explicit request.
- LbL / S_bulk windows: one instance each, reused, update skipped while hidden: no leak from closed windows.
- Helper processes: Sensorgram fit pool shrinks to one warm helper (~145 MB) after 120 s idle; Spectra shares it; scan warm pool only in opt-in
  Performance mode (~150 MB / worker).
- HDF5 opens only in `scan_store.py` / `passband_store.py`.
- Histogram: `np.histogram(bins=n, range=...)` instead of an edges array was measured **slower** (118 vs 61 ms at bin width 512, 1.2 MP)
  and gives different counts for non-integer bin widths; the current code's docstring is right. Do not retry.
- float64 use is on per-ROI spectra / small arrays; whole-plane paths stay float32.
