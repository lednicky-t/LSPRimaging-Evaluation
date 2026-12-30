# LbL window: empty frame left on screen after the app ended (2026-12-30)

> **Status: open.** Cause traced to one session (12-25 21:20) by the frame's size and place; the Windows-internal step is not observable. Option A built 2026-12-30 (maintainer's choice; unseen in the app); B and C not chosen. All open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## What is seen

An empty frame titled "LbL series - LSPRi Evaluation" stays on the screen after the app has ended: desktop visible through it, clicks pass through, only a Windows log-off removes it (once, 2026-11-29, Win+L did). Seen 2026-11-29, 2026-12-06 and 2026-12-30.

## What was checked (2026-12-30, ghost on screen)

- **No window and no process behind it.** No LSPRi process runs (only the Suite Launcher, since 12-27); enumerating every top-level window of every process (visible and hidden, `EnumWindows`) finds none titled "LbL series". So the frame is a picture kept by the Windows compositor (DWM), not something the app still owns.
- **The app hid the window every time.** Each of the six sessions since the last log-on (12-24 21:08) that opened the LbL window logged `plot_window.hidden` after every `plot_window.shown`, then `app.windows_hidden` and `app.exit` (`panels/window_trace.py`, `launch_wiring.hide_windows_when_quitting`).
- **Monitors:** DISPLAY1 laptop 1920 x 1080 at 125 % (primary); DISPLAY2 4K 4096 x 2160 at 300 %, above it.
- **Which session.** The frame is ~1253 x 950 real pixels on the laptop screen = 1002 x 760 at 125 %. Only the two 12-25 sessions had the LbL window at that size (1002-1003 x 759); later ones used 640 x 470 or maximised 1536 x 840. Its place on the screenshot fits session `lspri-20261225-212005-25604`, where the window was first shown at (443, 74) on the laptop screen.
- **What happened in that session.** After the window appeared the GUI thread froze for 2.1, 5.5, **18.5** (LbL `_draw_line` + Sensorgram legend, 1,996 lines), **10.6**, 3.7, 4.7, 2.6, 2.4, 2.3 and 3.0 s; at the close the window was on the 4K screen at (42, -1843) and its width had become 1003 (rounding from the 125 % -> 300 % change). Opened again there: one 61 s freeze in `LblPlotWindow.redraw`, then 3.9, 10.0, 4.9 s.
- **Since the speed-ups of 12-27 / 12-28** no session froze for 5 s or more with the LbL window open (longest 2.8 s), and it stayed on the laptop screen.

## Cause (by evidence, last step by reasoning)

The window was moved from the 125 % screen to the 300 % screen while the app was not answering Windows for 5-18 s at a time. Windows treats a window that does not answer for 5 s as hung and puts a stand-in ("ghost") window in its place that can still be dragged; when the app answers again the stand-in is swapped back. A stand-in moved across a change of display scale, or a frozen window resized by that change, is where Windows lost track of the old picture. Which of the two it was cannot be seen from outside Windows.

Why only the LbL window: it is the floating window that was taken to the 4K screen, and opening it caused the longest freezes (its `showEvent` redraws at once, and the Sensorgram then works out step numbers for every drawn line). The main window froze too but was not moved across screens. The 11-29 and 12-06 sessions can no longer be checked (logs rotated); 11-29's note says no stall was seen at the LbL open, but window events were not logged then.

## Fix options

- **A. No long freezes** (the real cause): mostly done by the 12-27 / 12-28 work; to keep it, the LbL window could draw its first picture one event later (`QTimer.singleShot(0, self.redraw)` in `showEvent`) so its frame and an empty plot come up before any heavy work.
  **Built (2026-12-30), for both plot windows:** `panels/sensorgram/draw_after_shown.py` `DrawAfterShown` watches the window's Show / Hide / Paint events and, after the first Paint following a Show, runs the drawing one event-loop turn later (0 ms timer; never inside a paint). The windows emit `on_screen` there; `floating_plots._wire_window` connects it to the owner's `update` (new lines -> `set_lines` -> one draw), and the window draws by itself only when nothing did (redraw counter `_draws`). The draw in `showEvent` and the `update()` after `show()` in `toggled` are gone: **an opening drew twice before the window could paint, now once after it.** Not changed: how long a draw takes (checked on the 12-29 session: no stall at the LbL open); `set_lines` on a shown window still draws at once. Tests: `tests/integration/test_lspri_plot_window_draw_after_shown.py`; tests that look at a freshly opened window open it with `tests/_plot_windows.show_drawn`.
- **B. Turn off Windows' stand-in for this app**: `user32.DisableProcessWindowsGhosting()` once at start. A frozen window then just stays where it is until the app answers. Cost: during a freeze the window can't be moved or closed, and Windows does not offer to end the app from it (Task Manager still does). Removes path 1 only.
- **C. Nothing in code**; clear a ghost with Win+Ctrl+Shift+B (restarts the graphics driver; DWM redraws everything) instead of logging off. Untested here.
