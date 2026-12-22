# Ignoring a ROI (2026-12-19; built, uncommitted, unseen by eye)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Maintainer's request: mark a ROI as **ignored**, like an ignored cube or wavelength. It goes grey, is left out of every calculation and display of numbers
(Spectra, Sensorgram, step table, groups, signal map, S_bulk, exports of numbers), its geometry stays in the image panel, it is greyed in the ROI / Groups
table, and it is toggled from the context menu of the image and of the table.

**Why it also helps the 2026-12-19 problem.** Deleting a bad ROI renumbers every ROI after it, and the scan file keeps the old numbers until Update
(`docs/` note in memory: ROI 1041 showed another ROI's numbers). An ignored ROI keeps its number and its row, so nothing shifts. Delete stays available.

Engineering priorities served: 1 correctness (no ROI's numbers can be mistaken for another's, nobody's numbers change by accident), 2 data integrity
(nothing deleted, fully reversible), 3 maintainability (one gate, like `sample_ids`).

## What exists to build on

- Ignored cubes / wavelengths: `FrameRolesModule` (`selection/frame_roles_module.py`), saved in the session (`frame_roles_state.py`), undoable, menu entries
  "Ignore cube" / "Stop ignoring cube" (`panels/image/frame_tools.py`), tool tip wording "leave it out of fits and analysis (the data is kept)".
- **One gate for "which ROIs feed a calculation": `RoiToolbox.sample_ids(ids)`** (rule in `.claude/rules/lspri-scan.md`): it already removes reference ROIs and
  has 11 callers (Spectra, Sensorgram, step table, groups, signal map, S_bulk). An ignored ROI is filtered there too.
- ROI save format: optional keys, absent = default (`role`, `reference_roi_ids` came this way in session 1.11). `ignored` would be the same: absent = not
  ignored, so old sessions load unchanged. `SESSION_SCHEMA_VERSION` 1.23 -> 1.24 (an older build refuses a newer session and does not save over it).
- Image panel: `RoiOverlay.draw(color_override=...)` already draws chosen colours per ROI (signal map); a grey for ignored ROIs fits there.

## The one scientific question: does the scan still use an ignored ROI?

The default reference exclusion is `exclude_all_sample_rois`: a reference ring never counts a pixel inside **any** ROI's sample aperture
(`analysis/frame_reduce.py`). Taking a ROI out of the scan would give its pixels back to its neighbours' rings, so **neighbours' stored numbers would change**
(their cell hashes go stale, a rescan follows).

- **A (recommended): ignoring is display / calculation level only.** The ROI stays in the scan plan and keeps excluding its pixels; it is simply not offered
  to any calculation or display. The `ignored` flag is **not** part of the cell hash: no stale marks, no rescan, instant and reversible, and no other ROI's
  number can change. Cost: the scan still reads the ROI (negligible next to the file).
- B: ignored ROIs are left out of the scan. Faster scans, but toggling changes neighbours' numbers (stale + rescan) and the toggle is no longer instant.

## Behaviour (with A)

| Place | Ignored ROI |
|---|---|
| Image panel | geometry stays, drawn grey (outline and label), still selectable (so it can be un-ignored) |
| ROI / Groups table | row greyed (text and dot), a small "ignored" mark in the Type column; still sortable and selectable |
| Context menus (image, table) | "Ignore ROI" / "Stop ignoring ROI" for the selection, same icon in both (`panels/menu_icons.py`), one undo step |
| Spectra | selecting it draws nothing and says so on the plot ("ROI 1041: ignored"), via the note added on 2026-12-19 |
| Sensorgram, step table, signal map, S_bulk, LbL | left out (through `sample_ids`) |
| Groups | an ignored member is left out of the group's mean and SD ("average the per-ROI values" over the others), its group membership stays |
| Number exports | ignored ROIs left out; the ROI geometry export keeps them with an `ignored` column |
| Scan, Update, staleness | unchanged (flag not in the hash) |
| Session | `"ignored": true` on the ROI entry, saved and restored; undo / redo through the toolbox |

## Decisions needed

1. Scan behaviour: A (above) or B.
2. Can a **reference** ROI be ignored? Proposed first version: only sample ROIs (menu offers the entry for samples; a mixed selection ignores its samples
   only). Ignoring a reference would change its linked samples' pooled reference, which is a second scientific change.
3. Defaults I would take unless vetoed: ignored members leave group statistics; number exports leave them out; the ROI table keeps them visible.

## Work list (after the decisions)

`AreaRoi.ignored` + `RoiToolbox.set_ignored(ids, on)` (undoable, signal) + `sample_ids` filter; session read / write + schema 1.24 + `docs/schemas` /
`format_versioning.md` entry; image overlay grey; table row grey + Type mark; the two menu entries; Spectra note; group aggregation; tests (unit: gate, session
round trip incl. old file; scan hash unchanged by the flag; integration: menus, table, overlay). Not planned now: "ignore every ROI with no valid pixels"
as a one-click helper (useful with masked edge ROIs like the 2026-12-19 ones); say if you want it.

## Built (2026-12-19) - where things are

Decisions taken: A (an ignored ROI stays in the scan, still excluded from neighbours' reference rings; the flag is not in the cell hash), samples only, ignored
members leave group statistics, number exports leave them out, the table keeps them visible.

- Flag and command: `AreaRoi.ignored` (`domain/roi_model.py`); `RoiToolbox.set_roi_ignored` (one undo step, cosmetic signal with reason `"ignored"`);
  `sample_ids` drops ignored ROIs. Pure rules (which ROIs a command changes, menu texts, group filter, `effectively_ignored`) are in `roi/ignoring.py`.
- A reference ROI is never shown or counted as ignored (`effectively_ignored`); a flag it carried from before it was made a reference stays on it and holds
  again if it becomes a sample again.
- Session 1.24: `"ignored": true` on a ROI entry, absent = not ignored (`storage/session.py`, `format_versioning.md`).
- Looks: grey `IGNORED_COLOR_HEX` (`roi/color_rule.py`) in the image overlay and the table dot; table row text dimmed, step cells blank, tooltip of the first
  column starts "Ignored: ...". (No extra pictogram in the Type column: the greyed row and the tooltip say it.)
- Menus: Image panel (`panels/image/roi_context_menu.py`, `interaction.py`), ROI row and group header of the table (`panels/roi_table/ignore_menu.py`, group
  header words it "Ignore 12 members"). Entry only while it would change something.
- Calculations: Spectra (note on the plot when every selected ROI is ignored), Sensorgram (ROI list through `sample_ids`, group members filtered), step table
  and data checks (invalidate on `"ignored"`, groups filtered, data checks cover only non-ignored ROIs), signal map (through `sample_ids`).
- Not changed on purpose: the OME-Zarr export's ROI boxes (`export_roi_layout.py`) still hold every ROI; copy / paste does not copy the flag (a pasted ROI is
  not ignored); the ROI-table column plot still lists ignored rows.
- Open: a one-click "ignore every ROI with no valid pixels" helper; a Type-column mark.
