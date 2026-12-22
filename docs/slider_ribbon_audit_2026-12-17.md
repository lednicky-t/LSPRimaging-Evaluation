# Slider ribbon and navigation sliders audit (2026-12-17)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

The first audit of an area outside the ribbon tabs; the maintainer moved it ahead of the plan/step table. The audit itself changed no code.

**Scope.** The bar under the image, top to bottom:

- The slider ribbon and its drawer: `panels/image/slider_ribbon.py`, `frame_tools.py` (Reference, Ignore, Dark), `slider_colors.py`, `range_controls.py`
  (Range menu, `RangeLink`, the slider menu's range entries), `slideshow_ribbon_controls.py` (mode, speed), `slideshow_settings_panel.py`,
  `slideshow_state.py`, and the ROIs / Mask toggles.
- The sliders and the rows under them: `navigation_build.py`, `data_axis_slider.py` (`DataAxisSlider`, `AxisWindow`), `timeline_strip.py`
  (the ROI row), `slider_marks.py`, `slider_skip.py`, `slider_ticks.py`.
- Play: `slideshow.py` (`next_frame` / `previous_frame` / `SlideshowController`).
- The panel's side: `panel.py` `_refresh_navigation_ranges`, `_on_*_slider_changed`, `_on_selection_*_changed`, `_frame_tools_state`,
  `_connect_frame_tools`, `_show_slider_menu`, `_toggle_cube_unit`, the restore in `restore_ui_state`.

**Not covered again:** `mask_rows.py` (Mask tab audit, second pass: menus, drawing, wheel); how Play frames are rendered and painted (`_on_rendered`, held frame,
`play_repaint.py`, `playback_stats.py`, `prefetch.py`: image-panel perf audit 2026-12-16 and the Histogram "update when ready" work).

**Checked and fine:**

- One source of truth: the sliders call only `SelectionModule.set_cube` / `set_wavelength`; their displayed value is set only from the selection signals, with
  signals blocked. The wavelength slider is re-ranged on every cube change, because cubes can have different wavelengths.
- Play's stepping is pure and lazy (`next_frame` stops at the first frame not skipped); back-pressure waits for the shown frame and has a 2 s watchdog; the timer
  runs at a fixed rate from the start of each step; a new or cleared dataset stops Play.
- Range: the sliders' own gestures are clamped to it (`DataAxisSlider._filtered`); Play keeps the current cube in its list when that cube is outside the range, so
  the next step is found from there; programmatic jumps are never refused. A Range is kept when the same dataset is opened again and cleared for another dataset.
- Skip: one rule (`SlideshowController.is_skipped`) for Play and slider scrolling; it lets the slider move freely when every position is skipped.
- Per-step cost: the frame icons refresh only what changed (cached icons); the slider and row pictures are cached and only the handle / cursor is drawn per frame;
  the ROI-state cubes are cached on the ROI revision.
- Saved and restored: slideshow settings (checked on restore), ROI row and "only selected", Mask rows, slider colours, the ribbon rolled up or down.
  The axis zoom is not saved, which is fine.

## Bugs

**B1. The mode button says the wheel follows the mode; no wheel does.** Its tooltip reads "Play and the wheel step through: Cubes ...", and the
`slider_ribbon.py` docstring says "the wheel at a slider's end steps through the same thing". In fact:

| Where the wheel turns | What it steps through |
|---|---|
| Cube slider | cubes (its own axis) |
| λ slider | wavelengths; past an end, always the "Wavelengths" order into the next cube (`MODE_ALL`, `navigation_build.py:215`, "whatever mode Play is set to") |
| ROI row | the ROI row's marks |
| Mask row under the Cube slider | that row's marks and scan pointers |

Nothing calls `SlideshowController.step` with the chosen mode since the Previous / Next buttons were removed (2026-10-18).
Fix: the tooltip says "Play steps through: ..."; correct the ribbon docstring.

**B2. Play does nothing and says nothing when there is nothing to show.** `SlideshowController.play()` returns silently when no frame lies ahead
and the start is the frame shown. Examples: "ROI layout changes" mode with no ROIs; "Mask changes" or "Scan pointers" mode with no marks; the
wavelength shown is outside the λ Range ("Cubes" mode); every frame is ignored with Skip on. The button stays green and nothing happens, which
breaks the rule "an action that is refused says why in the status bar".
Fix: `play()` returns a reason, and the panel writes it to the status bar (e.g. "Play: no ROI layout changes to step through.", "Play: every frame
ahead is skipped or outside the Range.").

**B3. Dark and Ignored have two colours each.** The slider ticks and the dock subtitle word use `SliderColors`: Dark defaults to the theme's purple
(`#a855f7`), and the user can pick any colour. The ribbon icons use fixed colours: Pick dark and Skip dark are gold (`#f59e0b`), and Ignore cube /
wavelength and Skip ignored are always the theme red, even after the user picks another Ignored colour. The `frame_tools.py` docstring claims the
icons match the "Dark" / "Ignored" frame prefix. They do not for Dark, and for Ignored only until a colour is picked. This breaks the rule "a colour
keeps one meaning, from one shared source".
Fix: the active icons take `SliderColors.color(role)` (passed into `FrameToolsState` and the settings panel), so a picked colour reaches them too.

**B4. Each right-click on a slider leaks a menu.** `_show_slider_menu` builds `QMenu(slider)` with a full `FrameToolsWidget` (10 buttons, connected to
the modules) and never deletes it. Every right-click leaves another hidden menu under the slider for the rest of the session. This breaks the menu
rule "a right-click `QMenu(parent)` calls `deleteLater()` after `exec`".
Fix: `menu.deleteLater()` after `exec`.

## Small

**S1. Dead code: `DataAxisSlider.contextMenuEvent`** ("Go to reference"). Both sliders use `CustomContextMenu`, so Qt never calls it: the panel's
menu, which already has Go to reference among the frame icons, opens instead. Fix: remove it.

**S2. A double-click on the Cube title does nothing without timing data.** Its tooltip says "Double-click to switch between cube number and start
time". `_toggle_cube_unit` returns silently when no time is available. Fix: say in the tooltip that start time needs per-image timing, and write
the same in the status bar on a refused double-click.

**S3. Cube numbers where the axis shows times.** In time mode the slider menu offers "Range starts here (cube 12)", and the Range menu's Cube row
lists cube numbers. Fix: the menu entries use `CubeDisplayModule.label_for` ("Range starts here (1:23:45)"). The Range boxes stay as cube numbers,
because typing a time is another feature, and their row title says "Cube #".

**S4. Gestures missing from the shortcut table** (`shortcuts.py`, rule: a new key or gesture is a row there first): the slider keys (arrows, Page
Up / Down, Home / End, which also obey Skip and Range), a double-click on the Cube title (unit), a double-click on empty ribbon space (roll it up),
and a click or drag on the ROI and Mask rows (go to that cube).
Fix: add the rows.

**S5. Stale docstrings:**
- `slideshow.py` and `slider_skip.py` still name the Previous / Next buttons, which were removed on 2026-10-18.
- `slideshow_settings_panel.py` says the pop-out "still shows the current mode" (it does not). Its End sentence is garbled: "Greyed out unless
  the mode is every wavelength, where the end is always the last cube" should say the other modes always end at the last cube.
- `slider_ribbon.py`: see B1.

Fix: rewrite them.

## Decisions needed

**D1. A click or drag on the ROI / Mask rows ignores Skip.** Dragging along the Cube slider passes over ignored cubes. Dragging the same distance
along the ROI row right under it lands on them, because the row calls `setValue` directly. Both stay inside the Range, because the row shares the
slider's axis window.
  (a) Keep: the row is a "go exactly there" control.
  (b) A click on a mark lands exactly; a click or drag on empty row space follows the slider's Skip rule.
  Recommendation: (b), so that the two strips one above the other behave the same.

**D2. In the cube modes, 1x is not real time.** 1x is the average time between two wavelengths (`mean_frame_interval_seconds`), in every mode.
In "Cubes" and the marks modes each step is a whole cube. With 30 wavelengths per cube, 1x then runs about 30 times faster than the experiment
did. The speed tooltip describes this correctly, so it is not a bug.
  (a) Keep.
  (b) In the cube modes, 1x = the average time between two cubes.
  No recommendation: this depends on what you use 1x for.

## Tests to touch with the fixes

`tests/unit/test_lspri_rewrite_slideshow.py` (B2 reason), `tests/integration/test_lspri_rewrite_slider_ribbon.py` (B1 tooltip, B3 colours),
`tests/integration/test_lspri_slider_marks.py`, `tests/unit/test_lspri_shortcuts.py` (S4). No test covers the slider right-click menu or the λ
edge-wheel step yet; B4 adds one for the menu.

## Decisions (maintainer, 2026-12-17)

- D1: **(b)**. A click on a mark lands exactly; a click or drag on empty row space moves like a drag on the slider above it.
- D2: in the cube modes, 1x is **the sum of one cube's wavelength steps**, the experiment's own time, measured the same way as in the Wavelengths
  mode (the pause between cubes is left out in both).
- "Do all": every finding built.

## Built (2026-12-17)

| Item | Change | Where |
|---|---|---|
| B1 | Mode tooltip "Play steps through: ..." (no wheel claim); ribbon docstring says each slider and row wheels through its own axis or marks | `slideshow_ribbon_controls.py`, `slider_ribbon.py` |
| B2 | `SlideshowController.refused(str)`: Play with nothing to show names why (no ROI layout changes / Mask changes / scan pointers; the only frame left; everything skipped or outside the Range); the panel shows it in the status bar | `slideshow.py`, `navigation_build.py` |
| B3 | `FrameToolsState.ignored_color` / `dark_color` from `SliderColors`; the Skip icons get them through `SliderRibbon.set_role_colors`; refreshed on a colour pick, restore and theme change | `frame_tools.py`, `slideshow_settings_panel.py`, `slider_ribbon.py`, `panel.py` |
| B4 | `menu.deleteLater()` after the slider menu closes | `panel.py` `_show_slider_menu` |
| S1 | `DataAxisSlider.contextMenuEvent` and its imports removed; `test_lspri_menu_availability.SliderMenuTest`, which called it directly, removed with it | `data_axis_slider.py` |
| S2 | Cube title tooltip names the timing it needs; a refused unit switch says why in the status bar | `navigation_build.py`, `panel.py` `_toggle_cube_unit` |
| S3 | Slider menu range entries name the cube in the axis unit; Range box row titled "Cube #" | `range_controls.py` |
| S4 | Rows: slider keys, slider right-click menu, Cube-title double-click, ribbon roll-up, row click / drag; the wheel row now says only the λ slider goes on past its end | `shortcuts.py` |
| S5 | Docstrings of `slideshow.py`, `slider_skip.py`, `slideshow_settings_panel.py`, `slider_ribbon.py` | |
| D1 | `TimelineStrip.position_requested` (empty space) next to `index_requested` (a mark or scan pointer); `DataAxisSlider.request_position` filters like a press on the track; wired for the ROI row and both Mask rows | `timeline_strip.py`, `data_axis_slider.py`, `navigation_build.py` |
| D2 | `dataset.model.mean_cube_sweep_seconds` (mean in-cube interval x mean images per cube), `DatasetModule.mean_cube_sweep_seconds` (same one scan and cache as the frame interval); `interval_seconds` uses it in every mode but Wavelengths; speed tooltip says so | `dataset/model.py`, `dataset/module.py`, `slideshow.py`, `slideshow_ribbon_controls.py` |

Tests: `test_lspri_rewrite_slideshow.py` (sweep math, interval per mode, refused reasons), `test_lspri_rewrite_slider_ribbon.py` (menu deleted, unit
message, role colours, mode tooltip), `test_lspri_slider_skip_panel.py` (row empty-space clicks skip; a real click on a mark lands exactly; the
wavelength Mask row), `test_lspri_cube_wavelength_range.py` (menu names the cube in time units).

Not seen by eye yet: the icon colours, the status messages, and the 1x speed in Cubes mode on a dataset with timing.
