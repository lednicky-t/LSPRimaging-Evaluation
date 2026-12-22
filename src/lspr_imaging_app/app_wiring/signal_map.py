"""The Analysis tab's Signal map group wired to the `SignalMapModule` and the Image panel's drawing of it
(out of `app_rewrite.py` 2026-12-22, maintainability audit F4)."""

from __future__ import annotations

from PyQt6.QtCore import QPoint

from ..analysis.signal_map import TABLE_SHOW_OP, legend_decimals, signal_map_table
from ..panels.image import ImagePanel
from ..panels.image.movable_decoration import Anchor
from ..panels.plot_export_button import ExportData, PlotExportButton
from ..panels.ui_state import UiStateStore
from ..storage.ui_state_keys import SIGNAL_MAP_LEGEND_DECIMALS, SIGNAL_MAP_LEGEND_PLACE, read
from .modules import AppModules


def wire_signal_map(m: AppModules, image_panel: ImagePanel, ui_state: UiStateStore) -> PlotExportButton:
    """The Analysis tab's Signal map group, the `SignalMapModule` and the Image panel's drawing of it (2026-11-10). Restores the remembered controls (and hands
    them to the module), passes the user's choices on, hands the module's view to the panel, and makes the group's export button (the Image plot as a figure, the
    map's values as CSV), which is returned so it gets the same export context as the other plots.

    The on / off switch itself is **not** remembered: switching the map on calculates, and the app calculates only when asked (the analysis rule)."""
    module, group, display = m.signal_map, image_panel.ribbon.analysis_tab.signal_map, image_panel.signal_map
    tab = image_panel.ribbon.analysis_tab
    for key, widget in (
        ("signal_map/show", group.show_combo), ("signal_map/pair", group.pair_combo), ("signal_map/per", group.per_combo),
        ("signal_map/scheme", group.scheme_combo), ("signal_map/range", group.range_combo), ("signal_map/low", group.low_spin),
        ("signal_map/high", group.high_spin), ("signal_map/legend", group.legend_button), ("signal_map/hover", group.hover_button),
    ):
        ui_state.bind(key, widget)
    module.set_show(group.show_key())
    module.set_pair(group.pair())
    module.set_per(group.per())
    module.set_scheme(group.scheme())
    module.set_range(group.range_mode(), *group.fixed_range())
    group.set_legend_decimals(legend_decimals(read(ui_state, SIGNAL_MAP_LEGEND_DECIMALS)))  # a remembered value outside the range (a hand-edited file) is brought inside it
    display.set_legend_decimals(group.legend_decimals())
    display.set_legend_visible(group.legend_button.isChecked())
    display.set_hover_enabled(group.hover_button.isChecked())

    def refresh_steps(*_args: object) -> None:
        group.step_picker.set_steps(m.experiment_plan.steps(), None, group.step_picker.current_ref())

    def announce_if_blocked() -> None:
        reason = module.blocked_reason()
        if reason:
            tab.status_message.emit(reason)

    def enabled(on: bool) -> None:
        module.set_enabled(on)
        if on:
            announce_if_blocked()

    def refresh() -> None:
        if not module.calculate():
            tab.status_message.emit(module.status())

    def state(*_args: object) -> None:
        group.set_state(module.status(), module.needs_refresh())
        tab.info_changed.emit()

    # TODO(item 16, quantity catalogue): the Show list follows the table by hand here; the catalogue makes this one line.
    def follow_table_columns(*_args: object) -> None:  # the Show list offers the ROI table's own columns (S_bulk) while the table has them: one pool
        group.set_table_shows([key for key, op in TABLE_SHOW_OP.items() if m.step_table.compare_ref(op) is not None])

    refresh_steps()
    follow_table_columns()
    m.step_table.columns_changed.connect(follow_table_columns)
    m.experiment_plan.steps_changed.connect(refresh_steps)
    group.enabled_toggled.connect(enabled)
    group.show_changed.connect(module.set_show)
    group.pair_changed.connect(module.set_pair)
    group.step_changed.connect(module.set_step)
    group.per_changed.connect(module.set_per)
    group.scheme_changed.connect(module.set_scheme)
    group.range_changed.connect(module.set_range)
    group.refresh_requested.connect(refresh)
    group.legend_toggled.connect(display.set_legend_visible)
    group.legend_decimals_changed.connect(display.set_legend_decimals)
    group.legend_decimals_changed.connect(lambda decimals: ui_state.set(SIGNAL_MAP_LEGEND_DECIMALS.key, decimals))
    group.hover_toggled.connect(display.set_hover_enabled)
    module.view_changed.connect(display.set_view)
    module.status_changed.connect(state)
    state()

    def edit_bound(which: str, where: QPoint) -> None:  # a click on a legend number: the other end keeps the value shown now
        view = module.view()
        if view is not None:
            group.popup_bound_editor(which, view.low, view.high, view.decimals(), where)

    # Cube signal follows the Image panel's cube; Subtract baseline is the Sensorgram's switch, shown and changed here too.
    module.set_cube(m.selection.current_cube())
    m.selection.cube_changed.connect(module.set_cube)
    group.set_baseline_checked(module.baseline_enabled())
    m.analysis_settings.settings_changed.connect(lambda _change: group.set_baseline_checked(module.baseline_enabled()))
    group.baseline_toggled.connect(module.set_baseline_enabled)

    display.legend.scheme_clicked.connect(group.popup_scheme_menu)
    display.legend.context_requested.connect(lambda where: group.popup_context_menu(where, legend_moved=display.legend.anchor() is not None))
    display.legend.set_anchor(Anchor.from_payload(read(ui_state, SIGNAL_MAP_LEGEND_PLACE)))
    display.legend.moved.connect(lambda anchor: ui_state.set(SIGNAL_MAP_LEGEND_PLACE.key, anchor.to_payload() if anchor is not None else None))
    group.legend_reset_requested.connect(display.legend.reset_place)
    display.legend.bound_clicked.connect(edit_bound)

    def data() -> ExportData | None:
        view = module.view()
        if view is None:
            return None
        return ExportData({"signal_map": signal_map_table(view, module.roi_ids())}, module.export_info())

    button = image_panel.image_figure.export_button("signal_map", group, data)
    group.set_export_button(button)
    return button
