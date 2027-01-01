# Unfinished ideas: the work list after 0.5.0 (2026-12-04)

> **Status: open.** The work list: every open item of the app, with its status.

Source: `audit_before_testing_2026-12-04.md` section D and the maintainer's decisions of 2026-12-04. Worked through one by one, in the
order the maintainer picks. Update the status column when an item moves; keep the record of each item in its own doc and link it here.

| # | Item | Status | Notes |
|---|------|--------|-------|
| 1 | Results export (numbers out of the app as a file) | open | today only plot export (`lspri_plot_export` 0.1, provisional) |
| 2 | Method comparison in the app (which fit method / metric is best on this data) | open | decided 2026-12-04: the method-dependent shift is accepted; the app shows the user an overview |
| 4 | Scope for a scan (cube range / ROI subset) and naming of the scan buttons | buttons **done** 2026-12-04; scope **later** | see below |
| 4b | One scope picker shared by the scan and the OME-Zarr export (cubes, wavelengths; no ROIs) | **Done** as the Range: sliders, Play, export; scan follows the cube range on request | `range_2026-12-04.md` |
| 5 | Command line | open | |
| 6 | Motion following (ROIs follow a moving image) | **done** 2026-12-06 | built as the optional position correction (Corrections tab; session schema 1.22; Estimate effect; Correction grid; eva d906e08 -> 8f5179a); `position_correction_plan_2026-12-05.md`, `corrections_unification_plan_2026-12-06.md` |
| 10 | HDF5 citation stamp | open | waits on the licensing / schema-bump decision |
| 11 | Crash notes (PyQt6-sip on close, exit code 1, closed-plot GC abort) | open | stability before testers |
| 12 | Leftover constants in `format_versions.py` | **done** 2026-12-04 | the original app's three format versions and `version.SCHEMA_VERSION` removed (nothing read them); only `ACQUISITION_METADATA_VERSION` is left; no saved file changes |
| 13 | Feature map on any sample: clean model from Spots (auto, today) / Stripes (auto) / Sample ROIs; then other spot-only features (2026-12-18) | design written, awaiting Q1-Q3 | trigger: scratches on striped samples can't be found; `feature_map_sample_models_design_2026-12-18.md` (build order, check plan on the bulk striped dataset) |
| 14 | Chromatic correction over the whole run: per-cube fits at probe cubes, interpolated over cube time (2026-12-18) | open, design not written | today one fit on the reference cube is applied to every cube; the stability check (`chromatic_stability_check_2026-12-01.md`) fits 5 probe cubes but only reports. Idea: when "not stable", keep those per-cube fits and interpolate coefficients across cubes (as across wavelength), stored as per-cube runs in `model_table.py`; open: step changes (liquid exchange) need extra cubes around the jump. Needs `SCAN_ALGORITHM_VERSION` bump + before/after on real data; first measure the stability check on real data (threshold 0.3 px, timing) |
| 15 | Spectra / Sensorgram messages reach the user (hidden status label swallows errors, 2026-12-19) | open, design below, nothing built | found in the outdated-UI-text audit; see "Item 15" |
| 16 | One shared catalogue of table quantities (ROI table columns = Signal map Show = plot values), option B (2026-12-19) | **planned**, decided "stay on A now, B later"; nothing built | search the code for `TODO(item 16, quantity catalogue)`; analysis in `signal_map_and_table_pool_2026-12-19.md` |
| 17 | LbL fit: exponential saturation fit per ROI, as ROI-table columns and Signal map Show (2026-12-22) | open, design below, awaiting Q1-Q4, nothing built | today the LbL series has only accumulated / per-cycle shifts, no fit and no table column; see "Item 17" |
| 18 | Smaller scan files: float32 mean / std + shuffle + gzip 1 + persisted free space, ~31 % of the size (2026-12-23) | **built** 2026-12-24 (schema 1.2, old files converted once; C and D not built, maintainer's choice); unseen in the app | `scan_file_compression_2026-12-23.md` (real-data sizes, float32 before / after); readers need HDF5 >= 1.10 (MATLAB R2021b or later), accepted |
| 19 | Performance campaign: the app should not feel sluggish (2026-12-27) | 5 fixes **pushed** 2026-12-27, unseen in the app; candidates and decisions open | see "Item 19" |
| S1 | Dark-current subtraction | design first | scientific discussion of exposure-time scaling; questions in `dark_frame_wavelength_zero_policy.md` |
| S2 | End-to-end accuracy test | later | bulk-sensitivity run, first 60 cubes (baseline step, then signal step) |

Done, removed from the list on 2026-12-04: pump-plan overlay; faster Gaussian-fit sensorgram.

Removed from the list by the maintainer on 2026-12-04 (numbers of the other items are kept):

- 3, editable step manager. Steps are already edited on the Sensorgram's plan bar and RIs in the Dataset Manager. What was left of the
  idea: an RI per step and flow channel (not needed: all ROIs see the same solutions), a step table in the Dataset Manager (skipped),
  a solution list across experiments (probably skipped).
- 7, edge-based centring / Find* seed refinement.
- 8, ROI table rows for rectangle / polygon / freehand ROIs.
- 9, Zarr chunk planner phases 2-4: checked against the code and found essentially built (Find best and grid position; Auto rotate and
  Auto crop as separate buttons instead of one Auto adjust; Session carry, `session_carry_export_2026-10-22.md`). Known limit left:
  the ROI read boxes ignore per-cube ROI moves, which matters only for the lossy grid position (from reading the code, not tested).

## Item 4: scan buttons and scope

What there was (Analysis tab, until 2026-12-04): **Scan** (every cube again), **Fast scan** (only cubes holding a stale cell,
`scan_fingerprint`; a cube with few stale ROIs computed for those alone, `CubeJob.roi_subset`; same numbers), and **Mode** Normal /
Performance (only whether the worker processes stay alive between scans, `scan_pool.py`; no effect on what is scanned or on any number).
Measured gain of Performance after a 1 px ROI nudge: 63 cubes 5.8 -> 1.1 s, 314 cubes 12.1 -> 7.8 s
(`roi_nudge_partial_scan_proposal_2026-10-26.md` section 11); about 150 MB per idle worker.

Decided and built 2026-12-04 (maintainer):

- **One button** (`panels/image/analysis_tab.py`). Click = **Update** (only what is out of date). Face: refresh icon, amber "Update" while
  cubes are out of date or it is not known, dim "Up to date" when every stored cell is current (`ScanResultsModule.stale_cubes`), red Stop while
  running. Right-click menu: Update, **Complete scan** (every cube; for raw files replaced under the same names, which the file-name-based
  check cannot see). Icons: `refresh` (= "calculate what is missing" across the app), `stack-3` (= "all of them").
- **Normal mode retired**: the app always keeps the warm pool (`main()` sets it; test windows stay Normal so the suite starts no workers). New:
  idle close after 10 min without a scan (`scan_task.IDLE_CLOSE_SECONDS`, `WarmPool.release`), woken when something becomes out of date
  (`ScanTask.wake_pool`) or by the next scan. The saved `analysis/mode` value is ignored.
- **Scope skipped for now**: to be built later as one scope picker for the scan *and* the OME-Zarr export (item 4b).

## Item 15: Spectra / Sensorgram messages that nobody can see (2026-12-19)

**Problem.** Both panels keep a `_status` label that has been hidden since 2026-10-23 (maintainer), but they still write their messages into it
(`panels/spectra/panel.py`, `panels/sensorgram/panel.py`). The user never sees: "The spectra / sensorgram could not be computed: ..." (the plot just
stays empty or old; only the log says why), `scan.message()` (the scan file cannot be read), "Select one or more ROIs...", "Only reference ROIs are
selected...", "Cancelled...", and in Spectra the "ROIs lack some wavelengths (no valid pixel)" and per-spectrum notes. The ignored-ROI case was patched
on 2026-12-19 with a note on the Spectra plot (`SpectraPlot.set_note`); the rest were not. Priority served: 1 (a failure must not be silent; root
rule "never hide errors").

**Design (not built).**
- One shared plot note, `panels/plot_note.py`: the grey top-left label now inline in `SpectraPlot` (`_note`, `set_note`, `_place_note`, `resizeEvent`), moved
  out so `SensorgramPlot` (no note today) uses the same code. Cleared by `clear()`.
- Per panel one method `_say(text, *, problem=False)`: empty-state and scan-file texts go on the plot note; a problem (a failed computation) also goes to
  the status bar through a new `status_message = pyqtSignal(str)` on the panel, connected in `app_rewrite.py` next to `roi_table_panel.status_message`
  (15 s, like the RI notice; the file has room under its size budget, 1,618 of 1,645 lines).
- Remove the hidden `_status` label itself (long-run fix: no second place to write to). The Spectra "Cube N: k ROIs - OUT OF DATE ..." line goes too:
  out-of-date is already shown by dimmed curves and the amber Update button. Keep the missing-wavelength line and per-spectrum notes on the plot note.
- "Fitting ROI x of y..." in Sensorgram is already the task indicator's progress text; drop the duplicate.
- Tests to update (they read `panel._status.text()`): `test_lspri_spectra_panel.py` lines 136-162, 858-924; `test_lspri_sensorgram_panel.py` lines 150-172,
  861-904 (read the note / a `message()` accessor instead). Add: a failed computation reaches `status_message` and the note.
- Check the other hidden or retired widgets for the same pattern while in there (an AST scan of string literals found none besides these two).

**Open question for the maintainer:** is the Cancel message ("Change a setting or the selection to compute again") worth a note on an empty plot, or
is the task indicator's "cancelled" enough?

## Item 17: LbL fit, per-ROI numbers for the table and the Signal map (2026-12-22)

**Today.** `analysis/lbl_series.py` gives per line and cycle the accumulated shift (mean_k - mean_0) and the shift per cycle, with SEMs; the LbL
plot (`panels/sensorgram/lbl_plot.py`) and its CSV are the only outputs. No fit, no ROI-table column, so nothing for the Signal map
(`lbl_series_2026-11-22.md`, "Not built").

**Standard model** (Jung/Campbell 1998 for SPR; Haes/Van Duyne 2004 and the Rubinstein group, e.g. Kedem et al., for LSPR with PAH/PSS):
`Δλ(d) = m·Δn·[1 − exp(−2d / l_d)]`, the shift follows the near-field intensity (hence the 2; some papers leave it out, so a reported l_d
names its convention). In cycles N with t = thickness per bilayer: `Δλ(N) = A·[1 − exp(−N / N_d)]`, `N_d = l_d / (2t)`.

**Usual practice.** Weighted nonlinear least squares per ROI (weights 1/SEM²); average fitted per-ROI values, never fit an averaged curve
(LSPRi invariant). The first 2-3 bilayers are often excluded (precursor layers form poorly); then the curve does not start at zero and needs a
free offset, `Δλ = B + A·[1 − exp(−N / N_d)]`. t is never fitted: typed in (ellipsometry / QCM); PAH/PSS literature gives ~2-4 nm per bilayer
depending on salt and pH, so l_d in nm is only as good as t.

**Candidate quantities.**

| Quantity | Unit | Robustness | Note |
|---|---|---|---|
| S₀ = A / N_d, initial shift per bilayer | nm/bilayer | best | surface counterpart of S_bulk; defined even before saturation; proposed Signal map default |
| A, saturation shift | nm | weak unless saturated | |
| N_d (l_d in nm if t given) | bilayers / nm | weak unless saturated | spatially interesting (particle size / shape); expect a noisy map |
| Total shift at the last cycle | nm | no fit | a baseline vs last-step comparison, as a cross-check |

Trap: when the series stops well before saturation (N_max ≲ N_d), A and N_d are strongly correlated and badly defined, while S₀ stays stable.
Every fitted value carries its own uncertainty; a failed or ill-defined fit is **marked, not dropped** (a fit-status column; grey map cell with
the reason in the hover).

**Proposed route (not built).** Same as S_bulk: an "LbL fit" ROI-table column group (S₀, A, N_d, ±SD), read by the Signal map (fits the item 16
catalogue later). Fit off the GUI thread (a process for many ROIs, LSPRi invariant); fit options in the session (additive schema bump); the LbL
plot draws the fitted curve over the points. Tests: extend `tests/integration/test_lspri_lbl_series.py`, plus a pure unit test of the fit on
synthetic data with known A, N_d. Before/after on a real PAH/PSS dataset (`.claude/rules/numerics.md`).

**Open questions for the maintainer.**
- Q1: which columns: S₀ only, or S₀ + A + N_d?
- Q2: an optional t (nm per bilayer) to show l_d in nm? Factor 2 in the model or not?
- Q3: "leave out the first k cycles" as an option (default 0)?
- Q4: weighted by SEM, or unweighted?

**Trial on real data (2026-12-24).** LbL plot CSV export (`lbl_series_2026-12-24_111544.csv`, 8 column lines of 15 ROIs, cycles 0-29; line
means, so not yet the per-ROI fit). Maintainer's rules: start at cycle 3 (cycles 1-2 are poor); fit only while the per-cycle shift is > 0
(ends at cycles 16-21). Fitted the accumulated shift, origin cycle 2, free offset, weighted.
- **1 exponential (M1)** fits 5 of 8 lines to the noise (chi2r 0.2-1.2), with tau stable within ±0.3 cycles when the end moves by 0 to -8 cycles.
  The steep lines (019, 025, 044) have chi2r 2-7 and tau creeping 2.5 -> 3.65 as the end moves later: a second, faster component.
- **2 exponentials** fit only 019 (AICc 92 -> 19; fast tau 1.1, slow 5.8) and partly 025 / 044. On the other lines they collapse into one
  (huge uncertainties). Optional at most, not the default.
- **Exponential + linear drift**: unstable when fitted up to zero (126 runs off), and fails on all cycles (chi2r up to 36). The decline after the
  zero point is not a linear drift. Starts at cycles 17-21 on every line, whatever its sensitivity, so it is probably not the plasmon near field
  (hypothesis, unchecked: thin-film interference once the film is ~60-90 nm, or drift). This supports "fit until zero".
- **Robust quantities**: the first per-cycle shift (cycle 3) from the fit stays within ~10 % across windows, even on the flat line 126. On 126,
  tau (10 -> 19) and A (3.6 -> 5.7) are not defined (not saturated within the window). This is the trap described above.
- Model-free cross-checks give the same order: N1/2 (cycles to half the rise) 2.2 -> 5.0 follows tau; height / first shift follows tau too.
  Area under the curve is about A times (window - tau), so it adds nothing.

Proposed outputs: **S3** (first per-cycle shift, nm/bilayer; surface sensitivity, map default), **tau** (decay in bilayers; small = surface,
large = bulk-like), **A** (saturation height, = S0 x tau), each with an uncertainty, plus fit **status** (ok / not saturated when the window is
shorter than ~2 tau / second component when chi2r > ~2 and 2-exp wins by AICc / failed). Open: per-ROI noise (the fit must run per ROI); how
to detect "zero" robustly on a noisy single ROI.

**Per-ROI trial with S_bulk (2026-12-24).** ROI-table step exports of the bulk (S_bulk) and LbL sessions of the same chip (chip did not move:
image registration 0.0 / -0.1 px; LbL Column N+2 = bulk Column N, LbL grid 2 px left; 1972 of 1973 sample ROIs paired by raw camera position).
Bulk used the template shift, LbL the polynomial centroid; the bulk scan was marked out of date; 285 LbL ROIs (bulk columns ~2-30) had no
numbers. Fit per ROI: 1 exponential, cycle 3 .. two non-positive cycles in a row ("first non-positive" alone moved the end by > 2 cycles in
299 ROIs).
- Per-ROI noise of the accumulated shift ~0.02 nm, chi2r median 3.5: the model, not the noise, limits the fit; covariance errors understate.
- **LbL height H0 / S_bulk = 0.19 RIU** (IQR 0.18-0.21) wherever S_bulk > ~35 nm/RIU, the same on every stripe row: H0 ~ m * dn_film, and
  0.19 fits PAH/PSS (n ~1.52) in water. The maximum LbL shift is a valid stand-in for m there.
- Not proportional at low S_bulk: H0 ~ 0.14 S_bulk + 2.4 nm; the 262 ROIs with S_bulk < 0 (bulk columns ~115-134) still rise 3.3 nm with
  tau ~9. A signal that is not plasmonic (the growing film itself), so long-tau "bulk-like" curves there are not sensitivity.
- Across columns 30-100 S_bulk is flat (45-52 nm/RIU) while S3 falls 1.9 -> 1.2 nm/bilayer and tau rises 4.3 -> 5.9: surface sensitivity
  varies independently of bulk sensitivity, so S_bulk alone cannot rank it. H0 and S3 are nearly redundant here (rank correlation 0.97).
- Proposed per ROI: S_bulk (m), S3 (surface), the reach (tau, or dn * S_bulk / S0 without a saturation fit), H0 as a check; status flags for
  not levelled off, low or negative S_bulk, poor fit.
- **Before the numbers are final:** export the 285 missing LbL ROIs (LbL columns ~4-32, incl. 019 and 025; calculate them in the step
  table first); use the same shift method in both sessions; Update the bulk scan.
- **Open decisions (maintainer, parked 2026-12-24):** which columns; end rule; offer 2 exponentials or not; bilayer thickness t; flag only,
  or also estimate and subtract the non-plasmonic film signal (science change); Session Parts import of the LbL ROIs into the bulk session.
- Scripts, per-ROI results (`roi_fits.csv`, `bulk_lbl_roi_pairs.csv`) and plots: outside the repo, next to the exports, in
  `Desktop\Peter\template_shift\analysis_2026-12-24\` (README there).

**Step 1 built (2026-12-25): the fit alone, no GUI.** Maintainer: start with S0 only, separate values (a two-gradient Signal map later), general
fit options. `analysis/lbl_fit.py` (`fit_lbl`, `LblFitOptions`): fits the step means with their own SEMs (free offset B, so no shared cycle-0
error), start cycle, end rule (falls in a row / last cycle / all), last-cycle cap, limits on tau and A, weighting, minimum points, flag thresholds;
falling (energy) series are fitted on the rise and signed back; uncertainties with the Birge ratio as S_bulk; S0's uncertainty counts the A-tau
correlation. Tests: `tests/unit/test_lspri_lbl_fit.py` (12, incl. S0 coverage). Before/after on the 2026-12-24 LbL export: 1687 ROIs, S0 median
1.268 vs trial 1.267 nm/bilayer, per-ROI change median -0.01 % (none > 5 %), same end cycle on all, 2.6 ms per ROI. Flags with the default
thresholds: not levelled off 181. A fixed poor-fit limit (chi2_red > 2) flagged 1419 of 1710 (chi2_red median 4.15, 90 % 11.2), so the maintainer
chose a relative flag (`mark_poor_fits`): chi2_red > factor x the median of the ROIs fitted together; factor 2 / 3 / 4 / 5 flag 17 / 9 / 5 / 3 %,
default 3. The fits are for characterising ROIs, not expected to match to the noise.

**Wiring decisions (maintainer, 2026-12-25).** Not like S_bulk (a straight line, worked out per cell on demand): a nonlinear fit, ~5 s for 2000 ROIs,
so its own module (`LblFitModule`) fitting off the GUI thread in the trace helper process. Fit options in the session **and** recorded in every
export; fits run automatically while the S0 column is shown and the step numbers change (derived, cancellable); flags as a mark in the S0 cell with
the reasons in the hover, and the column header's hover summarises the share of ROIs with each flag; flagged ROIs are coloured normally on the
Signal map. A group row shows the mean of its member ROIs' S0 (never a fit of the group curve); the LbL plot draws the fitted curve for ROI lines only.

**Step 2 built (2026-12-25, uncommitted at writing).** `TracePool.run_batches` (one function over batches in the warm helper, thread fallback with a
WARNING); `selection/lbl_fit_module.py`: `LblFitSettings` (the options, session block "lbl_fit", schema 1.27, written only when not the defaults) and
`LblFitModule` (fits while the S0 column is shown, debounced, newest run wins, each fit tied to its `RowNumbers` object, relative poor-fit flag over the
sample ROIs, group = mean of member S0, status-bar task "LbL fit" with Cancel). ROI table: `OP_LBL` column ("S_0", nm/bilayer, button with the LbL picture
next to S_bulk), flag mark ⚑ in the cell, cell hover with S0 / A / tau / chi2 / window / flags, header hover with the share of each flag (asked live,
`StepCells.column_tooltip`); a ROI's S0 uncertainty is shown as its SEM (no SD). Signal map Show "S0 (LbL)". Export: `lbl_fit` record (options, LbL steps,
median chi2) beside the table.

**Step 3 built (2026-12-25, uncommitted at writing).** The options are not a window but a **Fitting** menu in the LbL plot window's ribbon (maintainer's
choice: "the same ribbon where is settings for plot ... a separate section"), `panels/sensorgram/lbl_fit_controls.py` on the shared `GroupMenuButton`:
fit window (first cycle, end rule, falls in a row, last cycle), limits (tau, A; blank A max = none), weighting, minimum points, the two flag factors, the
Fitted curves toggle, a summary line and Reset. Options that cannot be used are said in red and not applied; each accepted change is one undo step
(`LblFitSettings.set_options` pushes a snapshot `FunctionCommand`; a session load is not a step). Fitted curves: dashed, in the line's colour, over the fit
window, for **ROI lines only** (`BulkLine.roi_id`, set for a one-ROI Sensorgram line); Accumulated = model less the line's cycle-0 mean, Per cycle =
f(x) - f(x-1). A ROI line's numbers and the table's are the same by construction (`step_table.py`), so the curve is that ROI's S0 fit. The fits now run
while anything shows them (`LblFitModule.set_active(on, who)`: "table", "plot"). The plot's Save data adds `lbl_fits` (one row per ROI line with a fit)
and the module's record. Not yet: A / tau / status columns in the ROI-table CSV, the options in Session Parts import.

**Fix (2026-12-31): S0 empty with collapsed groups.** The step table calculates only the rows on screen, and a group row comes from the group's averaged
trace, not from its members' rows; a fit needs the ROI's own row. With every group collapsed (LbL session, 136 groups) the log showed `step_table.compute
rois=0 groups=136`: no ROI fitted, so every S0 cell, groups too, stayed blank without a word. Now, while the LbL fit is wanted (`LblFitModule.is_active`),
a calculation of group rows also makes the members' own rows (`StepTableModule.roi_rows_for`, used by `recalculate` and `count_not_current`, so the
refresh button lights and the start-up calculation includes them). Same function, so the same numbers as with the groups expanded; cost ~1 s more for
1,996 ROIs (a run with all ROIs ~3 s against ~2.1 s for groups only, off the GUI thread). Test: `test_lspri_step_table.py`
`test_with_the_s0_column_a_collapsed_group_calculates_its_members_own_rows_for_their_fits`.

**Faster fit (2026-12-31).** The solver is now variable projection over all ROIs at once instead of `curve_fit` per ROI: 1.2 s instead of ~14 s for the
1,710 ROIs of the LbL session, the same minimum (or a lower one where `curve_fit` stopped early); before / after in [`lbl_fit_speed_2026-12-31.md`](lbl_fit_speed_2026-12-31.md).

Sources: Kedem et al. (Rubinstein group), LSPR transducer optimization; Jung, Campbell et al., Langmuir 1998; Haes, Zou, Schatz, Van Duyne,
J. Phys. Chem. B 2004 (doi 10.1021/jp0361327); Chalmers review of exponential vs power-law field decay (research.chalmers.se 535257).

## Item 19: performance campaign (2026-12-27)

Plan: 1 cross-run timing report, 2 timing of user input, 3 the maintainer's own timed run, 4 a scripted perf tour, 5 triage and fixes, each with a
before / after measurement. Phases 1-3 done; the timed run is `logs/lspri-20261227-150045-10164.jsonl` (10.4 min). How to record and read a run:
`lspri-panels-wiring.md` "Logging details" (VS Code task "LSPRi Evaluation with timing", `python -m lspr_imaging_app.applog report logs/`).

**Pushed 2026-12-27, not yet checked in the app by eye:**

| Fix | Before -> after | Doc |
|-----|-----------------|-----|
| Spectra above 50 ROIs drawn one item per colour; SVG export no longer quadratic | 2,000 ROIs first draw 11.7 -> 0.5 s; SVG 500 ROIs 72 -> 3.9 s | `spectra_merged_drawing_2026-12-27.md` |
| Out-of-date marks answered from lookups | `stale_rois` for 2,000 ROIs 0.7-2.3 s -> ~1 ms | `roi_staleness_lookups_2026-12-27.md` |
| ROI table scrolling draws only what comes into view; Ctrl+A keeps the LbL steps | wheel notch 45-55 -> ~18 ms; LbL steps 418 -> 16 ms | `roi_table_scroll_paint_2026-12-27.md` |
| App settings file written off the GUI thread | launch stalls 0.4-1.0 s -> none on the GUI thread | `settings_write_off_gui_thread_2026-12-27.md` |

**To do:**

- [ ] Check the four fixes above in the app (Spectra with ~2,000 ROIs, ROI table wheel and Ctrl+A, no pause ~2 s after launch, settings kept after quit).
- [ ] A new timed run after these fixes, then `applog report --split` to compare with the run of 2026-12-27.
- [ ] Check the 2026-12-28 fixes in the same run: Sensorgram redraw with ~140 lines (`sensorgram_redraw_cost_2026-12-28.md`), start-up
  pairing ~13 s (`analysis.scan_paired`, `display_scan_pairing_threads_2026-12-28.md`), ROI labels on / off and pan / zoom with labels on
  (`roi_label_bitmaps_2026-12-28.md`); also wavelength Play with reference ROIs shown and Refresh (`measured_ref`), fixed on 2026-12-27 after that run.
- [x] ROI labels on / off: 1.75 s (`RoiLabelItem._bitmap`). Built 2026-12-28 (`roi_label_bitmaps_2026-12-28.md`): the bitmap cache was smaller
  than the 3,754 labels, so every paint remade them all (repaint 480 -> 26 ms); bitmaps now made together in a shared image (first paint
  470 -> 155 ms, same pixels at 100 / 200 %). Off-thread making only if it still feels slow in the app.
- [x] Spectra with ~2,000 ROIs drawn dotted: ~2 s per repaint, the top stall of the 2026-12-28 run. Built 2026-12-28
  (`spectra_broken_line_cost_2026-12-28.md`): broken styles 1 px with longer patterns, 2,290 -> 320 ms; the 1.5 px look is a View-menu
  option that says it is slow. To check by eye: do the 1 px patterns read well?
- [ ] Image zoom with the mouse wheel: ~260 ms per step (median). Not investigated.
- [x] `measured_ref` after Refresh: 1.0-1.8 s. Same cause as the Ctrl+A stall, fixed the same evening (eva dce145e: LbL steps kept per plan, 3,374
  calls 418 -> 16 ms, `roi_table_scroll_paint_2026-12-27.md`); the run was recorded before it. To confirm in the next timed run.
- [ ] Spectra cursor step still repaints every curve (2,000 ROIs: 147 ms); idea: cache the curve layer. Not proposed in detail.
- [ ] Spectra SVG export of ~2,000 ROIs: ~23 s on the GUI thread. Not investigated.
- [ ] ROI table cell painting: ~200 us per cell (~2 ms per row, Python delegate); what is left after the scroll fix.
- [x] Start-up reference pairing (built 2026-12-28: 27 -> 12.9 s on the LbL file, the view bit for bit the same; now the read sets the time,
  `display_scan_pairing_threads_2026-12-28.md`): re-measured in the 2026-12-27 run, 24.5 s of the 27.6 s start-up (`analysis.scan_paired`: read 9.2 s, pair 15.1 s CPU;
  was 197 s on 2026-12-25). Idea: keep the pairing result keyed by what it was made from, so a reopen skips it (a derived-data store: needs a decision).
  Profiled 2026-12-28 (synthetic block of the LbL shape: 39 cubes x 3,754 ROIs x 27 wl, 1,996 samples with 4-16 references; ~310 ms per block x 51
  blocks = ~16 s, matching the logs' 15-19 s): `_Parts.put` `(n_masked > 0).any(axis=-1)` 70 ms per block (7 ms as `side0 > 0 | side1 > 0`,
  identical); `_pool_into` 190 ms (copying the sample rows 30, pooling `n_masked` 40, two sparse sums 22 each, masking / divide ~34). Blocks on
  threads: 2.2x at 4 threads, 2.4x at 8 (memory-bound). Maintainer chose speeding up the pairing (option B) over storing the view.
  Left: the read itself (~12 s for 1.6 GB on the external drive); storing the view (option A) would skip both, still a decision.

Found on 2026-12-27 by reading the same run again (not investigated beyond the log and a first look at the code):

- [x] Step columns with groups: each trace processed once for all rows, group step values in one batch (session of 2026-12-23, 136 groups:
  18.1 -> 2.5 s; 411 of 9,235 arrays differ by at most 8.9e-16, accepted; `step_columns_groups_once_2026-12-27.md`).
- [x] Wavelength Play drops from ~9 fps (cubes) to ~3 fps: the ROI overlay redraw on a first visit of a wavelength, 291 -> 65-76 ms, same drawing
  (`roi_overlay_redraw_speed_2026-12-27.md`). The mask cache is **not** the cause (`hit_test_reach_prefilter_2026-12-27.md`, last section). Play fps
  after the fix not measured in the app.
- [x] Image click / hover hit test: exact region test only within reach (roi_at 519 -> 8 ms, hit_test 209 -> 1.8 ms; `hit_test_reach_prefilter_2026-12-27.md`).
- [x] Hover built `selected_apertures` on every pointer move: kept until the ROI objects (by identity), the selection, frame, affine, default rim,
  reference visibility or lock change (a hover move with 3,754 selected ~1.7 ms; `hit_test_reach_prefilter_2026-12-27.md`).
- [x] Spectra compute 22.2 s for 1,996 ROIs, fit 7.4 s: the reference spectra read every cube of every ROI; now the reference cubes alone
  (first preparation 11.6 -> 3.2 s; rounding-level changes, Sensorgram traces <= 8.6e-9 nm; `spectra_template_reference_rows_2026-12-27.md`). The fit is left.
- [ ] Sensorgram draw on the GUI thread: `prepare_ms` ~470 ms and `steps_refresh_ms` up to 656 ms for 136 lines; `LblPlotWindow._draw_line` up to 1.06 s.
  Offscreen breakdown 2026-12-28 (136 lines x 2,921 cubes, 240 steps, 40 LbL cycles; synthetic lines): `prepare` was most likely the per-line
  `stale_cubes` loop, fixed after that run (`roi_staleness_lookups_2026-12-27.md`), to confirm in the next timed run. `show_series` 236 ms, of
  which the legend rebuild (Show, 136 rows of pyqtgraph `LabelItem`) is ~150 ms; painting the 136 lines afterwards ~180 ms (not in the record).
  `build_bars`: `section_levels_per_step` 117 ms of ~200 (one slice per line per step; lines sharing one x can be sliced as one block).
  LbL window redraw 767 ms + paint: `PlotItem.clear` + `addItem` of 409 items ~330 ms (pyqtgraph's per-item bookkeeping), new
  `ScatterPlotItem`s ~135 ms, `lbl_points` ~139 ms. **Built 2026-12-28** (`sensorgram_redraw_cost_2026-12-28.md`): levels only where read,
  legend rows kept (show_series 236 -> 62 ms), LbL / S_bulk items kept (LbL 767 -> 463 ms). Left: confirm `prepare` in the next timed run.
- [ ] Image toolbar toggles (background, chromatic on / off, references, landmarks, group labels): 0.3-0.7 s each; probably the same full ROI-overlay rebuild.
- [ ] Show filter (References) 0.9-1.2 s: `RoiTableDelegate.sizeHint` 913 ms inside `_expand_all`, `hidden_roi_ids` 379 ms.
- [ ] `load_session_index` read on the GUI thread at start-up: 436-617 ms stalls (disk shared with the scan-results load).
- [ ] `BrokenAxisItem.tickValues` 625-661 ms stalls with no worker running: unexplained (pyqtgraph's tick maths should be ~ms).
- [ ] Cube Play ~9 fps is set by the render thread's `prep_ms` ~96 ms per frame (not the GUI thread).
- [x] Start-up staleness check 32-37 s (2027-01-01): every cell of the LbL scan is truly out of date (older recipe: scan version 3, working
  field, padding crop). Built 2027-01-02 (`startup_staleness_check_cost_2027-01-01.md`): cubes of another recipe not hashed, the
  previous-formula pass only where it can find something, a faster same-bits hash loop (this file 29 -> 3.5 s, a current file 15.5 -> 13.8 s,
  same answers). Left: B2 (hash on several processes), and an Update of the LbL session, whose numbers come from the version-2 scan.

**Decisions open:**

- Phase 4, a scripted perf tour (the app driven in-process through a fixed list of actions, timed): not decided, needs approval.
- The input-timing recorder always on or only with `LSPR_EVENT_TIMING=1` (cost ~5 us per Qt event): not decided.
- Lock button (2026-12-27): left as it is (maintainer's choice). Noted: one unlock was busy 1.5 s with no stall record (many short events);
  a recorder that tallies what a long busy stretch held was offered and not chosen.
