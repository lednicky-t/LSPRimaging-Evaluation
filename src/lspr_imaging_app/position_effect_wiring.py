"""The Position menu's **Estimate effect**, wired to the app's modules (2026-12-06; out of `app_rewrite.py` for its size budget,
`test_lspri_panel_size_budget.py`).

* `position_effect_request`: what the estimate compares, built on the GUI thread (the scan sources are snapshots taken now), or why it cannot run.
* `build_position_effect`: the `PositionEffectModule`, its fits in the Sensorgram's helper process, cleared with the dataset and the session.

``m`` is `app_wiring.modules.AppModules` (not imported: it lives a layer above).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PyQt6.QtWidgets import QApplication, QWidget

from .analysis.position_effect import EffectRequest, choose_windows, movement_px
from .analysis.scan_jobs import ScanSource, snapshot_source, source_from_modules
from .image_tools.corrections.module import CorrectionsModule
from .selection.position_effect_module import PositionEffectModule


def position_effect_request(m: Any, q_px: float) -> EffectRequest | str:
    """What "Estimate effect" compares, or why it cannot run. The correction is the one the wand would apply now
    (`PositionCheckModule.correction_table`); "off" is the chromatic correction alone, so the comparison is the same whether the position
    correction is switched on at the moment or not. ``q_px``: the correction grid (the Position group's)."""
    chromatic = m.chromatic
    base = int(chromatic.settings().reference_spectral_cube_index) if chromatic.has_fitted_models else None
    table, why = m.position_check.correction_table(base, q_px)
    if table is None:
        return why
    windows = choose_windows(table.cubes, movement_px(table.shift_px, table.angle_rad, table.shape))
    if not windows:
        return "the correction moves no stretch of cubes: there is nothing to compare."
    metric = m.analysis_settings.metric_settings()
    cubes = set(int(c) for c in m.dataset.spectral_cubes())
    extra: tuple[int, ...] = ()
    if metric.uses_template:  # the template shift's reference cubes: scanned too, so the template is the Sensorgram's own
        first, last = metric.reference_cube_range()
        extra = tuple(c for c in range(first, last + 1) if c in cubes)
    wanted = sorted({c for w in windows for c in w.cubes} | set(extra))
    records = m.dataset.record_map()
    with_position = CorrectionsModule(chromatic)
    with_position.restore_state(table, True)

    def source(transforms) -> ScanSource:
        return source_from_modules(
            dataset=m.dataset, frame_roles=m.frame_roles, roi_toolbox=m.roi_toolbox, geometry=m.geometry, background=m.background,
            chromatic=transforms, mask=m.mask, records=records,
        )

    rois = [r.area_roi_id for r in m.roi_toolbox.rois()]
    return EffectRequest(
        off=snapshot_source(source(chromatic), wanted), on=snapshot_source(source(with_position), wanted), windows=windows, extra_cubes=extra,
        sample_ids=frozenset(int(i) for i in m.roi_toolbox.sample_ids(rois)), formula_key=m.roi_toolbox.detection_settings().formula_key,
        metric=metric, largest_shift_px=table.largest_shift_px(),
    )


def build_position_effect(m: Any, window: QWidget, grid: Callable[[], float]) -> PositionEffectModule:
    """Two scans of a few stretches of cubes and the session's fits in the Sensorgram's helper process (no pool yet: fitted in the run's thread)."""
    effect = PositionEffectModule(lambda: position_effect_request(m, grid()), lambda: None if m.trace_store.pool() is None else m.trace_store.pool().run, window)
    app = QApplication.instance()
    if app is not None:
        app.aboutToQuit.connect(effect.shutdown)
    m.dataset.dataset_cleared.connect(effect.clear)
    m.session_coordinator.active_session_changed.connect(lambda _root: effect.clear())
    return effect
