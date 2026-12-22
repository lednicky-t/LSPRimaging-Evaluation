# Help, tooltips and icons audit (2026-11-30)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Static scan only (AST, no GUI started). Script idea: for each `QPushButton / QToolButton / QCheckBox / QComboBox / spin box / line edit / slider` assigned to a name, is there a
`name.setToolTip(...)` in the same file? A hit list is a *lead*, not a verdict: tips set in a loop or through a helper (`DECIMALS_TIP` in `guide_controls.py:240`) look missing.

## Findings

- **LSPRi Evaluation tooltips are in good shape.** About 270 interactive widgets built by plain assignment, ~40 flagged, the 10 icon-only ones checked by hand: all are false
  positives (tip set by a helper or loop). 213 literal tips, median 91 characters; 13 under 25 characters, 12 not ending in a full stop (cosmetic).
- **Menu icons in LSPRi Evaluation are done** (`panels/menu_icons.py`, `docs/menu_icons_2026-11-19.md`).
- **The dock header's "?" help button exists but is never fed.** `panels/dock_container.py:302` takes `help_text`, shows a bare `QMessageBox`; none of the six `PanelContainer(...)`
  calls in `app_rewrite.py` (1858-1868, 2122) passes it. Dead feature, and the obvious home for "what is this panel and where is X".
- **Help menu = Keyboard shortcuts (F1), Log Console, Open Log Folder, About.** No "how do I start", no workflow description, no per-tab explanation. The 200+ files in `docs/` are
  developer records, not user guides. No tutorial or first-run hint anywhere in the suite.
- **sLSPR Acquisition** has a much richer help system (`gui/panel_help.py` `make_help_button(tooltip, title, body, theme_mode)`, Help -> Quick help, Diagnostics legend) but
  **its menus have no icons at all** (`gui/chrome.py`, 0 icon calls) and real gaps in tips: `main_window.py:1221` "Elec. dark correction", `:1223` "Nonlinearity correction"
  (science-relevant), `:1404` / `:1407` Auto spectrum / Auto metric, `:938` / `:1562` the two axis-mode tool buttons, `experiment_control_window.py:462` step switch mode,
  `main_window_import_dialog.py:309-351` and `main_window_new_session.py:56-60` checkboxes, and ~24 buttons of `device_console_dialog.py` (text-labelled, some tipped elsewhere).
- Suite Launcher: 9 of 15 buttons untipped (`app.py` Backup, Reset, Backup all, Reset all, Open backups folder, Check for Updates, Console, Settings, About), all text-labelled.
- LSPRi Acquisition: scaffold only, nothing to audit yet.

## Built 2026-11-30 (LSPRi Evaluation only; uncommitted, unseen by eye)

- `panels/help_content.py`: all help words in one plain file (`PANEL_HELP` per dock, `GETTING_STARTED` twelve steps, in the order the maintainer gave: open, check data, prepare + export to OME-Zarr, mask, ROIs, chromatic correction, background, scan, spectra, sensorgram, export, orientation). `[[shortcut.id]]` in a text is replaced by the real keys
  from `shortcuts.py`; an unknown id stays visible and is logged. Tests: `tests/unit/test_lspri_help_content.py`.
- The dock "?" button (`PanelContainer(help_text=...)`, `app_rewrite._build_dock_layout`): Image, Histogram, ROI / Groups, Spectra, Sensorgram. It now opens a **non-modal** rich-text
  box (`dock_container._show_help`), one per dock, instead of a modal `QMessageBox.information`.
- Help -> Getting started (`panels/getting_started_dialog.py`, book icon via `menu_icons.ICONS["getting_started"]`), first Help entry, no key of its own.
- `panels/help_menu.py`: the Keyboard shortcuts wiring moved here from `app_rewrite.py` (it was at its 2,560-line budget); budget lowered to 2,545 / 48. Tests:
  `tests/integration/test_lspri_getting_started.py`; `test_lspri_shortcuts_dialog.py` updated (Getting started is now the first Help entry).
- Quirk found: a dock whose title bar is replaced (ROI / Groups) keeps the old, hidden title bar as a child until Qt deletes it, so `dock.findChildren` finds two "?" buttons.

## Open

- **The wording needs the maintainer's read** (science and workflow claims were taken from tooltips, docstrings and `docs/`, not tested by hand).
- Not built: a first-run prompt, a guided tour, the Image panel's per-tab (i) texts are unchanged, acq-app and launcher gaps (see Findings).
