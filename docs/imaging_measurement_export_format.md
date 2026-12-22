# Imaging Measurement Export/Backup Format

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

> **Historical (checked 2026-11-25).** This describes `measurement_backup.h5`, written by the original app's
> analysis engine. That engine, its writer (`ImagingMeasurementExportWriter`, `storage/measurement_export_schema7.py`)
> and `analysis/store.py` were removed in the 2026-10-29 cut-over (`old_generation_cutover_plan_2026-10-29.md`);
> the current app stores analysis in `sessions/<id>/analysis/scan.h5` (`analysis/scan_store.py`). Nothing in
> `src/` writes this format, and no importer for it will be built (`CLAUDE.md`, "What NOT to do"). Kept so an old
> file can still be understood. File names below are the original app's.

**Status (2026-09-10): Phase A implemented - schema major 7 is real, alongside 6.7, both
supported by the same dual-mode writer.** A new backup file now always starts life as schema 7
(fixed-size, pre-allocated `/rois/<roi_id>/...` layout - combined with the resize-cost fix from
`measurement_backup_performance_and_crash_recovery.md`'s "Recommended real fix" section); an
existing file, whatever its schema version, keeps using whatever it already is - no migration, no
upgrade-in-place. See `storage/measurement_export_schema7.py` for the implementation and
`ImagingMeasurementExportWriter._schema_major` for the dispatch. The layout below differs slightly
from what actually shipped (no separate `absorbance`/`formula_values` array, no `cube_index`
column, no flat "active method" columns alongside per-method subgroups - see that module's own
docstring for the up-to-date shape and why each simplification was made); kept here for the
original design reasoning, not as a byte-exact reference. Phase B (sLSPR acq migration) remains
unstarted and out of scope, exactly as originally planned.

`storage/measurement_export.py`'s `ImagingMeasurementExportWriter` is real, tested code wired into
the GUI (`gui/dataset_controller.py`, `gui/analysis_controller.py`). Its schema-6 half writes bulk data under
`/processed/absorbance_spectra/<roi_id>/` and `/processed/sensorgram/<roi_id>/`, appended
incrementally and safe to reopen across sessions (see
`apps/LSPRi/eva/docs/analysis_pipeline_redesign.md` \S1/\S2a for the append-mode and
dedup-key-recovery fix), with `/rois/<roi_id>/` as a secondary soft-link index for roi-centric
browsing - not, as this doc originally proposed, `/rois/<roi_id>/spectra/...` as the primary
storage location. That reshuffle (and the sLSPR-acq unification/migration in Phase B below)
remains an unimplemented proposal. It extends the shared `lspr_measurement` HDF5 format
(`docs/schemas/hdf_measurement_format.md`, `docs/schemas/hdf_standard.md` in the umbrella repo)
rather than inventing a parallel one.

As of schema 6.7, `/processed/absorbance_spectra/<roi_id>/` also has an optional
`reduced_values/<reduction_method>/{sample_mean, reference_mean}` subgroup per Reduction method
actually computed for that ROI (mean/median/trimmed_mean/plane_fit - see `processing/roi_math.py`'s
`reduce_sample_and_reference_all_methods`), alongside the original flat `sample_mean`/
`reference_mean`/`absorbance` columns (unchanged). This lets any reduction method - and, since
Formula is always cheaply derivable from a (sample, reference) pair (see `processing/analysis.py`'s
`formula_value`), any formula too - be recovered for an already-saved cube without re-reading
pixels, the disk-side counterpart of the in-memory write-through cache added the same round (see
`gui/analysis_worker_mixin.py`'s `_write_through_reduced_values_by_method`). Full detail, including
the `reduced_values_start_row` backfill-boundary attr and the reproducibility catalog
(`reduction_method_definitions`/`formula_key_definitions` JSON attrs), lives in the 6.7 changelog
entry in `packages/lspr_io/src/lspr_io/schema.py` (umbrella repo) - not duplicated here since this
doc otherwise stays at the "why/decision" level, not a column-by-column reference.

**Update (2026-09-09): every selected ROI now gets its own `/processed/sensorgram/<roi_id>/`
row, not only the interactively-combined selection.** Previously, `/processed/sensorgram/<roi_id>/`
was only ever populated under whichever key the *currently selected* group of ROIs backed up as -
a real `roi_id` for a single-ROI selection, or a synthetic `combined_<id>_<id>...` key for a
multi-ROI one (`_sensorgram_backup_roi_key`). Selecting a different combination afterward (e.g. one
ROI out of a 160-ROI group that was analyzed together) had no row to read - the point of this
change. `_sensorgram_metric_task` (`gui/analysis_tasks.py`) now also fits each selected ROI's own
metric from its own spectrum (`per_roi_metric_values` on `SensorgramPointResult`), and
`AnalysisWorkerMixin._backup_per_roi_sensorgram_points` (`gui/analysis_worker_mixin.py`) backs each
one up under its real `roi_id`, in addition to - never instead of - the existing combined-selection
row. No schema change: `/processed/sensorgram/<roi_id>/` already accepted any `roi_id` string; this
only writes to more of them per cube.

`/processed/absorbance_spectra/<roi_id>/reduced_values/<method>/` completeness during a bulk sweep
was *also* tried the same way (every ROI gets `mean`/`median`/`trimmed_mean` regardless of which
Reduction method is active) and then **reverted** after real-world use showed it added too much
time to a bulk sweep - during a bulk sweep, only the active Reduction method's row is real, same as
before this whole change; see `bulk_analysis_performance_investigation.md`'s Follow-up #13/#14 for
the measured cost and why. A `reduce_trimmed_mean` speed fix found while measuring that (unrelated
~24x `scipy.stats.trim_mean` overhead bug, not specific to this feature) was kept regardless.

## Goal

LSPRi eva needs a way to export/backup its per-ROI spectra and sensorgram traces (no images -
those stay TIFF/OME-Zarr, unaffected by this doc). The natural home is the same HDF5 format
`sLSPR` acquisition already uses for this kind of numeric time-series data, generalized to
support more than one measurement region per file.

## Why HDF5, not JSON, for this part

ROI *geometry* (`roi_table.json`, `AreaRoi`) correctly stays JSON - full fidelity, easy to
version, handles freeform masks. That decision in `format_versioning.md` is unaffected by this
doc.

Spectra and sensorgram data are different: they're numeric arrays that grow one row at a time
as analysis/acquisition proceeds. JSON has no way to extend an array in a file without rewriting
the whole file; HDF5 datasets can be created resizable and extended in place. That's what already
lets sLSPR acq append data live without a full rewrite on every sample, and it's what makes an
HDF5 file usable as an incremental, crash-safe backup during a long analysis run (partial file
stays valid if the app dies mid-run) - JSON can't give us that property.

## Decision: unify, don't fork

Rather than a sibling schema for imaging, extend `lspr_measurement` itself:

- `schema_name` stays `lspr_measurement` (unchanged - both apps' readers already key off this)
- `schema_major` bumps `6 -> 7` to signal the breaking layout change described below
- the new major version adds one grouping concept - a **`roi_id`** - that both apps use:
  - sLSPR acq: exactly one fixed `roi_id` (e.g. `"probe"`) - single fiber-probe measurement,
    unchanged data underneath, just one more level of nesting
  - LSPRi eva: one `roi_id` per sample/reference pair, using the same `pair_id` already used in
    `roi_table.json`, so the two files join without any translation table

This keeps one format, one set of reader/writer helpers in `packages/lspr_io`, one schema doc -
not two formats that drift apart over time.

`roi_id` naming call: chosen to match the vocabulary already established in
`roi_implementation_direction.md`/`roi_system_roadmap.md` (sROI/rROI/pair) rather than inventing
a new term like `channel_id`. Easy to rename before anything is implemented if it reads oddly for
the single-channel acq case - flag it if so.

## Proposed layout (schema major 7)

```
/manifest                             - same identity attrs as today (schema_name,
                                         schema_version, app_name, app_version,
                                         created_at_utc, started_at_utc, created_by...)
/axes/wavelengths_nm                  - one shared array for the whole file

/rois/<roi_id>/meta                   - name, color, geometry_type, compact numeric params
                                         (radius/offsets etc.) - a thin mirror for
                                         self-description only. Not the source of truth:
                                         LSPRi eva's roi_table.json (incl. any freeform mask)
                                         stays canonical; sLSPR acq has no separate geometry
                                         source, so this is just descriptive there.
/rois/<roi_id>/spectra/sample         - resizable 2-D (time x wavelength), raw
/rois/<roi_id>/spectra/reference      - resizable 2-D (time x wavelength), raw
/rois/<roi_id>/spectra/dark           - resizable 2-D (time x wavelength), raw
                                         (sLSPR acq only today; optional for LSPRi eva)
/rois/<roi_id>/processed/metrics      - resizable 1-D-per-column table: acquired_at_unix_ms,
                                         metric_name, metric_value, ... (the sensorgram)
```

This mirrors sLSPR acq's existing raw-vs-processed split (`/data/spectra` vs
`/processed/metrics` today) - just nested one level deeper under `/rois/<roi_id>/`.

## Write cadence

Datasets are created resizable/chunked and extended by one row per completed
frame/time-point, per `hdf_standard.md`'s existing "append raw series instead of rewriting
files" rule. For LSPRi eva this means: during a multi-ROI analysis run, each ROI's spectra and
metric datasets grow as each frame is processed, so the file is a live, crash-safe backup rather
than something only written at the end.

## Compatibility / migration

- readers accept `schema_major == 7` (new indexed layout) directly
- readers accept `schema_major == 6` (old flat `/data/spectra`, `/processed/metrics` layout,
  no `roi_id` concept) via a compatibility shim in `packages/lspr_io` that presents the old
  layout as a single implicit `roi_id` - this is required so existing lab data and any
  not-yet-migrated sLSPR acq files keep loading
- readers reject `schema_major > 7` (future incompatible), per the existing compatibility policy

## Phasing (deliberately split)

**Phase A (this proposal's actual scope): LSPRi eva only.**
LSPRi eva starts writing/reading schema major 7 natively. No existing files to migrate - this
is a new capability for this app, not a change to a live data path anyone depends on today.

**Phase B (separate, later, explicitly scoped task - not bundled into Phase A):**
Migrate sLSPR acq's writer and sLSPR eva's reader to major 7. This is a bigger, higher-stakes
change because:

- it touches the *live acquisition* app's file-writing path, not just an evaluation/export path
- it needs a real migration plan for the existing body of major-6 lab measurement files (per
  `CLAUDE.md`'s "raw data is sacred" rule - old files must remain readable, not just importable
  via a lossy converter)
- it spans two more submodules (`apps/sLSPR/acq`, `apps/sLSPR/eva`) with their own release/version
  history

Phase B should get its own sign-off and its own plan when it's actually taken on, rather than
being assumed as part of shipping Phase A.

## Open questions to confirm before implementation

- **`metric_name`/`metric_value` in `/rois/<roi_id>/processed/metrics`**: fixed enum (e.g.
  `peak_position`, `centroid`, `fwhm`, `absorbance_at_wavelength`) or open-ended string key? Fixed
  is safer for downstream readers; open-ended is more flexible if new metrics get added often.
- **Dark/reference correction for LSPRi eva's sample/reference spectra**: does each ROI's
  sample/reference spectrum already have dark subtracted before it's written, or should raw and
  dark-corrected both be stored (as sLSPR acq effectively allows via separate dark spectra +
  `dark_index`)?
- **`roi_id` naming**, as above - confirm `roi_id` reads sensibly for sLSPR acq's single-channel
  case, or whether a more neutral term is preferred.

## Where this document lives

This file is inside the `apps/LSPRi/eva` submodule (its own git repository, not the umbrella
`LSPR-Suite` repo - see `CLAUDE.md`'s Submodule Workflow section). Committing it requires a
commit inside `apps/LSPRi/eva` first, then a submodule-pointer bump commit in the umbrella repo,
same as any other change in this submodule.
