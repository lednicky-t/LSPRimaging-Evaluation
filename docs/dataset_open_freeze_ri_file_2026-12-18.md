# Dataset open froze the window: the RIs.txt look (2026-12-18)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

**What the maintainer saw.** Opening a 78,846-file TIFF stack: "Open dataset" finished in 3 s, then the window did not respond for a very long time and the
status bar said nothing.

**Cause** (`py-spy dump --nonblocking --locals` of the running app; the log ended right after `SelectionModule.restore_roi_selection`, because the
stall watchdog writes a record only when a stall *ends*). The GUI thread sat in `plan/refractive_index.find_ri_file`, called from
`app_wiring/session.start_saving -> check_ri_file`: for every entry of the dataset folder it called `Path.is_file()` (a disk call, ~26 ms on the slow
drive) *before* comparing the name. 78,846 entries is ~30 minutes. The same mistake as `legacy_metadata._find_case_insensitive`
(`dataset_open_hang_and_status_2026-11-20.md`), in a second place.

**Fixes (two layers).**

1. `find_ri_file` compares the name first and calls `is_file()` only on a name that matches (`tests/unit/test_lspri_refractive_index.py`
   counts the disk calls).
2. The look is no longer on the GUI thread at all: `selection/ri_file_look_task.py` (`RiFileLookTask`, a `ThreadedTask`) runs
   `plan/refractive_index.look_for_ri_file` (list the folder, read the file, check `cancelled` every 1000 entries) on a plain thread. The status bar shows
   "Refractive indices" with a busy bar and Cancel; the answer is applied on the GUI thread by `ExperimentPlanModule._apply_ri_file_look` (import when the
   session has no table, report when the file changed), so the worker touches no table. A look belongs to its session: `restore` (any session change) and
   `dataset_cleared` call `discard()`, which cancels it and drops a late answer. Quit joins it (`aboutToQuit -> shutdown`).

**Rule that came out of it** (also in `.claude/rules/lspri-panels-wiring.md`): listing or reading a dataset folder is disk work whose cost depends on the drive and the
file count: never on the GUI thread, and never a `stat` (`is_file`, `is_dir`, `exists`, `stat`) per entry before the cheap name test.

**Not changed (not on the open path):** `dataset/io.py` `discover_dataset_candidates` (`is_dir` per child of the folder the user picks) and
`summarize_dataset_candidate` (OME-Zarr `rglob`) run in the chooser; they would be the next place to look if that dialog ever stalls.
