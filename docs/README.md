# LSPRi Evaluation docs: index

Every doc starts with one status line under its title:

- **reference**: kept up to date, the standing description of its topic (only the four below);
- **open**: work not done or decisions not taken (below; every open item is also in the work list);
- **history**: a dated record (a design, an audit, a measurement) that explains *why* something is the way it is, not how it is now.

The rules are in [`../CLAUDE.md`](../CLAUDE.md). For the current state of the code, trust the code and CLAUDE.md first, then a reference doc, then the newest dated doc on the topic. Date in a file name = when it was written.

## Current reference

- [`spectra_analysis_methods.md`](spectra_analysis_methods.md): the maths from the stored scan to the metric. Read before changing it.
- [`image_tools_coordinate_spaces.md`](image_tools_coordinate_spaces.md): raw, processed and view coordinates, and which tool works in which.
- [`format_versioning.md`](format_versioning.md): every file the app writes, with its format version.
- [`dark_frame_wavelength_zero_policy.md`](dark_frame_wavelength_zero_policy.md): wavelength 0.0 nm (the dark frame); the open questions of dark-current subtraction.

## Open

- [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md): **the work list**, every open item with its status.
- [`maintainability_audit_2026-12-22.md`](maintainability_audit_2026-12-22.md): second maintainability pass; what is left is at its end.
- [`image_pan_zoom_with_references_2026-12-29.md`](image_pan_zoom_with_references_2026-12-29.md): open: Image panel pan / zoom on 3,754 ROIs with references shown: every view step paints the whole overlay (pan ~160 ms, zoom ~190 ms offscreen); reference curve path rebuilt at each notch (pyqtgraph `dynamicRangeLimit`); A (no rebuild) and D (1 px outlines while moving) built: zoom 186 -> 81 ms, pan at 200 % 291 -> 183 ms; C / E not chosen.
- [`startup_staleness_check_cost_2027-01-01.md`](startup_staleness_check_cost_2027-01-01.md): open: the start-up check takes 32-37 s; every cell of the LbL scan is truly out of date (algorithm version 3, working field, padding crop since the scan); a second hash pass that cannot find anything and a Python-heavy hash loop; A1 + A2 + B1 built (this file: 29 -> 3.5 s; a current file 15.5 -> 13.8 s).
- [`lbl_fit_speed_2026-12-31.md`](lbl_fit_speed_2026-12-31.md): open: the LbL fit takes ~10 s for 2,000 ROIs (5.3 ms per fit, scipy overhead, one core); B (analytic Jacobian) 1.5x with the same numbers, C (variable projection, all ROIs at once) 8-11x with the same or a lower minimum; C built.
- [`lbl_window_ghost_frame_2026-12-30.md`](lbl_window_ghost_frame_2026-12-30.md): open: the empty "LbL series" frame left by Windows after the app ended; no window or process behind it; traced by size and place to the 12-25 session where the window went from the 125 % laptop screen to the 300 % 4K screen during 5-18 s GUI freezes; A built (the windows draw once, after they are on screen), B / C not chosen.
- [`gui_stalls_lbl_session_2026-12-26.md`](gui_stalls_lbl_session_2026-12-26.md): open: why the window stops answering on the LbL session; decimals pass 51 s -> 0.24 s (identical values) and the plot windows' Auto legend built; selection restore (likely Qt's accessibility listing, 71 ms offscreen vs 12-18 s) and 450 ms paints open.
- [`roi_table_own_selection_plan_2026-12-26.md`](roi_table_own_selection_plan_2026-12-26.md): open: plan for the ROI table to keep its own row selection (Qt's selection model holds only the current cell); gesture table, D1-D5 decided as proposed, order of work; "Pick up here" at its top.
- [`measured_area_reader_crop_2026-12-25.md`](measured_area_reader_crop_2026-12-25.md): built (open, unseen): the reader gives only an export's measured area (no padding); a session on a padded export moves once on load (schema 1.26 `pixel_grid`, copy kept); before / after on the LbL session (background off: two one-pixel mask roundings; background on: median 52 ppm in the ratio, top / left edge up to 1.9 %).
- [`working_field_background_2026-12-25.md`](working_field_background_2026-12-25.md): with the chromatic correction and "Exclude mask" on, the background estimate leaves out the border not every wavelength of the cube sees (no switch, nothing saved, λ indicator in the Background tab); real data: near-edge ROIs up to 5.6 % at 720 nm, interior unchanged.
- [`ignore_mask_edge_extension_2026-12-25.md`](ignore_mask_edge_extension_2026-12-25.md): the chromatic warp left an unmasked strip between a border-touching ignore mask and the image border at longer wavelengths; the mask now copies its edge into it (scan version 3); real-data before / after: near-edge ROIs 7,631 -> 5,192 ppm from the others. Built 2026-12-25.
- [`reference_pairing_speed_2026-12-24.md`](reference_pairing_speed_2026-12-24.md): the 4-minute start-up on the LbL OME-Zarr session was the pairing of samples with 4-16 linked references, not the read; pooled from per-reference sums in one sparse product, 3-5x faster, means bit-equal, SD within 5e-12. Built 2026-12-24.
- [`scan_file_compression_2026-12-23.md`](scan_file_compression_2026-12-23.md): scan.h5 schema 1.2, ~3x smaller (float32 mean / std, shuffle + gzip 1, persisted free space; readers need HDF5 1.10+); real-data sizes, float32 before / after (<= 0.02 pm on the Sensorgram), old files converted once. Built 2026-12-24 (work-list item 18).
- [`scan_full_drive_2026-12-23.md`](scan_full_drive_2026-12-23.md): a scan checks the drive has room before the first cube; a full drive is named as such (it left scan.h5 unreadable after 30 min).
- [`scan_results_memory_design_2026-12-23.md`](scan_results_memory_design_2026-12-23.md): scan results without the whole scan in memory: the scan keeps no whole-run arrays (step 1); the display reads a compact view streamed from `scan.h5` block by block, error bars per cube on demand, one opening of the file at a time (step 2, 2026-12-25: ~17 GB -> ~2.3 GB on the LbL session, bit-identical numbers). Q4 parked.
- [`roi_table_panel_split_design_2026-12-23.md`](roi_table_panel_split_design_2026-12-23.md): RoiTablePanel split into four parts with public test names (audit F1); awaiting approval.
- [`roi_table_arrangement_and_roi_labels_design_2026-12-20.md`](roi_table_arrangement_and_roi_labels_design_2026-12-20.md): ROIs-only arrangement of the ROI table, ROI labels, Group column; four decisions open.
- [`feature_map_sample_models_design_2026-12-18.md`](feature_map_sample_models_design_2026-12-18.md): work list item 13, awaiting Q1-Q3.
- [`signal_map_and_table_pool_2026-12-19.md`](signal_map_and_table_pool_2026-12-19.md): work list item 16 (one catalogue of table quantities).
- [`results_export_design_2026-10-29.md`](results_export_design_2026-10-29.md): work list item 1 (results export), nothing built.

Everything below is **history**, sorted by topic.

## Start here (history)

Design records, audits and structure the other docs build on.

- [`import_layering_2026-11-02.md`](import_layering_2026-11-02.md): LSPRi Evaluation: import layering (the floors packages may import from, how the 16 exceptions found at the start were all fixed, how to read a failure)
- [`audit_before_testing_2026-12-04.md`](audit_before_testing_2026-12-04.md): LSPRi Evaluation: audit before handing the app to testers (release hygiene, science gaps, documentation inconsistencies, unfinished work) *(latest audit)*
- Ribbon-tab audits (2026-12-16, one tab at a time, each with what was built): [`image_tools_tab_audit_2026-12-16.md`](image_tools_tab_audit_2026-12-16.md) (rotate / flip / crop / measure; undo, crop and corrections follow the geometry), [`mask_tab_audit_2026-12-16.md`](mask_tab_audit_2026-12-16.md) (ignore mask: no holes under a rotation, PNG save at the frame on screen, Load undoable), [`roi_tab_audit_2026-12-16.md`](roi_tab_audit_2026-12-16.md) (ROIs tab: new ROI ids never reuse a ROI's id, undo of Delete keeps the order, Find* area guide 50x faster, notes after copies)
- [`ome_zarr_tab_audit_2026-12-17.md`](ome_zarr_tab_audit_2026-12-17.md) (last ribbon tab: a same-settings re-export deletes the earlier export and its sessions, a cancelled export leaves a broken folder, the carried position correction keeps the old rotation centre; all built 2026-12-17)
- [`corrections_unification_plan_2026-12-06.md`](corrections_unification_plan_2026-12-06.md): one Run / one Apply for chromatic + position correction, one matrix per frame; benchmark plan (layout reuse E0-E5), phases and open questions. Plan only.
- [`position_correction_plan_2026-12-05.md`](position_correction_plan_2026-12-05.md): position check findings (in-place bug in `phaseCorrelate`, real-frame comparison) and the plan for a per-frame check and motion following; bug fixed, engine (`image_tools/motion/`) and the quick / full check in the app built (phases 0-2); correction not built
- [`scan_selection_and_carry_2026-12-04.md`](scan_selection_and_carry_2026-12-04.md): Update / Complete scan on the selected ROIs; results kept when ROIs are added, deleted or reordered
- [`menu_keys_2026-12-21.md`](menu_keys_2026-12-21.md): a key for every Image-panel right-click menu entry, shown beside it (`menu_keys.py`, `shortcuts.show_key`); D / Ctrl+D / Ctrl+Shift+D; the no-key list.
- [`range_2026-12-04.md`](range_2026-12-04.md): cube / wavelength Range in the slider ribbon (limits sliders and Play); export and scan that can follow it; Export > Skip excl.
- [`roi_arrow_keys_2026-12-19.md`](roi_arrow_keys_2026-12-19.md): arrow = select the nearest ROI that way, Ctrl + arrow = move the selection one pixel (ROIs tab, no tool)
- [`scope_picker_design_2026-12-04.md`](scope_picker_design_2026-12-04.md): cube / wavelength scope for the scan and the OME-Zarr export (design only)
- [`release_readiness_audit_2026-12-01.md`](release_readiness_audit_2026-12-01.md): LSPRi Evaluation: release readiness audit for 0.4.0, the first stable release (clean-up after the position-tuning removal, release preparation, smoke test by eye)
- [`maintenance_pass_2026-11-25.md`](maintenance_pass_2026-11-25.md): LSPRi Evaluation: maintenance pass (red CI from stale tests, newer-session guard, CLAUDE.md slimmed, size budgets)
- [`maintainability_audit_2026-11-01.md`](maintainability_audit_2026-11-01.md): LSPRi Evaluation: maintainability audit after the cut-over (size, coupling, doc rot, lint, what to do first)
- [`whole_app_audit_2026-10-29.md`](whole_app_audit_2026-10-29.md): LSPRi Evaluation: whole-app audit (clean-up, maintenance, documentation), 2026-10-29 *(start here for cut-over questions; the latest audit is `release_readiness_audit_2026-12-01.md`)*
- [`old_generation_cutover_plan_2026-10-29.md`](old_generation_cutover_plan_2026-10-29.md): Cut-over plan: replacing the old LSPRi Evaluation app with the rewrite (2026-10-29) *(done 2026-10-29 except phase 3, the module renames: entry points, old code, old engine, dead functions)*
- [`whole_app_audit_2026-10-07.md`](whole_app_audit_2026-10-07.md): LSPRi Evaluation rewrite: whole-app audit and fix plan (2026-10-07)
- [`rewrite_status_by_feature_2026-10-29.md`](rewrite_status_by_feature_2026-10-29.md): Where the rewrite stands: feature-by-feature record (moved out of CLAUDE.md, 2026-10-29) *(per-feature record moved out of CLAUDE.md: search it by feature name, never read it whole)*
- [`rewrite_rules_and_decisions_2026-09.md`](rewrite_rules_and_decisions_2026-09.md): Rewrite rules and decisions (design record) - LSPRi Evaluation
- [`rewrite_architecture_sketch_2026-09.md`](rewrite_architecture_sketch_2026-09.md): LSPRi Evaluation rewrite: architecture sketch (2026-09-20)
- [`rewrite_feature_inventory_2026-09.md`](rewrite_feature_inventory_2026-09.md): LSPRi Evaluation rewrite: feature inventory (2026-09-19)
- [`versioning_and_repo_practices.md`](versioning_and_repo_practices.md): Versioning and Repo Practices
- [`logging_design_2026-10-14.md`](logging_design_2026-10-14.md): Logging and diagnostics design (LSPRi Evaluation rewrite) - 2026-10-14
- [`audit_2026-12-15.md`](audit_2026-12-15.md): Audit 2026-12-15 (newest code first)
- [`app_rewrite_audit_2026-12-17.md`](app_rewrite_audit_2026-12-17.md): audit of `app_rewrite.py`, the app's wiring
- [`session_save_load_audit_2026-12-17.md`](session_save_load_audit_2026-12-17.md): session save and load audit
- [`plan_step_table_audit_2026-12-17.md`](plan_step_table_audit_2026-12-17.md): plan bar and step statistics table audit
- [`slider_ribbon_audit_2026-12-17.md`](slider_ribbon_audit_2026-12-17.md): slider ribbon and navigation sliders audit
- [`analysis_tab_audit_2026-12-17.md`](analysis_tab_audit_2026-12-17.md): Analysis tab audit
- [`background_tab_audit_2026-12-16.md`](background_tab_audit_2026-12-16.md): Background tab audit
- [`corrections_tab_audit_2026-12-16.md`](corrections_tab_audit_2026-12-16.md): Corrections tab audit

## History of the rewrite

How the rewrite was planned and built; read for background, not for current status.

- [`rewrite_build_log_2026-09.md`](rewrite_build_log_2026-09.md): LSPRi Evaluation rewrite — Build Log *(482 KB: search it by date or keyword, never read it in full)*
- [`rewrite_status_and_plan_2026-09-30.md`](rewrite_status_and_plan_2026-09-30.md): LSPRi Evaluation rewrite: status and plan (2026-09-30) *(history: its "what is built" claims are stale)*
- [`rewrite_gui_shell_design_2026-09.md`](rewrite_gui_shell_design_2026-09.md): LSPRi Evaluation rewrite — GUI shell design (window chrome, panel presets, theming)
- [`whole_app_bug_audit_2026-09.md`](whole_app_bug_audit_2026-09.md): LSPRi Evaluation — whole-app bug/data-flow audit (2026-09-08)
- [`panels_cleanup_plan_2026-10-06.md`](panels_cleanup_plan_2026-10-06.md): Workflow / Image panel cleanup plan (2026-10-06)

## Analysis, scan, Spectra and Sensorgram

From pixels to numbers, and how the numbers are shown.

- [`analysis_redesign_plan_2026-10-19.md`](analysis_redesign_plan_2026-10-19.md): Analysis redesign: plan and design proposal (2026-10-19)
- [`analysis_step1_audit_2026-10-23.md`](analysis_step1_audit_2026-10-23.md): Analysis step 1 audit (2026-10-23)
- [`analysis_pipeline_layers.md`](analysis_pipeline_layers.md): Analysis pipeline layers: what's per-ROI, what's Statistics
- [`analysis_pipeline_redesign.md`](analysis_pipeline_redesign.md): Analysis Pipeline & Caching Redesign
- [`analysis_caching_architecture.md`](analysis_caching_architecture.md): Analysis caching architecture: what exists and why
- [`analysis_provenance_store_design_2026-09.md`](analysis_provenance_store_design_2026-09.md): Analysis provenance store design
- [`formula_spectrum_rename_and_compute_render_split.md`](formula_spectrum_rename_and_compute_render_split.md): "absorbance" -> "formula_spectrum" rename, and the spectrum compute/render split
- [`fit_window_modes_test_2026-10-25.md`](fit_window_modes_test_2026-10-25.md): Fit window modes: max ± width, peak ± k × FWHM (test, 2026-10-25)
- [`poly_order_quality_study_2026-10-25.md`](poly_order_quality_study_2026-10-25.md): Polynomial order: what tells a good order from an over-fitted one (study, 2026-10-25)
- [`shift_estimators_comparison_2026-10-25.md`](shift_estimators_comparison_2026-10-25.md): Ways to read a peak shift other than fit-then-compare (test, 2026-10-25)
- [`spectral_outlier_detection_investigation.md`](spectral_outlier_detection_investigation.md): Spectral outlier detection: debris, splices, and real transitions
- [`scan_speed_2026-11-28.md`](scan_speed_2026-11-28.md): where the 13 min of an 80 GB scan go (reduce 58 %, read 39 %, memory-bound with 4 workers); mean-only fast path, same bytes, reduce 1.5-1.9x (2026-11-28)
- [`scan_speed_2026-12-01.md`](scan_speed_2026-12-01.md): measured on the real export: read-ahead thread per worker + exact sums for raw counts, same bytes, 75 -> 82 frames/s; 18 leftover Sensorgram helpers (no parent watch) had cut the scan to ~29 frames/s, fixed (2026-12-01)
- [`scan_check_and_fit_speed_2026-11-26.md`](scan_check_and_fit_speed_2026-11-26.md): staleness check's hash 18 s -> 1 s (same hashes), polynomial ranged-centroid fit 4x faster (2026-11-26)
- [`fit_methods_cost_split_2026-12-01.md`](fit_methods_cost_split_2026-12-01.md): every Sensorgram fit timed on the real scan and split into shared / own stages; template blocks + coarse-to-fine, Gaussian centre shortcut, Voigt real route, ROI inputs in shared memory; three ideas measured and rejected (2026-12-01)
- [`gaussian_solver_cost_2026-12-01.md`](gaussian_solver_cost_2026-12-01.md): where the Gaussian solver's time goes (6 passes x ~3.6 ms per 2000 spectra), trimmed arithmetic (-17..21 %), the layout trap (non-contiguous `y` sums differently), and the numba-compiled solver in the helper processes (Gaussian 2x, Voigt 1.5-1.8x) (2026-12-01)
- [`sensorgram_series_batch_smoothing_2026-11-25.md`](sensorgram_series_batch_smoothing_2026-11-25.md): Sensorgram `build_series` 21 s -> 0.2 s (smoothing batched over ROIs), `sensorgram.draw` stage timing (2026-11-25)
- [`sensorgram_panel_split_2026-10-26.md`](sensorgram_panel_split_2026-10-26.md): Sensorgram panel split (2026-10-26)
- [`sensorgram_fit_freeze_2026-10-24.md`](sensorgram_fit_freeze_2026-10-24.md): Sensorgram fit froze the window (2026-10-24)
- [`sensorgram_mask_marks_2026-10-24.md`](sensorgram_mask_marks_2026-10-24.md): Sensorgram mask marks (2026-10-24)
- [`sensorgram_view_tab_2026-11-13.md`](sensorgram_view_tab_2026-11-13.md): Sensorgram View tab: band / anchor toggles, points & lines and legend menus, the plan bar and step table groups moved onto it (2026-11-13)
- [`plot_axes_2026-11-27.md`](plot_axes_2026-11-27.md): the Plot group (tick spacing, display range, grid, axis breaks) of the Sensorgram, LbL and S_bulk plots, saved in the session (schema 1.17)
- [`sensorgram_stale_marks_2026-11-03.md`](sensorgram_stale_marks_2026-11-03.md): Sensorgram out-of-date marks: grey diamond + View clock button; why every line is marked (2026-11-03)
- [`sensorgram_baseline_selector_2026-10-25.md`](sensorgram_baseline_selector_2026-10-25.md): Sensorgram: y-axis switch, baseline selector, y-range fix (2026-10-25)
- [`sensorgram_reentrancy_and_cube_slider_cache_indicator.md`](sensorgram_reentrancy_and_cube_slider_cache_indicator.md): Sensorgram Start/Stop reentrancy fix, and the Cube/Time slider cache indicator
- [`step_statistics_backbone_2026-10-26.md`](step_statistics_backbone_2026-10-26.md): Step statistics: the backbone (2026-10-26)
- [`step_stats_size_cap_2026-10-26.md`](step_stats_size_cap_2026-10-26.md): Step stats table: the size box seems dead (2026-10-26)
- [`experimental_plan_steps_inventory_2026-10-25.md`](experimental_plan_steps_inventory_2026-10-25.md): Experimental plan steps - what exists, what is missing, what can be reused (2026-10-25)
- [`experimental_plan_bar_design_2026-10-26.md`](experimental_plan_bar_design_2026-10-26.md): Sensorgram "Experimental plan" bar - design proposal (2026-10-26)
- [`plan_batch_edit_2026-11-26.md`](plan_batch_edit_2026-11-26.md): Batch edit group: shrink / offset many plan steps with a live preview (2026-11-26)
- [`plan_steps_as_ranges_2026-10-29.md`](plan_steps_as_ranges_2026-10-29.md): The plan's steps are the app's ranges (2026-10-29): analysis and proposal
- [`bulk_sensitivity_2026-11-12.md`](bulk_sensitivity_2026-11-12.md): Bulk sensitivity (S_bulk), 2026-11-12
- [`draw_order_2026-11-22.md`](draw_order_2026-11-22.md): Draw order of the lines (which line lies over which) - 2026-11-22
- [`lbl_series_2026-11-22.md`](lbl_series_2026-11-22.md): LbL (layer-by-layer) series, 2026-11-22
- [`legend_order_2026-11-22.md`](legend_order_2026-11-22.md): Legend row order + plot cursor (2026-11-22)
- [`plot_windows_ribbon_2026-11-22.md`](plot_windows_ribbon_2026-11-22.md): Ribbon of the LbL and S_bulk plot windows (2026-11-22)
- [`sensorgram_drift_baseline_2026-11-09.md`](sensorgram_drift_baseline_2026-11-09.md): Sensorgram drift baseline (anchor points), 2026-11-09
- [`signal_map_2026-11-10.md`](signal_map_2026-11-10.md): Signal map (2026-11-10)
- [`snr_methods_comparison_2026-11-06.md`](snr_methods_comparison_2026-11-06.md): Signal-to-noise of the spectral readouts, S1/B1 re-check (2026-11-06)
- [`step_table_2026-11-05.md`](step_table_2026-11-05.md): Step columns and comparison columns in the ROI / Groups table (2026-11-05)
- [`rimless_sample_values_2026-12-18.md`](rimless_sample_values_2026-12-18.md): rim-less samples had no stored value (found and fixed 2026-12-18)

## ROIs and groups

The ROI model, the ROI table, arrays, and (retired) tuning of ROI positions.

- [`rim_size_and_noise_2026-11-24.md`](rim_size_and_noise_2026-11-24.md): Rim area and rim gap vs the noise and bias of the final value, measured on LbL ROI 75 and 12 Bulk ROIs (2026-11-24); scripts in `tools/rim_size_study/`
- [`roi_system_roadmap.md`](roi_system_roadmap.md): ROI System Roadmap
- [`roi_timeline_design_2026-10-08.md`](roi_timeline_design_2026-10-08.md): ROI geometry timeline (Persistent / Individual scope): design (2026-10-08)
- [`roi_table_audit_2026-10-06.md`](roi_table_audit_2026-10-06.md): ROI / Group table audit: stable app vs rewrite (2026-10-06)
- [`group_table_ordering.md`](group_table_ordering.md): Group table ordering ("#" column, Move Up/Down)
- [`roi_array_section_audit_2026-10-08.md`](roi_array_section_audit_2026-10-08.md): ROI tab "Array" section: audit and proposed design (2026-10-08) *(historical: the proposal for the old Auto / Semi / Manual Array group, retired 2026-11-25; the Array and Find* sections replaced it)*
- [`array_spot_size_scan_2026-10-20.md`](array_spot_size_scan_2026-10-20.md): Array detection: spot-size scan (2026-10-20) *(the scan itself is still used by Find* and Auto rotate; "Detect" in the text is the retired old detector)*
- [`array_finder_design_2026-11-25.md`](array_finder_design_2026-11-25.md): Array finder (Find*): design, what exists, and the old-Detect-vs-Find* comparison on real images (2026-11-25)
- [`array_manual_array_2026-11-25.md`](array_manual_array_2026-11-25.md): Array manual array from the selection (2026-11-25)
- [`stripe_roi_pattern_design_2026-12-18.md`](stripe_roi_pattern_design_2026-12-18.md): Stripes: sample + shared reference rectangles on a striped sample; the dataset it was made for, decisions, what exists (2026-12-18)
- [`group_coloring_2026-12-18.md`](group_coloring_2026-12-18.md): Group by rows / columns of stripe rectangles (per-ROI band), group colours past 20 no longer repeat, the "Color groups…" window (palette or gradient); labels beside rectangles; background exclusion around rectangles / masks (method version 3, before/after on the stripe data) (2026-12-18)
- [`auto_crop_lattice_2026-10-21.md`](auto_crop_lattice_2026-10-21.md): Auto crop to the ROI lattice (2026-10-21)
- [`roi_layout_row_2026-10-16.md`](roi_layout_row_2026-10-16.md): ROI layout row under the Cube slider (2026-10-16)
- [`roi_feature_detection_2026-10-29.md`](roi_feature_detection_2026-10-29.md): Finding small features on ROIs, from the image alone (2026-10-29)
- [`feature_map_as_selection_2026-11-23.md`](feature_map_as_selection_2026-11-23.md): the Feature map makes a selection (no eye, no Apply), decisions (2026-11-23)
- [`roi_tuning_objective_vs_blob_2026-11-30.md`](roi_tuning_objective_vs_blob_2026-11-30.md): **why ROI position tuning was retired** (real-data study: S/N picks not reproducible, ROIs already on their blobs, amplitude adds nothing over the image, Find* seed-size offset)
- [`roi_position_tuning_plan_2026-10-28.md`](roi_position_tuning_plan_2026-10-28.md): ROI position tuning: build plan (2026-10-28) (retired)
- [`roi_position_tuning_2026-10-28.md`](roi_position_tuning_2026-10-28.md): ROI position tuning: data-driven centres from the Sensorgram (design + first real-data results, 2026-10-28)
- [`single_roi_tuning_design_2026-10-28.md`](single_roi_tuning_design_2026-10-28.md): Tuning one ROI: scan modes, a pixel cache around the ROI, and a live preview (design, 2026-10-28)
- [`roi_nudge_partial_scan_proposal_2026-10-26.md`](roi_nudge_partial_scan_proposal_2026-10-26.md): Nudging one ROI: re-scan only what changed (proposal, 2026-10-26)
- [`roi_subset_scan_bottlenecks_2026-10-28.md`](roi_subset_scan_bottlenecks_2026-10-28.md): Scanning one or a few ROIs of an OME-Zarr export: where the time goes now (2026-10-28)
- [`roi_subset_scan_task_size_2026-12-02.md`](roi_subset_scan_task_size_2026-12-02.md): scan tasks sized by measured time (about 4 s of work), not by ROI count: a 1-ROI Fast scan of 2,655 cubes 118 -> ~65 s, same numbers (2026-12-02)
- [`roi_drag_slowdown_2026-10-21.md`](roi_drag_slowdown_2026-10-21.md): ROI drag went slow: Auto crop's readiness check (2026-10-21)
- [`roi_scoped_resample_cv2_fast_path.md`](roi_scoped_resample_cv2_fast_path.md): ROI-scoped resample: cv2 fast path, and exactly what it changes about the data
- [`roi_editor_branch_plan.md`](roi_editor_branch_plan.md): ROI Editor Branch Plan *(historical: an earlier ROI redesign proposal, not the ROI model that shipped)*
- [`roi_implementation_direction.md`](roi_implementation_direction.md): ROI Implementation Direction *(historical: an earlier ROI redesign proposal, not the ROI model that shipped)*
- [`roi_table_direction.md`](roi_table_direction.md): ROI Table Direction *(historical: an earlier ROI redesign proposal, not the ROI model that shipped)*
- [`roi_copy_paste_2026-11-24.md`](roi_copy_paste_2026-11-24.md): ROI copy / paste (2026-11-24)
- [`roi_position_tuning_compass_2026-11-30.md`](roi_position_tuning_compass_2026-11-30.md): ROI position tuning: compass search (built 2026-11-30) *(retired 2026-11-30)*
- [`roi_position_tuning_performance_audit_2026-11-30.md`](roi_position_tuning_performance_audit_2026-11-30.md): ROI position tuning: performance audit (2026-11-30) *(retired 2026-11-30)*
- [`roi_position_tuning_search_study_2026-11-30.md`](roi_position_tuning_search_study_2026-11-30.md): ROI position tuning: can a search replace the full lattice? (2026-11-30) *(retired 2026-11-30)*
- [`roi_shapes_and_linking_plan_2026-11-18.md`](roi_shapes_and_linking_plan_2026-11-18.md): ROI shapes and sample / reference linking: plan (2026-11-18)
- [`roi_table_group_header_paint_2026-11-26.md`](roi_table_group_header_paint_2026-11-26.md): ROI table: group headers painted every step column (2026-11-26)
- [`roi_ignore_design_2026-12-19.md`](roi_ignore_design_2026-12-19.md): ignoring a ROI: grey, left out of every number, kept in the scan (built, uncommitted, unseen by eye)
- [`roi_view_filter_2026-12-19.md`](roi_view_filter_2026-12-19.md): the ROI table's Show filter: hide samples / references / shapes / rim / ignored from the table and every selection (built, uncommitted, unseen by eye)

## Masks

Mask tab tools, mask rows, and the transient scan.

- [`mask_rows_2026-10-16.md`](mask_rows_2026-10-16.md): Mask rows under the Cube and wavelength sliders (2026-10-16)
- [`mask_frame_persistence_2026-12-04.md`](mask_frame_persistence_2026-12-04.md): persistent masks start at a frame (session 1.21); the Mask and ROI Scope buttons show what the frame has and convert it (2026-12-04)
- [`mask_edit_preview_2026-10-29.md`](mask_edit_preview_2026-10-29.md): Mask-tab edit preview, and Threshold / Local contrast Add / Subtract (2026-10-29)
- [`mask_eraser_2026-10-29.md`](mask_eraser_2026-10-29.md): Mask tab: Eraser (2026-10-29; retired 2026-11-16)
- [`manual_edit_retired_and_roi_selection_lock_2026-11-16.md`](manual_edit_retired_and_roi_selection_lock_2026-11-16.md): the Eraser and the "Manual edit" picker retired; the ROI selection lock (2026-11-16)
- [`image_panel_split_investigation_2026-11-15.md`](image_panel_split_investigation_2026-11-15.md): can `panels/image/panel.py` be split, simplified, cleaned up? measurements, five seams ranked, what was done (2026-11-15)
- [`brush_straight_lines_2026-12-23.md`](brush_straight_lines_2026-12-23.md): Selection brush Straight lines kind (click corners, double-click / Enter, Ctrl 15 degrees), shared Enter binding `tools.finish` (2026-12-23)
- [`selection_lock_and_tool_move_2026-11-15.md`](selection_lock_and_tool_move_2026-11-15.md): Selection lock (one level, dimmed outside), Replace / Add / Subtract / Intersect mode button, and the Mask tab's Histogram / Threshold / Local contrast / Morphology / Draw tools moved into the selection toolbar (2026-11-15)
- [`selection_wand_2026-11-14.md`](selection_wand_2026-11-14.md): Selection toolbar beside the image, magic wand (3 methods), Mask tab Add / Subtract selection, undoable mask edits (2026-11-14)
- [`area_selection_tool_2026-10-03.md`](area_selection_tool_2026-10-03.md): Area selection tool (rectangle / lasso) - 2026-10-03
- [`auto_transient_mask_exploration_2026-10-16.md`](auto_transient_mask_exploration_2026-10-16.md): Auto mode for the Mask tab: finding flowing particles ("transients")
- [`auto_transient_scan_and_mask_plan_2026-10-16.md`](auto_transient_scan_and_mask_plan_2026-10-16.md): Plan: "Scan for events" and "Auto mask" in the Mask tab (2026-10-16)
- [`transient_scan_automask_slider_audit_2026-10-17.md`](transient_scan_automask_slider_audit_2026-10-17.md): Audit: transient scan, Auto mask, mask export, sliders (2026-10-17)
- [`ignore_mask_noise_step1_2026-11-24.md`](ignore_mask_noise_step1_2026-11-24.md): Ignore mask and noise, plan step 1 (2026-11-24)

## Image, rotation, chromatic correction and background

What happens to a picture before it is measured.

- [`rotation_fill_regions_audit_2026-10-03.md`](rotation_fill_regions_audit_2026-10-03.md): Rotation-fill regions: how they are made and how every tool treats them (audit, 2026-10-03)
- [`rotation_nan_phase1_inventory_2026-10-03.md`](rotation_nan_phase1_inventory_2026-10-03.md): Rotation fill → NaN: Phase 1 report (removal inventory + NaN audit), 2026-10-03
- [`rotated_zarr_export_interpolation_2026-10-20.md`](rotated_zarr_export_interpolation_2026-10-20.md): Rotated OME-Zarr export: interpolation measurement (2026-10-20)
- [`chromatic_landmark_lab_findings_2026-10-04.md`](chromatic_landmark_lab_findings_2026-10-04.md): Chromatic landmark lab: findings (2026-10-04)
- [`chromatic_stability_check_2026-12-01.md`](chromatic_stability_check_2026-12-01.md): Chromatic stability check: does one correction fit the whole run? (2026-12-01)
- [`background_method_study_2026-10-06.md`](background_method_study_2026-10-06.md): Background estimation: speed vs quality study — 2026-10-06
- [`background_drift_measurement_2026-09.md`](background_drift_measurement_2026-09.md): Does a background estimated once stay valid? — measurement, 2026-09-23
- [`row_banding_artifact_analysis_2026-09.md`](row_banding_artifact_analysis_2026-09.md): Row-banding artifact (rolling shutter × PWM illumination): analysis and proposed fix
- [`image_area_slider_redesign.md`](image_area_slider_redesign.md): Image Area: Cube/Wavelength Slider Redesign (2026-08)
- [`image_layers_2026-11-16.md`](image_layers_2026-11-16.md): Image panel layers (2026-11-16)
- [`position_limits_sensitivity_2026-12-06.md`](position_limits_sensitivity_2026-12-06.md): how much does image movement change ROI signals?
- [`histogram_perf_audit_2026-12-16.md`](histogram_perf_audit_2026-12-16.md): Histogram panel: performance and responsiveness audit
- [`histogram_update_when_ready_2026-12-17.md`](histogram_update_when_ready_2026-12-17.md): Histogram: update when ready, faster counting, "Calm histogram" removed
- [`histogram_value_step_2026-12-16.md`](histogram_value_step_2026-12-16.md): 12-bit data in 16-bit numbers: Histogram bins and the calculations
- [`image_panel_perf_audit_2026-12-16.md`](image_panel_perf_audit_2026-12-16.md): Image panel: display, overlays and rendering, performance audit
- [`image_figure_export_2026-12-19.md`](image_figure_export_2026-12-19.md): Export image with overlays (2026-12-19)
- [`movable_scale_bar_and_legend_2026-12-21.md`](movable_scale_bar_and_legend_2026-12-21.md): Movable scale bar and signal map legend (2026-12-21)

## Window, panels and startup

Layout, ribbons, preferences, and what runs on the GUI thread.

- [`panel_layout_workflow_resizable_2026-10-18.md`](panel_layout_workflow_resizable_2026-10-18.md): Panel layout: Workflow resizable, four columns, Image minimum width (2026-10-18)
- [`ribbon_alignment_and_field_style_2026-10-19.md`](ribbon_alignment_and_field_style_2026-10-19.md): Ribbon alignment and field style (2026-10-19)
- [`scrolling_ribbons_plan_2026-10-24.md`](scrolling_ribbons_plan_2026-10-24.md): Panels narrower than their control rows: scrolling ribbons (analysis, 2026-10-24)
- [`preferences_dialog_2026-10-19.md`](preferences_dialog_2026-10-19.md): Edit -> Preferences (2026-10-19)
- [`refractive_indices_2026-11-12.md`](refractive_indices_2026-11-12.md): RIs.txt import, one RI per solution, session schema 1.7 (2026-11-12)
- [`slider_skip_2026-11-21.md`](slider_skip_2026-11-21.md): the Cube / wavelength sliders obey the slideshow's Skip settings (ignored, dark) when scrolled by hand: steps jump over skipped frames, drags snap to the nearest allowed one, marks still land exactly (2026-11-21)
- [`export_slow_on_exfat_2026-11-20.md`](export_slow_on_exfat_2026-11-20.md): 5 h export ETA on a USB exFAT drive (2 MiB clusters): folder creation = 79 % of the time and 560 GiB on disk; Shard = Cube gives 28 vs 3.9 planes/s; cube layout costs/drawbacks measured; the layout check dialog and per-stage timing built (2026-11-20)
- [`dataset_open_hang_and_status_2026-11-20.md`](dataset_open_hang_and_status_2026-11-20.md): picking the `images` folder hung an hour (`is_file()` per entry, 26 ms each); fixed, plus the "Open dataset" status-bar steps and Cancel (2026-11-20)
- [`dataset_open_freeze_ri_file_2026-12-18.md`](dataset_open_freeze_ri_file_2026-12-18.md): opening a 79,000-file stack froze the window ~30 min (`is_file()` per entry in the RIs.txt look, on the GUI thread); name-first fix + the look is now a status-bar task (2026-12-18)
- [`spectral_correction_2026-11-20.md`](spectral_correction_2026-11-20.md): the measured LCTF passbands: None / Centroid / Full profile, the maths, import, session schema 1.13, measurements, temperature to do (2026-11-20)
- [`workflow_panel_retired_2026-11-11.md`](workflow_panel_retired_2026-11-11.md): Workflow panel removed; File menu + Dataset Manager (2026-11-11)
- [`view_side_ribbon_2026-11-21.md`](view_side_ribbon_2026-11-21.md): The View controls as a column beside the image, right-click menus, order of the groups, the chunk icon; **2026-11-22: the View tab and the Preferences choice are gone, both side ribbons are rails (dock on either side, roll up)**
- [`menu_icons_2026-11-19.md`](menu_icons_2026-11-19.md): Icons in every menu from one table (`panels/menu_icons.py`), Ctrl+G / Ctrl+Shift+G for Group / Ungroup, the "Rectangle size..." entry removed (2026-11-19)
- [`help_tooltips_icons_audit_2026-11-30.md`](help_tooltips_icons_audit_2026-11-30.md): Audit of tooltips, icons and help (LSPRi Evaluation is well covered; acq app and launcher have gaps), and the "?" panel help plus Help -> Getting started built from it (2026-11-30) *(built 2026-11-30, unseen by eye)*
- [`keyboard_shortcut_registry_design_2026-10-30.md`](keyboard_shortcut_registry_design_2026-10-30.md): Keyboard shortcut registry: one table that binds the keys and builds the list (2026-10-30) *(built 2026-10-30)*
- [`startup_gui_thread_audit_2026-10-24.md`](startup_gui_thread_audit_2026-10-24.md): Startup: what runs on the GUI thread (2026-10-24)
- [`startup_time_2026-10-24.md`](startup_time_2026-10-24.md): Startup time, 2026-10-24: 44.7 s -> 7.1 s, and what is left
- [`plan_drag_table_hold_and_move_mode_2026-11-29.md`](plan_drag_table_hold_and_move_mode_2026-11-29.md): Dragging a plan step: why it was slow, and Move mode (2026-11-29)
- [`startup_and_close_2026-11-28.md`](startup_and_close_2026-11-28.md): Startup and close: what the logs show (2026-11-28)
- [`perf_resource_sanity_pass_2026-12-01.md`](perf_resource_sanity_pass_2026-12-01.md): Performance / resource sanity pass: plane cache byte budget (measured), crc32c fallback warning, what was checked and is fine
- [`roi_edit_aftermath_stalls_2026-12-01.md`](roi_edit_aftermath_stalls_2026-12-01.md): stalls after a ROI edit: the scan-check snapshot copied each ROI once per cube (5 s -> 0.26 s), chromatic models stored as runs of cubes (session 47 MB -> 0.3 MB, schema 1.18)

## Sessions, export and OME-Zarr

Saving, loading and exporting data; the zarr crash investigation.

- [`raw_camera_frames_2026-12-03.md`](raw_camera_frames_2026-12-03.md): `RawImage_N.raw` runs as a dataset: file layout, which file is which wavelength, why times come from `ElapsedSeconds`, what is skipped or refused (2026-12-03)
- [`session_autosave_blocking_analysis_2026-10-17.md`](session_autosave_blocking_analysis_2026-10-17.md): Session autosave freezes the GUI with hundreds of masks (analysis, 2026-10-17)
- [`session_write_cost_2026-10-21.md`](session_write_cost_2026-10-21.md): The 11-second session write (2026-10-21)
- [`session_load_off_gui_thread_2026-10-22.md`](session_load_off_gui_thread_2026-10-22.md): Session load off the GUI thread, and a faster session carry (2026-10-22)
- [`packages_2026-12-15.md`](packages_2026-12-15.md): Session package, dataset package and session import (2026-12-15)
- [`session_parts_import_design_2026-12-22.md`](session_parts_import_design_2026-12-22.md): File > Import > Session Parts...: chosen parts (ROIs, rotation / crop, mask, chromatic, settings) of another session into the open session or a new one, with Preview (Keep / Revert), undo, backup and record (2026-12-22)
- [`session_carry_export_2026-10-22.md`](session_carry_export_2026-10-22.md): Session carried along with the OME-Zarr export (2026-10-22)
- [`export_speed_2026-10-22.md`](export_speed_2026-10-22.md): OME-Zarr export speed (2026-10-22)
- [`zarr_chunk_planner_2026-10-19.md`](zarr_chunk_planner_2026-10-19.md): OME-Zarr chunk planner (2026-10-19)
- [`ome_zarr_reexport_and_experimental_data_2026-09.md`](ome_zarr_reexport_and_experimental_data_2026-09.md): OME-Zarr re-export bug + `Experimental_data/` metadata copy (2026-09-27)
- [`imaging_measurement_export_format.md`](imaging_measurement_export_format.md): Imaging Measurement Export/Backup Format
- [`measurement_backup_performance_and_crash_recovery.md`](measurement_backup_performance_and_crash_recovery.md): Measurement backup: crash recovery, the "gets slower over time" investigation, and batched writes
- [`tiff_vs_ome_zarr_read_benchmark.md`](tiff_vs_ome_zarr_read_benchmark.md): TIFF stack vs. OME-Zarr read benchmark: is chunking really the dominant cost?
- [`qthreadpool_zarr_crash_investigation.md`](qthreadpool_zarr_crash_investigation.md): QThreadPool + zarr: root-causing the STATUS_HEAP_CORRUPTION crash, and the fix

## Performance investigations

Measurements of where time or memory went.

- [`scan_time_lbl_zarr_and_background_flatten_2026-12-23.md`](scan_time_lbl_zarr_and_background_flatten_2026-12-23.md): why the 2,921-cube LbL zarr scan took 23.5 min (background flatten + 1,944 ROIs, not rotation) and a bit-identical 15 % faster flatten (2026-12-23)
- [`image_refresh_performance_analysis_2026-10-11.md`](image_refresh_performance_analysis_2026-10-11.md): Image panel refresh performance analysis (2026-10-11)
- [`play_fast_picture_2026-10-21.md`](play_fast_picture_2026-10-21.md): Play: fast grey picture (2026-10-21)
- [`play_prep_cost_2026-10-21.md`](play_prep_cost_2026-10-21.md): Play at 12-15 frames/s instead of 20-25 (2026-10-21)
- [`testing7_playback_analysis_2026-10-14.md`](testing7_playback_analysis_2026-10-14.md): Slideshow preview test `testing7` - analysis (2026-10-14)
- [`bulk_analysis_performance_investigation.md`](bulk_analysis_performance_investigation.md): Bulk analysis performance investigation: "Start analysis" slowness
- [`roi_table_column_selection_2026-11-26.md`](roi_table_column_selection_2026-11-26.md): ROI table column selection (click header, Ctrl / Shift), sort moved to the header's left end; step columns and the Sensorgram plan bar share one selection
- [`recent_and_find_sessions_2026-12-03.md`](recent_and_find_sessions_2026-12-03.md): File -> Session -> Recent Sessions (last ten, any dataset) and Find Sessions (search a folder tree, session summaries): what was built and decided
- [`roi_table_column_plot_proposal_2026-12-03.md`](roi_table_column_plot_proposal_2026-12-03.md): the ROI table's column plot (selected columns as points / lines or histogram; session 1.20): what was built, what was not
- [`matlab_image_analysis_comparison_2026-12-03.md`](matlab_image_analysis_comparison_2026-12-03.md): `ImageAnalysisGUI_V24.m` compared with our methods; inflection point not adopted, image motion in the example frames open
- [`roi_table_performance_2026-11-19.md`](roi_table_performance_2026-11-19.md): ROI / Group table performance: selection 15 x, rebuild 6-10 x faster (in-place update, `selectedRows` cost), pixel-identical; `tools/roi_table_timing.py`
- [`live_preview_analysis_slowdown_investigation.md`](live_preview_analysis_slowdown_investigation.md): "Live" preview slows down "Start analysis" - root cause (2026-09, not yet fixed)
- [`roi_mask_cache_memory_investigation.md`](roi_mask_cache_memory_investigation.md): "Start analysis" RAM ballooning to several GB - root cause and fix (2026-09)
- [`roi_resize_drag_cost_2026-11-19.md`](roi_resize_drag_cost_2026-11-19.md): ROI resize drag: cost per step grows with the total ROI count (options, not built); lag after a stop = ROI table rebuild mid-drag (fixed) (2026-11-19)
- [`image_panel_test_crash_status_2026-10-11.md`](image_panel_test_crash_status_2026-10-11.md): Image-panel test crash: status as of 2026-10-11
- [`play_diagnosis_2026-11-11.md`](play_diagnosis_2026-11-11.md): Play on a 4K monitor: what slows the slideshow (2026-11-11)
- [`play_pixmap_cache_2026-11-11.md`](play_pixmap_cache_2026-11-11.md): Play at 4-5 fps: Qt pixmap cache too small (2026-11-11)
- [`reorder_redraw_cost_2026-11-22.md`](reorder_redraw_cost_2026-11-22.md): Cost of re-ordering the plots (legend order, draw order, legend corner), 2026-11-22
- [`roi_table_scroll_paint_2026-12-27.md`](roi_table_scroll_paint_2026-12-27.md): ROI table scrolling moves pixels and draws only what comes into view (wheel notch 45-55 -> ~18 ms), hover draws two rows, LbL steps kept per plan (Ctrl+A) (2026-12-27)
- [`settings_write_off_gui_thread_2026-12-27.md`](settings_write_off_gui_thread_2026-12-27.md): The app settings file is written on a thread of its own (launch stalls of 0.4-1.0 s while the dataset reopened; GUI thread per save now ~0.6 ms) (2026-12-27)
- [`hit_test_reach_prefilter_2026-12-27.md`](hit_test_reach_prefilter_2026-12-27.md): Image click and hover ask the exact region test only of the ROIs that can reach the pointer (roi_at 519 -> 8 ms, hit_test with all selected 209 -> 1.8 ms at 3,754 ROIs); the mask cache is not what slows wavelength Play (2026-12-27)
- [`roi_overlay_redraw_speed_2026-12-27.md`](roi_overlay_redraw_speed_2026-12-27.md): ROI overlay redraw 291 -> 65-76 ms at 3,754 ROIs, same drawing (links kept as index pairs, ring fill from one array) (2026-12-27)
- [`step_columns_groups_once_2026-12-27.md`](step_columns_groups_once_2026-12-27.md): step columns with 136 groups 18.1 -> 2.5 s: each trace processed once, group step values in one batch (differences <= 8.9e-16) (2026-12-27)
- [`spectra_template_reference_rows_2026-12-27.md`](spectra_template_reference_rows_2026-12-27.md): template shift: each ROI's reference spectrum read from the reference cubes alone (Spectra first preparation 11.6 -> 3.2 s at 1,996 ROIs; rounding-level changes) (2026-12-27)
- [`display_scan_pairing_threads_2026-12-28.md`](display_scan_pairing_threads_2026-12-28.md): start-up pairing of the LbL scan 27 -> 12.9 s: one pairing plan per file, masked counts pooled only where non-zero, blocks paired on 2 threads while the next is read; view bit for bit the same (2026-12-28)
- [`roi_label_bitmaps_2026-12-28.md`](roi_label_bitmaps_2026-12-28.md): ROI labels on / off on 3,754 ROIs: bitmap cache now holds every label (repaint 480 -> 26 ms); bitmaps made together, text once and the halo by image compositing (first paint 470 -> 155 ms, same pixels at 100 / 200 %, halo rounded to whole screen pixels at uneven scaling) (2026-12-28)
- [`sensorgram_redraw_cost_2026-12-28.md`](sensorgram_redraw_cost_2026-12-28.md): Sensorgram redraw at 136 lines: plan-bar levels only where read, legend rows kept, LbL / S_bulk window items kept between redraws (show_series 236 -> 62 ms, LbL window 767 -> 463 ms) (2026-12-28)
- [`roi_staleness_lookups_2026-12-27.md`](roi_staleness_lookups_2026-12-27.md): Out-of-date marks answered from lookups, so Spectra / Sensorgram with thousands of ROIs no longer stall on them (stale_rois for 2,000 ROIs: 0.7-2.3 s -> ~1 ms) (2026-12-27)
- [`snapshot_source_cost_2026-11-23.md`](snapshot_source_cost_2026-11-23.md): The freeze after "Add selection to the mask" (2026-11-23)
- [`plot_window_line_width_cost_2026-12-28.md`](plot_window_line_width_cost_2026-12-28.md): LbL / S_bulk / column plot windows start with 1 px lines (136 LbL lines: wheel notch 574 -> 121 ms) and draw a chosen wider solid line in segments (574 -> 349 ms at 1.5 px); the "tickValues" stall explained; LbL redraw 207 -> 131 ms (same pen objects for point items, points reused for unchanged numbers) (2026-12-28)
- [`spectra_broken_line_cost_2026-12-28.md`](spectra_broken_line_cost_2026-12-28.md): Spectra dashed / dotted lines drawn 1 px with longer patterns (1,996 ROIs dotted: repaint 2,290 -> 320 ms); why a wider broken line is ~30x slower in Qt (every dash its own polygon); the old 1.5 px look kept as a View-menu option (2026-12-28)
- [`spectra_merged_drawing_2026-12-27.md`](spectra_merged_drawing_2026-12-27.md): Spectra above 50 ROIs drawn one item per colour (2,000 ROIs: 11.7 s -> 0.5 s), SVG still one object per ROI, layered SVG writer no longer quadratic (2026-12-27)
- [`spectra_sensorgram_draw_cost_2026-11-02.md`](spectra_sensorgram_draw_cost_2026-11-02.md): Spectra / Sensorgram draw cost, and what is left in the Image panel (2026-11-02)
- [`startup_time_2026-11-11.md`](startup_time_2026-11-11.md): Startup time, 2026-11-11: where it goes, two fixes
- [`voigt_fit_and_analysis_speedups_2026-11-02.md`](voigt_fit_and_analysis_speedups_2026-11-02.md): Voigt fit and analysis speed-ups (2026-11-02/03)

## Other

Not sorted into a topic yet.

- [`plim_comparison_notes.md`](plim_comparison_notes.md): plim comparison notes for LSPR imaging evaluation
