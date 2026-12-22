# Scope picker for the scan and the OME-Zarr export (design, 2026-12-04)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Items 4 / 4b of `unfinished_ideas_plan_2026-12-04.md`. **Superseded the same day** by the simpler plan that was built: `range_2026-12-04.md`
(ranges only: no every Nth, no presets, no scan scope). Kept as the record of what was considered.

## Maintainer's decisions (2026-12-04)

- No ROI scope.
- Cubes and wavelengths: a From - To range, linked to the sliders (selecting a box makes the slider jump to its position), with an "All"
  icon next to the boxes.
- Every Nth cube / wavelength, plus presets such as Preview.
- The scope resets to All when the app is reopened (an exception to "every control is remembered").
- "Skip excl." of the Export tab is to be fixed and really skip: excluded entries may simply be bad data points.

## Pop-up

```text
Cubes        From [  1 ]  To [ 314 ]  [all]   every [ 1 ]
Wavelengths  From [ 500 ]  To [ 750 ]  [all]   every [ 1 ]
Presets      [ Full ]  [ Preview ]
60 of 314 cubes, 26 of 26 wavelengths, ignored ones left out
```

One widget, opened from the Update button's right-click menu and from the Export tab; each keeps its own value.

## Facts from the code (read 2026-12-04, not run)

- ROIs: since the same day the scan covers the selected ROIs (all when none is selected) and a changed ROI list keeps the unchanged
  results (`scan_selection_and_carry_2026-12-04.md`).
- The scan already leaves out dark and ignored frames (`FrameRolesModule.is_spectral`).
- A cube scope is already supported by the engine: `ScanTask.start(cubes=...)`, file axes stay those of the whole dataset.
- A wavelength scope is **not**: a cell is one ROI on one cube with all wavelengths (`scan_fingerprint.py`), and a different
  wavelength axis replaces the scan file. Implementing it like a temporary "ignore" would push the full scan into the backup.
- "Skip excl." has no effect: `ExportTab` never passes `excluded_rules` to `export_ome_zarr_dataset`, and nothing creates such rules.
- Ignore marks exist for whole cubes and whole wavelengths only, not for a single image.
- The OME-Zarr export stores its cube numbers and wavelengths (`lspr.spectral_cube_indices`, `wavelengths_nm`), and the loader reads
  them, so a shorter export can keep the original numbers. The loader makes a record for every position: an empty plane in an integer
  export would read as zeros.

## Proposal

1. Scan: cube range and every Nth cube. Numbers inside the scope identical to a full scan (test). A later Update fills the rest.
2. Export: cube and wavelength range / every Nth, as a **shorter dataset** with the original numbers. The dark frame is always kept.
3. "Skip excl.": leave ignored cubes and wavelengths out of the exported axes.
4. Later, separately: wavelength thinning in the scan, as a preview that never writes into `scan.h5`.

## Open

- Does "linked to the sliders" also mean that moving the slider changes the selected box?
- Preview preset values (proposed: every 10th cube, all wavelengths).
- Ignoring a single bad image: needs a new saved mark (session format, additive) and a record in the export so it never reads as zero.
- To check before building: session carry, sliders and plan with missing cube numbers; smoothing and step statistics on thinned cubes.
