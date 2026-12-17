"""Parts of the app's wiring that `app_rewrite.build_main_window` calls, each in a module of its own (2026-12-17).

`app_rewrite.py` creates the modules and panels and calls these in order; a module here wires one concern of the main window: the
session (capture, restore, autosave, switch), the dock layout, the Preferences dialog, the Theme menu. Layer: directly below
`app_rewrite` and above everything else (`.importlinter`), so these may use the panels, `gui`, `perf_setup` and the launch helpers.
Why: `docs/app_rewrite_audit_2026-12-17.md`.
"""
