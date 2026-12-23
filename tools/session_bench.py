"""Real-window bench of a real session (2026-12-01): dataset open, the scan check's snapshot, the garbage collector, wheel zoom.

Why: the `gui.stall` records of 2026-12-01 (`docs/perf_resource_sanity_pass_2026-12-01.md`) show a 6 s freeze at dataset open, 0.6-1.1 s snapshots, 0.3-0.9 s full
garbage collections and 0.4-0.8 s wheel-zoom notches on the maintainer's 160-ROI LbL session, none of which an offscreen bench reproduces.

**Use a COPY of the dataset** (as `play_bench.py` says: the app autosaves into its `sessions/` folder; link the images `0/` with a junction). The app settings are
read, never written. The window is shown on screen; nothing is clicked (wheel events are sent to the image view in-process).

    python tools/session_bench.py DATASET_COPY [settle_seconds] [--profile build|snapshot|zoom]

``--profile PHASE`` runs that phase under cProfile and prints the functions by cumulative and by own time (``PROFN`` rows, default 30).

Phases, each printed as it ends:
  open      the window is built and the dataset + session opened; GUI-thread gaps > 100 ms (a 20 ms heartbeat) until ``settle_seconds`` (default 45)
  snapshot  ``snapshot_source`` of the scan check, timed directly 3x, with ``RoiToolbox.rois_at`` counted
  gc        live objects by type; a full collection timed 3x, then the same after ``gc.freeze()`` (then ``gc.unfreeze()``)
  zoom      20 wheel notches in and 20 out over the image (ms per notch: event, repaint, event loop), idle and again while a scan check runs
The app's own log (`logs/`) also has every `gui.stall` / `gc.summary` of the run.
"""

from __future__ import annotations

import collections
import dataclasses
import gc
import os
import statistics as st
import sys
import time
from pathlib import Path


def main() -> None:
    args = sys.argv[1:]
    profile_phase = None
    if "--profile" in args:
        i = args.index("--profile")
        profile_phase = args[i + 1]
        del args[i : i + 2]
    if not args:
        sys.exit(__doc__)
    dataset = Path(args[0])
    settle_s = float(args[1]) if len(args) > 1 else 45.0
    import cProfile
    import pstats

    profiler = cProfile.Profile()

    def prof_start(phase: str) -> None:
        if phase == profile_phase:
            profiler.enable()

    def prof_stop(phase: str) -> None:
        if phase != profile_phase:
            return
        profiler.disable()
        if os.environ.get("PROF_OUT"):
            profiler.dump_stats(os.environ["PROF_OUT"])  # for pstats' callers / callees
        rows = int(os.environ.get("PROFN", "30"))
        for key in ("cumulative", "tottime"):
            print(f"\n-- profile of {phase}, by {key}", flush=True)
            pstats.Stats(profiler, stream=sys.stdout).strip_dirs().sort_stats(key).print_stats(rows)
        sys.stdout.flush()

    from PyQt6.QtCore import QPoint, QPointF, Qt, QTimer
    from PyQt6.QtGui import QPixmapCache, QWheelEvent
    from PyQt6.QtWidgets import QApplication

    from lspr_imaging_app import app_rewrite
    from lspr_imaging_app.analysis import scan_jobs
    from lspr_imaging_app.applog import configure_logging
    from lspr_imaging_app.gil_tuning import apply_switch_interval
    from lspr_imaging_app.launch_wiring import start_gui_stall_watchdog
    from lspr_imaging_app.opengl_surface import configure_opengl_surface
    from lspr_imaging_app.panels.image.panel import ImagePanel
    from lspr_imaging_app.storage.app_settings import load_app_settings
    from lspr_imaging_app.version import version_string

    system = configure_logging(app_version=version_string())
    apply_switch_interval()
    configure_opengl_surface()
    app = QApplication(sys.argv[:1])
    QPixmapCache.setCacheLimit(max(QPixmapCache.cacheLimit(), app_rewrite._PIXMAP_CACHE_KB))

    gaps: list[tuple[float, float]] = []  # (seconds since start, gap ms)
    beat = {"last": time.perf_counter(), "t0": time.perf_counter()}

    def heartbeat() -> None:
        now = time.perf_counter()
        gap = (now - beat["last"]) * 1000.0
        if gap > 100.0:
            gaps.append((now - beat["t0"], gap))
        beat["last"] = now

    heart = QTimer()
    heart.setInterval(20)
    heart.timeout.connect(heartbeat)
    heart.start()

    settings = dataclasses.replace(load_app_settings(), last_dataset_folder=str(dataset), auto_reopen_last_dataset=True)
    t_build = time.perf_counter()
    prof_start("build")
    window = app_rewrite.build_main_window(settings, on_settings_changed=lambda *_args: None)  # never writes the settings file
    if os.environ.get("LSPR_GC_FREEZE", "1") != "0":
        window.long_lived_objects.switch_on()  # as `app_rewrite.main` does
    if os.environ.get("BENCH_CHECK_PROCESS", "1") != "0":  # as `app_rewrite.main` does; 0 = the check on its thread (the comparison)
        from lspr_imaging_app.analysis.scan_check_process import CheckProcess as _CheckProcess

        window.scan_results_module.use_check_process(_CheckProcess())
    window.show()
    prof_stop("build")
    print(f"build_main_window + show: {(time.perf_counter() - t_build) * 1000:.0f} ms", flush=True)
    start_gui_stall_watchdog(app, system)
    panel = window.findChild(ImagePanel)

    def phase_open() -> None:
        big = sorted(gaps, key=lambda g: -g[1])[:12]
        print(f"\n== open: {len(gaps)} GUI-thread gaps > 100 ms in the first {settle_s:.0f} s, {sum(g for _t, g in gaps) / 1000:.1f} s in all; largest:", flush=True)
        for t, g in sorted(big):
            print(f"   at {t:6.1f} s  {g:7.0f} ms")
        QTimer.singleShot(200, phase_snapshot)

    def phase_snapshot() -> None:
        results = _scan_results(window)
        if results is None:
            print("\n== snapshot: no ScanResultsModule found", flush=True)
        else:
            counts = collections.Counter()
            from lspr_imaging_app.roi import toolbox as toolbox_module

            real_rois_at = toolbox_module.RoiToolbox.rois_at

            def counted(self, cube):
                counts["rois_at"] += 1
                return real_rois_at(self, cube)

            toolbox_module.RoiToolbox.rois_at = counted
            times = []
            for k in range(3):
                source = results._source_factory()
                if k == 2:
                    prof_start("snapshot")
                started = time.perf_counter()
                snapshot = scan_jobs.snapshot_source(source)
                times.append((time.perf_counter() - started) * 1000.0)
                if k == 2:
                    prof_stop("snapshot")
            toolbox_module.RoiToolbox.rois_at = real_rois_at
            rois = source.rois()
            with_timeline = sum(1 for r in rois if getattr(r, "timeline", None))
            n_cubes = len(snapshot.cube_indices())
            print(
                f"\n== snapshot: {', '.join(f'{t:.0f}' for t in times)} ms; cubes {n_cubes}, ROIs {len(rois)} ({with_timeline} with a timeline), "
                f"rois_at calls {counts['rois_at'] // 3} per snapshot", flush=True,
            )
            # the per-cube path (no rois_for_cubes) must give the same ROIs on every cube, field for field
            started = time.perf_counter()
            old = scan_jobs.snapshot_source(dataclasses.replace(results._source_factory(), rois_for_cubes=None))
            old_ms = (time.perf_counter() - started) * 1000.0
            same = all(tuple(old.rois_at(c)) == tuple(snapshot.rois_at(c)) for c in snapshot.cube_indices())
            print(f"   per-cube path: {old_ms:.0f} ms; same ROIs on every cube: {same}", flush=True)
            # the check in its worker process (scan_check_process.py): what pickling the snapshot costs the app, and the same answer as here
            import pickle

            import numpy as np

            from lspr_imaging_app.analysis.scan_check_process import CheckProcess, PackedSnapshot, StoredHashes, check_staleness

            if results._stored is not None:
                snap = scan_jobs.take_snapshot(results._source_factory())
                stored_hashes = StoredHashes.of(results._stored)
                t0 = time.perf_counter()
                packed = PackedSnapshot.of(snap)
                pack_ms = (time.perf_counter() - t0) * 1000.0
                t0 = time.perf_counter()
                blob = pickle.dumps((packed, stored_hashes), protocol=pickle.HIGHEST_PROTOCOL)
                pickle_ms = (time.perf_counter() - t0) * 1000.0
                back = pickle.loads(blob)[0].unpack()

                def same_table(a: dict, b: dict) -> bool:
                    if list(a) != list(b):
                        return False
                    return all(np.array_equal(x, y) if isinstance(x, np.ndarray) else x == y for x, y in zip(a.values(), b.values()))

                tables = ("spectral", "paths", "affines", "masks", "warps", "times", "wavelengths", "rois_by_cube")
                equal = {name: same_table(getattr(snap, name), getattr(back, name)) for name in tables}
                print(f"== packed snapshot: pack {pack_ms:.0f} ms, pickle {pickle_ms:.0f} ms, {len(blob) / 1e6:.1f} MB; tables equal after the trip: {equal}", flush=True)
                here = check_staleness(snap, stored_hashes)
                process = CheckProcess()
                ends = []
                for _ in range(2):
                    t0 = time.perf_counter()
                    there, where = process.run(snap, stored_hashes)
                    ends.append((time.perf_counter() - t0) * 1000.0)
                process.shutdown()
                print(
                    f"== check process: pickle {pickle_ms:.0f} ms, {len(blob) / 1e6:.1f} MB; end to end {ends[0]:.0f} ms (cold), {ends[1]:.0f} ms (warm) [{where}]; "
                    f"same answer as here: {(there.stale, there.reason) == (here.stale, here.reason)} ({len(here.stale)} stale)",
                    flush=True,
                )
            # the scan check's own work (what its thread does), here on this thread: plan, hashes, comparison with the stored file
            from lspr_imaging_app.analysis.scan_fingerprint import cell_hashes
            from lspr_imaging_app.analysis.scan_store import stale_cube_indices

            if results._stored is not None:
                t0 = time.perf_counter()
                plan = scan_jobs.build_scan_plan(snapshot, resolve_masks=False)
                t1 = time.perf_counter()
                hashes = cell_hashes(plan)
                t2 = time.perf_counter()
                stale, reason = stale_cube_indices(results._stored, plan, hashes)
                t3 = time.perf_counter()
                import hashlib

                digest = hashlib.blake2b(hashes.tobytes(), digest_size=8).hexdigest()
                print(
                    f"== check work: plan {(t1 - t0) * 1000:.0f} ms, hashes {(t2 - t1) * 1000:.0f} ms, compare {(t3 - t2) * 1000:.0f} ms; "
                    f"{len(stale)} stale of {len(plan.cube_indices)} ({reason or '-'}); distinct ROI sets {len({id(j.rois) for j in plan.jobs})}; hashes {digest}",
                    flush=True,
                )
        QTimer.singleShot(200, phase_gc)

    def phase_gc() -> None:
        as_run = []
        for _ in range(3):  # the app as it runs (frozen after its load, when gc_freeze is on)
            started = time.perf_counter()
            gc.collect()
            as_run.append((time.perf_counter() - started) * 1000.0)
        print(f"\n== gc as the app runs: {gc.get_freeze_count():,} frozen; full collection {', '.join(f'{v:.1f}' for v in as_run)} ms", flush=True)
        app_frozen = gc.get_freeze_count()
        gc.unfreeze()
        gc.collect()
        objects = gc.get_objects()
        by_type = collections.Counter(type(o).__name__ for o in objects)
        print(f"\n== gc: {len(objects):,} tracked objects; threshold {gc.get_threshold()}; top types:", flush=True)
        for name, count in by_type.most_common(18):
            print(f"   {count:10,}  {name}")
        del objects
        full = []
        for _ in range(3):
            started = time.perf_counter()
            gc.collect()
            full.append((time.perf_counter() - started) * 1000.0)
        gc.freeze()
        frozen = []
        for _ in range(3):
            started = time.perf_counter()
            gc.collect()
            frozen.append((time.perf_counter() - started) * 1000.0)
        print(f"   full collection: {', '.join(f'{v:.0f}' for v in full)} ms;  after gc.freeze() ({gc.get_freeze_count():,} frozen): {', '.join(f'{v:.1f}' for v in frozen)} ms", flush=True)
        if not app_frozen:
            gc.unfreeze()  # (the app had nothing frozen: leave it so)
        QTimer.singleShot(200, phase_zoom)

    def zoom_series(label: str) -> None:
        view = panel.canvas.view
        viewport = view.viewport()
        centre = QPointF(viewport.width() / 2.0, viewport.height() / 2.0)
        notches = []
        prof_start("zoom")
        for k in range(40):
            delta = 120 if k < 20 else -120
            event = QWheelEvent(
                centre, QPointF(viewport.mapToGlobal(centre.toPoint())), QPoint(0, 0), QPoint(0, delta),
                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
            )
            t0 = time.perf_counter()
            QApplication.sendEvent(viewport, event)
            t1 = time.perf_counter()
            viewport.repaint()
            t2 = time.perf_counter()
            app.processEvents()
            t3 = time.perf_counter()
            notches.append(((t1 - t0) * 1000.0, (t2 - t1) * 1000.0, (t3 - t2) * 1000.0, (t3 - t0) * 1000.0))
        prof_stop("zoom")
        cols = list(zip(*notches))

        def stats(values) -> str:
            values = sorted(values)
            return f"median {st.median(values):7.1f}  p95 {values[int(0.95 * (len(values) - 1))]:7.1f}  max {values[-1]:7.1f}"

        screen = window.screen()
        print(f"\n== zoom, {label}: 40 notches, image view {view.width()}x{view.height()} at dpr {screen.devicePixelRatio()} (ms per notch)", flush=True)
        for name, values in zip(("event", "repaint", "events", "total"), cols):
            print(f"   {name:8s} {stats(values)}")

    def phase_zoom() -> None:
        zoom_series("idle")
        results = _scan_results(window)
        if results is not None:
            results._start_check()  # a staleness check, as after an edit: its thread runs while the wheel turns
            print(f"   (check started: {results._checking}; the next series runs while it works)", flush=True)
            zoom_series("while the scan check runs")
            print(f"   (check still running at the end of the series: {results._checking})", flush=True)
        print(f"\nlog: {system.log_path}", flush=True)
        QTimer.singleShot(300, finish)

    def finish() -> None:
        window.close()
        app.quit()

    QTimer.singleShot(int(settle_s * 1000), phase_open)
    QTimer.singleShot(int((settle_s + 240) * 1000), app.quit)  # safety net
    app.exec()
    os._exit(0)


def _scan_results(window):
    from lspr_imaging_app.analysis.scan_results import ScanResultsModule

    frozen = gc.get_freeze_count()
    if frozen:
        gc.unfreeze()  # (frozen objects are not in get_objects)
    try:
        for candidate in gc.get_objects():
            if isinstance(candidate, ScanResultsModule):
                return candidate
        return None
    finally:
        if frozen:
            gc.freeze()


if __name__ == "__main__":  # the app's helper processes import this file again: they must not start a second app
    main()
