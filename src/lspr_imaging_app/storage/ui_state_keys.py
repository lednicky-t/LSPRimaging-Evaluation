"""Every UI-state value that is wired by hand (not a widget `bind`) as one
table, and the one-time migration from the `AppSettings` fields
some of them replaced. A widget's own `ui_state.bind("area/name", widget)` key
stays next to the widget (that is the one-line convention); everything else is
named here, so no key is a string literal in two places.

Why: `AppSettings` had grown to 37 hand-wired fields (a field, a constructor
argument and a signal per value), the shape the 2026-09-30 status doc warned
about at 5. Values that belong to a panel's controls now live in the generic
`AppSettings.ui_state` dict (`panels/ui_state.py`), keyed "area/name". A value
that is wired by hand (not a widget `bind`) is one row below: key, default,
type. Adding one is a row plus its wiring line - no new `AppSettings` field, no
migration of the settings schema.

`AppSettings` keeps only app-level state (last dataset, theme, window and dock
layout, open Workflow section) and `ui_state` itself.

**Reading is validated.** A settings file is JSON a person can edit: a value of
the wrong type falls back to the row's default instead of reaching a panel.

**Migration** (`migrate_legacy_fields`, called by `load_app_settings`): a
settings file written before this change has the old fields at the top level.
Each is copied to its new key unless that key is already set (a new-style value
wins), and the old field is dropped on the next save. Composite values
(the Image view range, the highlight range with its dataset) are only migrated
when every part is present and valid. Nothing else about the file changes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, TypeGuard


class _Getter(Protocol):
    def get(self, key: str, default: object = None) -> object: ...


@dataclass(frozen=True)
class UiKey:
    key: str
    default: object
    kind: type  # bool, int, float, str or list
    legacy: str | None = None  # the AppSettings field this key replaced, migrated on load

    def valid(self, value: object) -> bool:
        if value is None:
            return self.default is None  # `None` is only a legal saved value for keys that default to it
        if self.kind is bool:
            return isinstance(value, bool)
        if self.kind is int:
            return isinstance(value, int) and not isinstance(value, bool)
        if self.kind is float:
            return isinstance(value, (int, float)) and not isinstance(value, bool)
        return isinstance(value, self.kind)


def read(store: _Getter, key: UiKey) -> object:
    """The saved value if it has the right type, else the key's default."""
    value = store.get(key.key)
    if value is None or not key.valid(value):
        return key.default
    if key.kind is float and isinstance(value, int):
        return float(value)
    return value


# -- File -> Session: recent sessions and Find Sessions ------------------------------
RECENT_SESSIONS = UiKey("sessions/recent", None, list)  # storage/recent_sessions.py
SESSION_SEARCH_FOLDER = UiKey("sessions/search_folder", None, str)
SESSION_SEARCH_GEOMETRY = UiKey("sessions/search_geometry", None, str)
SESSION_SEARCH_HEADER = UiKey("sessions/search_header", None, str)

# -- Histogram panel ---------------------------------------------------------------
HISTOGRAM_Y_MODE = UiKey("histogram/y_mode", "percent", str, "histogram_y_mode")
HISTOGRAM_LOG_Y = UiKey("histogram/log_y", False, bool, "histogram_log_y")
HISTOGRAM_BIN_WIDTH = UiKey("histogram/bin_width_px", 512.0, float, "histogram_bin_width_px")
# "histogram/line_width_px" (Histogram settings > Line width) is gone: a saved value is not read.

# -- Image panel: ribbon, overlays, background view -----------------------------------
IMAGE_RIBBON_CATEGORY = UiKey("image/ribbon_category", None, str, "image_ribbon_category")
IMAGE_SHOW_BACKGROUND = UiKey("image/show_background", False, bool, "show_background")
MASK_OVERLAY_VISIBLE = UiKey("image/mask_overlay_visible", True, bool, "mask_overlay_visible")
MASK_OVERLAY_COLOR = UiKey("image/mask_overlay_color", None, str, "mask_overlay_color")  # None = the theme's color
MASK_OVERLAY_ALPHA = UiKey("image/mask_overlay_alpha", 0.5, float, "mask_overlay_alpha")
HIGHLIGHT_OVERLAY_VISIBLE = UiKey("image/highlight_overlay_visible", True, bool, "highlight_overlay_visible")
HIGHLIGHT_OVERLAY_COLOR = UiKey("image/highlight_overlay_color", None, str, "highlight_overlay_color")
HIGHLIGHT_OVERLAY_ALPHA = UiKey("image/highlight_overlay_alpha", 0.42, float, "highlight_overlay_alpha")
OVERLAY_KEYS = {
    "mask": (MASK_OVERLAY_VISIBLE, MASK_OVERLAY_COLOR, MASK_OVERLAY_ALPHA),
    "highlight": (HIGHLIGHT_OVERLAY_VISIBLE, HIGHLIGHT_OVERLAY_COLOR, HIGHLIGHT_OVERLAY_ALPHA),
}

# -- Chromatic tab ------------------------------------------------------------------------
CHROMATIC_LANDMARK_COUNT = UiKey("chromatic/landmark_count", 15, int, "chromatic_landmark_count")
CHROMATIC_STRIDE = UiKey("chromatic/stride", 3, int, "chromatic_stride")
CHROMATIC_BORDER_PERCENT = UiKey("chromatic/border_percent", 5.0, float, "chromatic_border_percent")
CHROMATIC_MAX_STEP = UiKey("chromatic/max_step_px", 5.0, float, "chromatic_max_step_px")
CHROMATIC_FEATURE_DIAMETER = UiKey("chromatic/feature_diameter_px", None, float, "chromatic_feature_diameter_px")
CHROMATIC_SHOW_LANDMARKS = UiKey("chromatic/show_landmarks", True, bool, "chromatic_show_landmarks")
CHROMATIC_ALL_WAVELENGTHS = UiKey("chromatic/all_wavelengths", False, bool, "chromatic_landmarks_all_wavelengths")
CHROMATIC_CHECK_STABILITY = UiKey("chromatic/check_stability", False, bool)  # Run also compares cubes over the run

# -- Keys with no retired field behind them (panels read and write these through `restore_ui_state`) ----
HISTOGRAM_CURSOR_READOUT = UiKey("histogram/cursor_readout", False, bool)
# Per-curve legend style overrides, one JSON object as text (see panels/histogram/curve_style_menu.py).
HISTOGRAM_CURVE_STYLES = UiKey("histogram/curve_styles", "{}", str)
# Icon-row toggle: False = the plot narrows to the area selection, True = the whole frame plus the selection / lock as extra curves.
HISTOGRAM_SHOW_EVERYTHING = UiKey("histogram/show_everything", False, bool)
IMAGE_CURSOR_READOUT = UiKey("image/cursor_readout", False, bool)
IMAGE_EXPORT_FRAME_ONLY = UiKey("image/export_frame_only", False, bool)  # export menus: "Image frame only" (panels/image/image_figure_export.py)
IMAGE_SCALE_BAR_COLOR = UiKey("image/scale_bar_color", None, str)
# Where the user dragged the scale bar / the signal map's legend: `panels/image/movable_decoration.Anchor.to_payload()`; None = the default place.
IMAGE_SCALE_BAR_PLACE = UiKey("image/scale_bar_place", None, list)
SIGNAL_MAP_LEGEND_PLACE = UiKey("signal_map/legend_place", None, list)
# The scale bar's length the user fixed, one per unit it can show ("px", "um"); None = follows the zoom.
IMAGE_SCALE_BAR_LENGTH: dict[str, UiKey] = {
    "px": UiKey("image/scale_bar_length_px", None, float),
    "um": UiKey("image/scale_bar_length_um", None, float),
}
SELECTION_COMBINE_MODE = UiKey("selection/combine_mode", "replace", str)  # the selection toolbar's mode button: replace / add / subtract / intersect
SELECTION_WAND_METHOD = UiKey("selection/wand_method", "contrast", str)  # the magic wand's method: contrast / brightness / edges (WandMethod values)
SELECTION_BRUSH_KIND = UiKey("selection/brush_kind", "freehand", str)  # the selection brush's kind: freehand / lines (BrushKind values)
IMAGE_ROI_LABELS = UiKey("image/roi_labels", False, bool)
# The Image panel's layers (panels/image/layers.py): the Image layer's eye and the active layer ("image" / "roi" / "mask").
IMAGE_LAYER_IMAGE_VISIBLE = UiKey("image/layer_image_visible", True, bool)
IMAGE_ACTIVE_LAYER = UiKey("image/active_layer", "image", str)
# The signal map legend's decimals (panels/image/signal_map_group.py, Settings > Decimals). The default is `analysis.signal_map.LEGEND_DECIMALS_DEFAULT`
# (a test pins that they agree); the range is applied on reading, by `legend_decimals`.
SIGNAL_MAP_LEGEND_DECIMALS = UiKey("signal_map/legend_decimals", 2, int)
# The selection toolbar's View pop-up (panels/image/selection_style.py): per look ("past" / "present", the names of selection_palette.py:
# storage may not import panels) a colour (None = the palette's), a fill step (0 = no fill) and whether the border (the crawling dashes) is
# drawn at all (with every border off nothing animates). The drag's "result" outline wears the past's look; it had keys of its own
# (`selection/result_*`) for a few hours on 2026-11-16, which are no longer read.
SELECTION_STYLE_KEYS = {
    role: {
        "color": UiKey(f"selection/{role}_color", None, str),
        "fill": UiKey(f"selection/{role}_fill_step", 0, int),
        "border": UiKey(f"selection/{role}_border", True, bool),
    }
    for role in ("past", "present")
}
ROI_OVERLAY_KEYS = {
    kind: {
        "visible": UiKey(f"image/roi_{kind}_visible", True, bool),
        "color": UiKey(f"image/roi_{kind}_color", None, str),  # None = the panel's own default colour
        "alpha": UiKey(f"image/roi_{kind}_alpha", 1.0, float),
    }
    for kind in ("sample", "reference")
}
IMAGE_OVERLAY_CACHE_MB = UiKey("image/overlay_cache_mb", 256, int)  # Edit -> Preferences: ROI overlay cache size in MB; 0 = off
# Edit -> Preferences: draw the image view with the graphics card (OpenGL viewport). Off by default (faster Play at 4K:
# docs/play_diagnosis_2026-11-11.md section 6d). The removed keys "display/resolution" and "image/own_window" may linger in old settings: unread.
IMAGE_GPU_DRAWING = UiKey("image/gpu_drawing", False, bool)
# The Image panel's two side ribbons (`panels/image/side_rails.py`): which side of the image each stands on ("left" | "right"; anything else in a
# settings file falls back to the default) and whether it is rolled down (True) or up. They replace "image/view_placement" (Edit -> Preferences, 2026-11-21;
# the View tab of the top ribbon is gone): that key may linger in an old settings file, unread.
IMAGE_SELECTION_RAIL_SIDE = UiKey("image/selection_rail_side", "left", str)
IMAGE_SELECTION_RAIL_OPEN = UiKey("image/selection_rail_open", True, bool)
IMAGE_VIEW_RAIL_SIDE = UiKey("image/view_rail_side", "right", str)
IMAGE_VIEW_RAIL_OPEN = UiKey("image/view_rail_open", True, bool)
RAIL_KEYS: dict[str, tuple[UiKey, UiKey]] = {  # the rail's key in `SideRails` -> (its side, its roll-up)
    "selection": (IMAGE_SELECTION_RAIL_SIDE, IMAGE_SELECTION_RAIL_OPEN),
    "view": (IMAGE_VIEW_RAIL_SIDE, IMAGE_VIEW_RAIL_OPEN),
}
# Edit -> Preferences, Refractive indices (plan/refractive_index.py): the refractometer's measuring wavelength in nm, stamped on an RI table
# when it is imported (0 = not given), and the age in days above which an RI measurement is shown in amber (maintainer: 7). Default wavelength: the lab's
# refractometer, a Rudolph Research J357 with a 589.3 nm LED source (maintainer).
RI_WAVELENGTH_NM = UiKey("refractive_index/wavelength_nm", 589.3, float)
RI_AGE_WARNING_DAYS = UiKey("refractive_index/age_warning_days", 7, int)
# Edit -> Preferences, Performance (display_options.py): how sharp the window is drawn. "full" | "standard" (Windows draws a 96-dpi window and
# stretches it: faster on a 4K screen, softer text). Read before the QApplication exists; applied at the next start.
DISPLAY_RESOLUTION = UiKey("display/resolution", "full", str)
# Edit -> Preferences: parallel work (lspr_core.perf; read by perf_setup.py). Mode "standard" (default) | "auto" (tune) | "manual";
# 0 workers = not chosen.
PERF_MODE = UiKey("perf/mode", "standard", str)
PERF_MANUAL_WORKERS = UiKey("perf/manual_workers", 0, int)
PERF_RESERVED_CORES = UiKey("perf/reserved_cores", 1, int)
PERF_LOW_PRIORITY = UiKey("perf/low_priority", True, bool)
# "analysis/mode" (the Analysis tab's Normal / Performance pick-up) is gone: the app always keeps its scan workers ready; a saved value is ignored.
SCAN_FOLLOW_RANGE = UiKey("analysis/follow_range", False, bool)  # Analysis > Update menu: the scan reads only the cubes of the Range
CUBE_DISPLAY_MODE = UiKey("app/cube_display_mode", "cube", str)  # "cube" (number) | "time" (start time of the first frame)
MASK_SCOPE = UiKey("mask/scope", None, str)  # a `MaskScope` value
# Image panel slider ribbon, slideshow settings (panels/image/slideshow.py)
SLIDER_RIBBON_OPEN = UiKey("image/slider_ribbon_open", True, bool)  # rolled down (True) or up
TOP_RIBBON_OPEN = UiKey("image/top_ribbon_open", True, bool)  # the tool ribbon above the canvas: rolled down (True) or up
SPECTRA_RIBBON_OPEN = UiKey("spectra/ribbon_open", True, bool)  # the Spectra panel's control row: rolled down (True) or up
PLOT_EXPORT_FOLDER = UiKey("export/last_folder", None, str)  # the folder a plot's figure or data was last saved to (all plots; the dialogs open there)
PLOT_EXPORT_FIGURE_FORMAT = UiKey("export/figure_format", "png", str)  # the file type a plot's figure was last saved as, "png" | "svg" (all plots; the dialog opens on it)
SPECTRA_X_UNIT = UiKey("spectra/x_unit", "nm", str)  # the Spectra plot's x axis: "nm" (wavelength) | "ev" (photon energy); double-click the axis label
SPECTRA_LINE_STYLE = UiKey("spectra/line_style", "solid", str)  # the line between the measured points: "solid" | "dash" | "dot" | "dashdot" (View menu)
SENSORGRAM_RIBBON_TAB = UiKey("sensorgram/ribbon_tab", "Data", str)  # the tab of the Sensorgram's control row that was shown: "Data", "View" or "Experimental plan" (a saved "Plot" from before 2026-11-27 matches no tab: the first is shown)
SENSORGRAM_ANCHOR_POINT_SCOPE = UiKey("sensorgram/anchor_point_scope", "all", str)  # whom a new baseline anchor point applies to: "all" ROIs or the lines "shown"
SENSORGRAM_RIBBON_OPEN = UiKey("sensorgram/ribbon_open", True, bool)  # the Sensorgram panel's control row: rolled down (True) or up
SENSORGRAM_BASELINE_BAND_VISIBLE = UiKey("sensorgram/baseline_band_visible", True, bool)  # the draggable baseline band (View group)
SENSORGRAM_BASELINE_BAND_COLOR = UiKey("sensorgram/baseline_band_color", None, str)  # None = the default blue
SENSORGRAM_BASELINE_BAND_ALPHA = UiKey("sensorgram/baseline_band_alpha", 0.28, float)  # fill opacity 0 - 1
# The plan bar (Sensorgram "Experimental plan" group, panels/sensorgram/plan_group.py). The show toggle, the height box and the text size box are widget `bind`s
# ("sensorgram/plan_visible", "sensorgram/plan_height", "sensorgram/plan_text_pt"); the rest are wired by hand and listed here.
SENSORGRAM_PLAN_POSITION = UiKey("sensorgram/plan_position", "top", str)  # "top" | "bottom"
SENSORGRAM_PLAN_ALPHA = UiKey("sensorgram/plan_alpha", 0.55, float)  # fill opacity 0 - 1
SENSORGRAM_PLAN_TEXT_MODE = UiKey("sensorgram/plan_text_mode", "whole", str)  # "whole" (the whole note) | "solution" (the text before the separator)
SENSORGRAM_PLAN_SEPARATORS = UiKey("sensorgram/plan_separators", "_-_ _--_", str)  # separators of the "solution" mode, split on spaces
SENSORGRAM_PLAN_TEXT_ALIGN = UiKey("sensorgram/plan_text_align", "bar", str)  # "bar" | "data": what the text position is measured against
SENSORGRAM_PLAN_TEXT_STOP_BAR = UiKey("sensorgram/plan_text_stop_bar", 3, int)  # 1 (bottom) - 5 (top) of the bar
SENSORGRAM_PLAN_TEXT_STOP_DATA = UiKey("sensorgram/plan_text_stop_data", 4, int)  # 1 (far below) - 5 (far above) the data of the step
SENSORGRAM_PLAN_ROLES_PLACE = UiKey("sensorgram/plan_roles_place", "auto", str)  # where the evaluation chips (B1 / S1 / Sb) sit: "top-left" | "top-right" | "auto" | "bottom-left" | "bottom-right" (the Evaluation menu's dice; auto = beside the bar, as always)
SENSORGRAM_EVAL_PAIRS = UiKey("sensorgram/eval_pairs", 1, int)  # how many evaluation pairs (B1+S1, B2+S2, ...) the Evaluation pop-up shows; a pair set in the plan is always shown
SENSORGRAM_BULK_WEIGHTING = UiKey("sensorgram/bulk_weighting", "inverse_variance", str)  # "inverse_variance" | "equal": how the S_bulk fit weights the steps (analysis/bulk_sensitivity.py)
SENSORGRAM_STATS_POSITION = UiKey("sensorgram/stats_position", "top", str)  # "top" | "bottom": the edge of the plot the step statistics table sits on
SENSORGRAM_LINE_STYLE = UiKey("sensorgram/line_style", "straight", str)  # "straight" | "spline": how the plot joins the points (View tab, Points & lines)
SENSORGRAM_LEGEND_MODE = UiKey("sensorgram/legend_mode", "auto", str)  # "auto" | "show" | "hide": the plot's legend (View tab; auto = named up to 24 lines, kept while it fits)
PLOTS_UNCERTAINTY_SHOW = UiKey("plots/uncertainty_show", True, bool)  # the LbL and S_bulk plot windows: draw the uncertainty of the points (bars or band)
PLOTS_UNCERTAINTY_KIND = UiKey("plots/uncertainty_kind", "sem", str)  # "sem" | "sd": the step mean's standard error, or the SD of the cubes in the step
PLOTS_UNCERTAINTY_STYLE = UiKey("plots/uncertainty_style", "bars", str)  # "bars" | "band"
SENSORGRAM_CHECKS_PAIR = UiKey("sensorgram/checks_pair", None, int)  # the evaluation pair the data checks compare (None: the first complete one)
SLIDESHOW_SPEED = UiKey("image/slideshow_speed", 1, int)  # 1, 2, 5, 10 or 20 (x), for the measurement timing
SLIDESHOW_TIMING = UiKey("image/slideshow_timing", "measurement", str)  # "measurement" (x the experiment's time) | "fps"
SLIDESHOW_FPS = UiKey("image/slideshow_fps", 10, int)  # 5, 10, 20, 30 or 40 steps per second, for the fps timing
SLIDESHOW_MODE = UiKey("image/slideshow_mode", "all", str)  # "all" | "one_wavelength" | "roi_states" | "mask_states" | "events"
SLIDESHOW_REPEAT = UiKey("image/slideshow_repeat", False, bool)
SLIDESHOW_SKIP_IGNORED = UiKey("image/slideshow_skip_ignored", True, bool)
SLIDESHOW_SKIP_DARK = UiKey("image/slideshow_skip_dark", False, bool)
SLIDESHOW_THIN_ROI_OUTLINE = UiKey("image/slideshow_thin_roi_outline", False, bool)
SLIDESHOW_END = UiKey("image/slideshow_end", "dataset", str)  # "cube" | "dataset"
# Colour of each mark on the Cube / Wavelength sliders (panels/image/slider_colors.py); None = the theme's colour
SLIDER_COLOR_KEYS = {role: UiKey(f"image/slider_color_{role}", None, str) for role in ("dark", "reference", "ignored")}
ROI_SCOPE = UiKey("roi/scope", None, str)  # "persistent" | "individual"; None = persistent
# The ROI row under the Cube slider (panels/image/timeline_strip.py): shown, and counting only the selected ROIs
ROI_ROW_VISIBLE = UiKey("image/roi_row_visible", True, bool)
ROI_ROW_SELECTED_ONLY = UiKey("image/roi_row_selected_only", False, bool)
# The two Mask rows under the Cube and wavelength sliders (panels/image/mask_rows.py): shown
MASK_ROWS_VISIBLE = UiKey("image/mask_rows_visible", True, bool)
EXPORT_SHARD = UiKey("export/shard", "", str)  # OME-Zarr tab Shard menu: a chunk-style key; "" = none (an unknown one is ignored)
ARRAY_KEYS = {  # ROIs tab, "Array" pop-out (panels/image/array.py); lengths are stored in pixels. (The key strings still say array_star/: renamed in code only, so saved settings survive.)
    "kind": UiKey("array_star/kind", "rectangular", str),
    "rows": UiKey("array_star/rows", 2, int),
    "cols": UiKey("array_star/cols", 2, int),
    "pitch_x": UiKey("array_star/pitch_x_px", 50.0, float),
    "pitch_y": UiKey("array_star/pitch_y_px", 50.0, float),
    "start_x": UiKey("array_star/start_x", 0.0, float),
    "start_y": UiKey("array_star/start_y", 0.0, float),
    "angle": UiKey("array_star/angle_deg", 0.0, float),
    "step_x": UiKey("array_star/pitch_factor_x", 1.0, float),
    "step_y": UiKey("array_star/pitch_factor_y", 1.0, float),
    "row_offset": UiKey("array_star/row_offset", 0.0, float),
    "regular": UiKey("array_star/regular_cell", False, bool),
    "advanced": UiKey("array_star/advanced_open", False, bool),
    "number_by": UiKey("array_star/number_by", "rows", str),
    "number_x": UiKey("array_star/number_start_x", 0.0, float),
    "number_y": UiKey("array_star/number_start_y", 0.0, float),
    "opacity": UiKey("array_star/preview_opacity", 0.5, float),
}

ARRAY_FIND_KEYS = {  # ROIs tab, "Find*" pop-out (panels/image/array_find.py): the array finder's thresholds and switches
    "slider": UiKey("array_find/strictness", 0.5, float),
    "similarity": UiKey("array_find/similarity", 0.6, float),
    "strength": UiKey("array_find/strength", 0.35, float),
    "position_tol": UiKey("array_find/position_tolerance", 0.05, float),
    "size_tol": UiKey("array_find/size_tolerance", 0.25, float),
    "fix_type": UiKey("array_find/fix_type", True, bool),
    "fix_size": UiKey("array_find/fix_size", True, bool),
    "place_missing": UiKey("array_find/place_missing", False, bool),
    "corners": UiKey("array_find/seeds_are_corners", True, bool),
    "bright": UiKey("array_find/bright_spots", False, bool),
    "use_mask": UiKey("array_find/use_mask", True, bool),
    "individual": UiKey("array_find/individual_sizes", False, bool),
    "advanced": UiKey("array_find/advanced_open", False, bool),
    "number_by": UiKey("array_find/number_by", "rows", str),
    "number_x": UiKey("array_find/number_start_x", 0.0, float),
    "number_y": UiKey("array_find/number_start_y", 0.0, float),
    "opacity": UiKey("array_find/preview_opacity", 0.5, float),
}
STRIPE_KEYS = {  # ROIs tab, "Stripes" pop-out (panels/image/stripe_find.py): the stripe array's settings; lengths in pixels
    "orientation": UiKey("stripes/orientation", "auto", str),
    "sample_dark": UiKey("stripes/sample_dark", True, bool),
    "column_width": UiKey("stripes/column_width_px", 20, int),
    "column_gap": UiKey("stripes/column_gap_px", 0, int),
    "edge_margin": UiKey("stripes/edge_margin_px", 4.0, float),
    "height_mode": UiKey("stripes/height_mode", "measured", str),
    "sample_height": UiKey("stripes/sample_height_px", 18, int),
    "reference_height": UiKey("stripes/reference_height_px", 18, int),
    "skip_edge": UiKey("stripes/skip_edge_stripes", True, bool),
    "align": UiKey("stripes/align_columns", False, bool),
    "references": UiKey("stripes/references", "both", str),
    "link_radius": UiKey("stripes/link_radius_px", 50.0, float),
    "link_max": UiKey("stripes/link_max", 0, int),
    "height_tol": UiKey("stripes/height_tolerance", 0.25, float),
    "level_tol": UiKey("stripes/level_tolerance", 0.15, float),
    "use_cut": UiKey("stripes/use_cut_bands", False, bool),
    "cut_share": UiKey("stripes/cut_min_share", 0.5, float),
    "advanced": UiKey("stripes/advanced_open", False, bool),
    "number_by": UiKey("stripes/number_by", "rows", str),
    "number_x": UiKey("stripes/number_start_x", 0.0, float),
    "number_y": UiKey("stripes/number_start_y", 0.0, float),
    "opacity": UiKey("stripes/preview_opacity", 0.5, float),
}
HAND_WIRED_KEYS: tuple[UiKey, ...] = (
    HISTOGRAM_CURSOR_READOUT, HISTOGRAM_CURVE_STYLES, HISTOGRAM_SHOW_EVERYTHING, IMAGE_CURSOR_READOUT, IMAGE_EXPORT_FRAME_ONLY,
    IMAGE_SCALE_BAR_COLOR, IMAGE_SCALE_BAR_PLACE, *IMAGE_SCALE_BAR_LENGTH.values(), SIGNAL_MAP_LEGEND_PLACE, IMAGE_ROI_LABELS, SELECTION_COMBINE_MODE, SELECTION_WAND_METHOD, SELECTION_BRUSH_KIND, IMAGE_LAYER_IMAGE_VISIBLE, IMAGE_ACTIVE_LAYER,
    SIGNAL_MAP_LEGEND_DECIMALS, IMAGE_OVERLAY_CACHE_MB, IMAGE_GPU_DRAWING, *(key for keys in RAIL_KEYS.values() for key in keys), RI_WAVELENGTH_NM, RI_AGE_WARNING_DAYS, DISPLAY_RESOLUTION, PERF_MODE, PERF_MANUAL_WORKERS, PERF_RESERVED_CORES, PERF_LOW_PRIORITY, SCAN_FOLLOW_RANGE,
    *(key for keys_for_kind in ROI_OVERLAY_KEYS.values() for key in keys_for_kind.values()),
    *(key for keys_for_role in SELECTION_STYLE_KEYS.values() for key in keys_for_role.values()),
    CUBE_DISPLAY_MODE, MASK_SCOPE, ROI_SCOPE, ROI_ROW_VISIBLE, ROI_ROW_SELECTED_ONLY, MASK_ROWS_VISIBLE, EXPORT_SHARD,
    *ARRAY_KEYS.values(), *ARRAY_FIND_KEYS.values(), *STRIPE_KEYS.values(), *SLIDER_COLOR_KEYS.values(), CHROMATIC_CHECK_STABILITY,
)

ALL_KEYS: tuple[UiKey, ...] = (
    HISTOGRAM_Y_MODE, HISTOGRAM_LOG_Y, HISTOGRAM_BIN_WIDTH,
    IMAGE_RIBBON_CATEGORY, IMAGE_SHOW_BACKGROUND,
    MASK_OVERLAY_VISIBLE, MASK_OVERLAY_COLOR, MASK_OVERLAY_ALPHA,
    HIGHLIGHT_OVERLAY_VISIBLE, HIGHLIGHT_OVERLAY_COLOR, HIGHLIGHT_OVERLAY_ALPHA,
    CHROMATIC_LANDMARK_COUNT, CHROMATIC_STRIDE, CHROMATIC_BORDER_PERCENT, CHROMATIC_MAX_STEP,
    CHROMATIC_FEATURE_DIAMETER, CHROMATIC_SHOW_LANDMARKS, CHROMATIC_ALL_WAVELENGTHS,
)

# -- Composite values (several parts that only make sense together) ------------------------------
# (The reference frame is no longer here: it is saved with the other frame roles in the session, selection/frame_roles_state.py.)

ROI_TABLE_VIEW_MODE = "roi_table/view_mode"  # "simple" | "geometry"
ROI_TABLE_SORT = "roi_table/sort"  # [column, descending]; a column of the view mode it was saved in
ROI_TABLE_COLLAPSED = "roi_table/collapsed"  # sorted group ids
ROI_TABLE_GROUP_ONLY = "roi_table/group_only"  # bool: the Groups-only view (every group stays collapsed)
ROI_TABLE_LABEL_ONLY_HIGHLIGHT = "roi_table/label_only_highlight"  # bool: a selected row is tinted in its Label column only (right-click menu); absent = the whole row
ROI_TABLE_GROUP_COLORING = "roi_table/group_coloring"  # dict: the "Color groups…" window's last options (`roi/group_coloring.GroupColoring.to_payload`)
ROI_TABLE_LINKED = "roi_table/linked_view"  # bool: the Linked view (each sample with its references)
SHORTCUTS_DIALOG_SIZE = "shortcuts_dialog/size"  # [width, height] of Help -> Keyboard shortcuts
SHORTCUTS_DIALOG_COLLAPSED = "shortcuts_dialog/collapsed"  # sorted section names the user collapsed there
DATASET_MANAGER_SIZE = "dataset_manager/size"  # [width, height] of File -> Dataset Manager
DATASET_MANAGER_PAGE = "dataset_manager/page"  # str: the page (tab) it was showing, "overview" | "plan" | "sessions"
CHECKS_WINDOW_SIZE = "checks_window/size"  # [width, height] of the Sensorgram's data-checks report window
CHECKS_WINDOW_NUMBERS = "checks_window/numbers_open"  # bool: its table of numbers per step is unfolded
POSITION_WINDOW_SIZE = "position_window/plot_size"  # [width, height] of the position window (with a plot; the older keys "position_window/size" and "position_window/compact_size" are ignored)
POSITION_WINDOW_VIEW = "position_window/view"  # "shift" | "steps": what its plot shows
POSITION_EVERY = UiKey("position/every", 5, int)  # the position check's density: one frame in every N, recording order
POSITION_GRID = UiKey("position/grid_px", 0.05, float)  # the position correction's grid (px): 0.02 / 0.05 / 0.1 (2026-12-07)
POSITION_SECONDS_PER_FRAME = UiKey("position/seconds_per_frame", None, float)  # this machine's last measured speed, for the run-time estimate
ROI_TABLE_COLUMN_WIDTHS = "roi_table/column_widths"  # one width per column (11; a list of the old 7 or 8 is still read)
ROI_TABLE_STEPS_SHOWN = "roi_table/steps_shown"  # bool: the step columns (mean / SD per experiment step) are on
ROI_TABLE_STEP_DISPLAY = "roi_table/step_display"  # "mean" | "std" | "both" (mean ± SD) | "sem" | "mean_sem": what the step cells show
ROI_TABLE_STEP_WIDTH_MANUAL = "roi_table/step_width_manual"  # int: the width the user gave every step column by dragging an edge; None or absent = each step column fits its content (the old key "roi_table/step_width" was written automatically and is ignored)
ROI_TABLE_HIDDEN_COLUMNS = "roi_table/hidden_columns"  # list of the columns the user hid (header right-click): a fixed column's number (1-7), a step's reference as a JSON object, or {"compare": [pair, operation]}; see panels/roi_table/column_keys.py
ROI_TABLE_FROZEN_UPTO ="roi_table/frozen_upto"  # int: the last frozen column (a fixed column's number, 0-7; -1 or absent = none); the columns up to it stay in view when the table scrolls sideways
ROI_TABLE_COLUMN_DISPLAY = "roi_table/column_display"  # [{"key": a column key payload (panels/roi_table/column_keys.py), "decimals": int or null (automatic), "notation": "normal" | "scientific"}, ...]: the number format the user chose per column (right-click a column header -> Display)
ROI_TABLE_COMPARE_COLUMNS = "roi_table/compare_columns"  # [[evaluation pair, "difference" | "snr"], ...]: the comparison columns after the step columns

IMAGE_VIEW_RANGE = "image/view_range"
"""``[[x_min, x_max], [y_min, y_max]]`` in image pixels; replaced the four
`image_view_*` fields. Applied only when all four numbers are present."""

HIGHLIGHT_RANGE = "histogram/highlight_range"
# The last file count (bytes, oldest file time) of each dataset folder, ``{folder: {"bytes": int, "oldest": float | None}}``, newest last:
# counting a big OME-Zarr takes ~21 s, so the size is shown from here at once and replaced when the new count is in.
FILE_STATS = "dataset/file_stats"
FILE_STATS_KEPT = 12  # datasets remembered; the oldest entry is dropped first
"""``{"dataset": str, "min": float, "max": float}``: an intensity range means
nothing on another dataset, so it carries the dataset folder it was set on
(replaced `highlight_range_min/max/dataset`)."""


DISPLAY_RANGE = "image/display_range"
"""``{"dataset": str, "fixed": bool, "min": float, "max": float}``: the Image panel's fixed display range
(black / white point in image values). Like the highlight range it means nothing on another dataset (other
exposure, other camera gain), so it carries the dataset folder it was set on."""


def _number(value: object) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _numbers(value: object, count: int) -> list[float] | None:
    """`value` as exactly `count` numbers, or `None`."""
    if not isinstance(value, (list, tuple)) or len(value) != count:
        return None
    numbers: list[float] = []
    for item in value:
        if not _number(item):
            return None
        numbers.append(float(item))
    return numbers


def read_view_range(store: _Getter) -> tuple[tuple[float, float], tuple[float, float]] | None:
    value = store.get(IMAGE_VIEW_RANGE)
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    x_range, y_range = _numbers(value[0], 2), _numbers(value[1], 2)
    if x_range is None or y_range is None:
        return None
    return (x_range[0], x_range[1]), (y_range[0], y_range[1])


def read_file_stats(store: _Getter, folder: str) -> tuple[int, float | None] | None:
    """``(bytes, oldest file time or None)`` remembered for `folder`, or `None` when nothing valid is saved for it."""
    table = store.get(FILE_STATS)
    entry = table.get(folder) if isinstance(table, dict) else None
    if not isinstance(entry, dict):
        return None
    size, oldest = entry.get("bytes"), entry.get("oldest")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0 or not (oldest is None or _number(oldest)):
        return None
    return size, (None if oldest is None else float(oldest))


def with_file_stats(store: _Getter, folder: str, stats: tuple[int, float | None]) -> dict[str, object]:
    """The table to save: the old entries (without `folder`), then this one last, cut to the newest ``FILE_STATS_KEPT``."""
    table = store.get(FILE_STATS)
    kept = {key: value for key, value in (table.items() if isinstance(table, dict) else ()) if key != folder}
    kept[folder] = {"bytes": int(stats[0]), "oldest": None if stats[1] is None else float(stats[1])}
    return dict(list(kept.items())[-FILE_STATS_KEPT:])


def read_highlight_range(store: _Getter) -> tuple[str, float, float] | None:
    """``(dataset_folder, min, max)`` or `None` when nothing valid is saved."""
    value = store.get(HIGHLIGHT_RANGE)
    if not isinstance(value, dict):
        return None
    dataset, low, high = value.get("dataset"), value.get("min"), value.get("max")
    if not isinstance(dataset, str) or not _number(low) or not _number(high):
        return None
    return dataset, float(low), float(high)


def read_display_range(store: _Getter) -> tuple[str, bool, float, float] | None:
    """``(dataset_folder, fixed, min, max)`` or `None` when nothing valid is saved."""
    value = store.get(DISPLAY_RANGE)
    if not isinstance(value, dict):
        return None
    dataset, fixed, low, high = value.get("dataset"), value.get("fixed"), value.get("min"), value.get("max")
    if not isinstance(dataset, str) or not isinstance(fixed, bool) or not _number(low) or not _number(high):
        return None
    return dataset, fixed, float(low), float(high)


def migrate_legacy_fields(payload: Mapping[str, object], ui_state: dict[str, object]) -> bool:
    """Copy the retired top-level `AppSettings` fields in `payload` into
    `ui_state` (see the module docstring). Returns whether anything was
    migrated. An existing `ui_state` value is never overwritten."""
    changed = False
    for ui_key in ALL_KEYS:
        if ui_key.legacy is None or ui_key.legacy not in payload or ui_key.key in ui_state:
            continue
        value = payload[ui_key.legacy]
        if value is not None and ui_key.valid(value):
            ui_state[ui_key.key] = float(value) if ui_key.kind is float and isinstance(value, int) else value
            changed = True

    if IMAGE_VIEW_RANGE not in ui_state:
        parts = _numbers(
            [payload.get(name) for name in ("image_view_x_min", "image_view_x_max", "image_view_y_min", "image_view_y_max")],
            4,
        )
        if parts is not None:
            ui_state[IMAGE_VIEW_RANGE] = [[parts[0], parts[1]], [parts[2], parts[3]]]
            changed = True

    if HIGHLIGHT_RANGE not in ui_state:
        low, high = payload.get("highlight_range_min"), payload.get("highlight_range_max")
        dataset = payload.get("highlight_range_dataset")
        if _number(low) and _number(high) and isinstance(dataset, str):
            ui_state[HIGHLIGHT_RANGE] = {"dataset": dataset, "min": float(low), "max": float(high)}
            changed = True
    return changed
