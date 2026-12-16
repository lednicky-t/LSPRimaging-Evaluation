"""``ChromaticModule``: the chromatic correction's landmarks, its fitted models and its on / off switch.

**What it owns:** ``ChromaticSettings`` (`model.py`), the landmarks (keyed ``(landmark_id, cube, wavelength_nm)``) and the fits as a
`ModelTable` (one model per wavelength and run of cubes, `model_table.py`). The math is in the sibling files: ``affine.py`` (fit and apply a
matrix to points), ``warp.py`` (apply one to pixels) and ``wavelength_interpolation.py`` (fit at sampled wavelengths, interpolate the rest).

**What it exposes:** ``affine_for`` / ``affine_between`` / ``warp_mask*`` (gated by the switch: the identity while the correction is off;
``fitted_affine_for`` is the ungated query, for drawing the fit). Other modules do not call these directly any more: transforms come from
`image_tools/corrections/` ``CorrectionsModule``, which adds the optional position correction (2026-12-06). Emits
``chromatic_model_changed`` (:class:`~.model.ChromaticModelChange`; its ``reason`` says what changed).

**Commands** (each one undo step): ``apply_automatic_result`` (the Corrections tab's Run: ``start_workflow`` + ``replace_landmarks`` +
``refit`` + switch on, all-or-nothing), ``set_correction_enabled`` (the wand), ``clear_correction`` (Clear), ``follow_geometry`` (a
rotate / flip / crop re-expresses fits, landmarks and the stored search area), and ``restore_state`` (a session; not undo-tracked).
``refit`` fits one model per *wavelength*, from landmarks on the reference cube, and applies it to every cube: one static correction
for the whole run (the Corrections tab's "why" note; `stability.py` checks it).

History: built 2026-09-21 from the original app's ``gui/chromatic_controller.py`` (`docs/rewrite_build_log_2026-09.md`). The manual
landmark editing and the search-rectangle commands of the original app (``add_landmark``, ``remove_landmark``, ``clear_landmarks``,
``set_grid_bounds``, ``clear_grid_bounds``) were removed 2026-12-16: nothing called them since automatic Run replaced manual marking
(`docs/corrections_tab_audit_2026-12-16.md` C2). ``chromatic_grid_bounds`` stays in the settings: session files hold it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal

from ...diagnostics import instrumented
from ...undo import FunctionCommand, undo_manager
from . import affine, warp, wavelength_interpolation
from .model import (
    ChromaticLandmarkObservation,
    ChromaticModelChange,
    ChromaticSettings,
    ChromaticTransformModel,
    GridBoundsDefinition,
)
from .model_table import ModelTable


class ChromaticModule(QObject):
    """Owns chromatic-correction landmarks and one fitted
    :class:`ChromaticTransformModel` per (spectral_cube_index, wavelength_nm)
    - ported from the current app's ``window._state.chromatic_models`` list
    (``gui/chromatic_controller.py``), which is genuinely one model per
    image, not one global model."""

    chromatic_model_changed = pyqtSignal(ChromaticModelChange)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._settings = ChromaticSettings()
        # The fitted models as runs of cubes (`model_table.py`, 2026-12-01): one fit per wavelength is one entry, not one record per frame (69,030 on a large dataset).
        # Immutable: an edit replaces it, so an undo snapshot is the object itself.
        self._fits = ModelTable()
        # Keyed by (landmark_id, spectral_cube_index, wavelength_nm): one entry per landmark and frame, found without a scan.
        self._landmarks: dict[tuple[int, int, float], ChromaticLandmarkObservation] = {}

    # -- query interface ------------------------------------------------

    def landmarks(self) -> tuple[ChromaticLandmarkObservation, ...]:
        return tuple(self._landmarks.values())

    def models(self) -> tuple[ChromaticTransformModel, ...]:
        """Every fitted per-image model, ordered by `(cube, wavelength)` -
        for session persistence (added 2026-09-23). Deterministic ordering
        so saving an unchanged session twice produces an identical file.

        `affine_for()` stays the way *other modules* get at a transform;
        this is for whoever needs the records themselves (rmse, scores,
        tile counts) rather than one matrix.

        **Makes one record per frame again** (69,030 on a 2,655-cube dataset,
        ~0.4 s): for tests and tools. The session, the carry and every
        per-edit question use `model_table()`, which is the stored form."""
        return tuple(self._fits.records())

    def model_table(self) -> ModelTable:
        """The fitted models as stored: one entry per run of cubes with identical numbers (26 for a 2,655-cube dataset with 26 wavelengths).
        Immutable and cheap to ask for; what the session saves."""
        return self._fits

    def landmarks_for_image(self, image_key: tuple[int, float]) -> tuple[ChromaticLandmarkObservation, ...]:
        cube_index, wavelength_nm = int(image_key[0]), float(image_key[1])
        return tuple(
            mark
            for mark in self._landmarks.values()
            if mark.spectral_cube_index == cube_index and mark.wavelength_nm == wavelength_nm
        )

    @property
    def has_fitted_models(self) -> bool:
        """Whether anything is fitted at all, without building the list. `models()` sorts every key and copies the
        records - 8478 of them in a 314-cube session - which is far too much for a question asked on every ROI
        edit (2026-10-21: Auto crop's readiness check did exactly that and cost 300 ms per drag sample)."""
        return bool(self._fits)

    def fitted_affines(self) -> list[np.ndarray] | None:
        """Each fit's 2x3 affine - **one per run of cubes** (26 on a 2,655-cube dataset, not one per frame) - or ``None`` when the correction is
        off or nothing is fitted - the one place that rule lives, for callers that need to know how far the correction can move a point (the ROI
        read boxes of the export's chunk layout and of Auto crop; `chunk_plan.affine_reach` takes a maximum over them, so a fit repeated for
        2,655 cubes counted once gives the same answer). Ask `has_fitted_models` instead when a yes/no answer will do."""
        if not (bool(self._settings.chromatic_correction_enabled) and self._fits):
            return None
        return [np.asarray(model.affine_matrix, dtype=np.float64)[:2, :3] for model in self._fits.distinct_models()]

    def settings(self) -> ChromaticSettings:
        """A defensive copy - the caller's own; mutating it has no effect
        on this module's state, since command methods are the only way to
        change it (same guarantee `GeometryModule.settings()` makes,
        including the nested-dataclass copy `chromatic_grid_bounds` needs,
        the same reason `GeometrySettings.crop` needs one)."""
        return replace(self._settings, chromatic_grid_bounds=replace(self._settings.chromatic_grid_bounds))

    # -- the only public surface other modules may call ---------------------

    def affine_for(self, image_key: tuple[int, float]) -> np.ndarray:
        """Return ``image_key``'s affine matrix, or the identity matrix if
        no model has been fitted for it yet - e.g. the reference wavelength,
        which by definition needs no correction - **or if the correction is
        switched off** (``settings().chromatic_correction_enabled`` False).
        Gated since 2026-10-04, when the Chromatic Corrections tab added the
        "Apply correction" toggle: the open question in the module docstring
        is resolved in favour of the gated behaviour, so the toggle really
        turns the correction off for every consumer (ROI display, analysis,
        masks) at once. ``affine_between`` inherits it."""
        if not self._settings.chromatic_correction_enabled:
            return affine.identity_affine_matrix()
        return self.fitted_affine_for(image_key)

    def fitted_affine_for(self, image_key: tuple[int, float]) -> np.ndarray:
        """The fitted model's matrix whether or not the correction is
        switched on (identity if none was fitted). For display of the fit
        itself (landmark overlay); anything that *applies* the correction
        must use `affine_for`."""
        cube_index, wavelength_nm = int(image_key[0]), float(image_key[1])
        run = self._fits.run_at(cube_index, wavelength_nm)
        if run is None:
            return affine.identity_affine_matrix()
        return np.asarray(run.model.affine_matrix, dtype=np.float64)

    def warp_mask(self, mask: np.ndarray, image_key: tuple[int, float]) -> np.ndarray:
        return warp.warp_boolean_mask_affine(mask, self.affine_for(image_key))

    def affine_between(self, from_key: tuple[int, float], to_key: tuple[int, float]) -> np.ndarray:
        """The matrix mapping something authored in `from_key`'s geometry
        into `to_key`'s geometry - the general case `affine_for()` is a
        special case of (`affine_for(K)` == `affine_between(reference_key,
        K)`). Undoes `from_key`'s mapping back to reference space, then
        applies `to_key`'s mapping forward - the same pivot-through-the-
        reference composition the old app's wavelength-interpolation code
        already uses to re-express a transform relative to a different
        anchor wavelength (`compose_affine_matrices(anchor_to_target,
        reference_to_anchor)`, see `refit()`'s docstring)."""
        if from_key == to_key:
            # Avoid M @ invert(M) float noise for a very common case -
            # warping something to the exact frame it was authored at.
            return affine.identity_affine_matrix()
        return affine.compose_affine_matrices(
            self.affine_for(to_key),
            affine.invert_affine_matrix(self.affine_for(from_key)),
        )

    def affine_between_memo(self) -> Callable[[tuple[int, float], tuple[int, float]], np.ndarray]:
        """A function that answers exactly what `affine_between` answers (same numbers to the last bit), for **one synchronous
        loop over many frames** (the scan's snapshot asks it once per frame: 69,029 times on a 2,655 x 27 dataset).

        `affine_between` inverts `from_key`'s matrix and composes with `to_key`'s on every call. In that loop the authored frame is
        the same for nearly every call, and many frames share one matrix, so this keeps (a) the inverse of each `from_key` and (b) the
        composed result per (`from_key`, bytes of the `to_key` matrix), both made by the very same two functions: 3.9 s -> see
        `docs/snapshot_source_cost_2026-11-23.md`. **Throw the function away after the loop**: it does not notice a change of the
        models or of the "Apply correction" switch. The arrays it returns are shared and read-only; copy before changing one."""
        inverses: dict[tuple[int, float], np.ndarray] = {}
        composed: dict[tuple[tuple[int, float], bytes], np.ndarray] = {}

        def between(from_key: tuple[int, float], to_key: tuple[int, float]) -> np.ndarray:
            if from_key == to_key:
                return affine.identity_affine_matrix()
            to_matrix = self.affine_for(to_key)
            memo_key = (from_key, np.ascontiguousarray(to_matrix, dtype=np.float64).tobytes())
            result = composed.get(memo_key)
            if result is None:
                inverse = inverses.get(from_key)
                if inverse is None:
                    inverse = inverses[from_key] = affine.invert_affine_matrix(self.affine_for(from_key))
                result = affine.compose_affine_matrices(to_matrix, inverse)
                result.flags.writeable = False
                composed[memo_key] = result
            return result

        return between

    def warp_mask_between(self, mask: np.ndarray, from_key: tuple[int, float], to_key: tuple[int, float]) -> np.ndarray:
        """Like `warp_mask()`, but for a mask authored at an arbitrary
        `from_key` rather than always the reference frame."""
        return warp.warp_boolean_mask_affine(mask, self.affine_between(from_key, to_key))

    # -- session restore ------------------------------------------------

    @instrumented("ChromaticModule.restore_state")
    def restore_state(
        self,
        settings: ChromaticSettings,
        models: ModelTable | tuple[ChromaticTransformModel, ...],
        landmarks: tuple[ChromaticLandmarkObservation, ...],
    ) -> None:
        """Replace settings, fitted models and landmarks as a session load
        - not undo-tracked, but emits, for the reasons
        `GeometryModule.restore_settings` documents.

        ``models`` is the session's `ModelTable`, or one record per frame
        (tests, an old file's list), which is turned into runs. Landmarks are
        re-keyed from the restored records rather than trusting any stored
        key, so the in-memory keying stays this module's own business
        regardless of how a file happened to order things. No id
        counter to advance: unlike `RoiToolbox`, this module never mints a
        `landmark_id`: the ids come with the observations."""
        self._settings = replace(settings, chromatic_grid_bounds=replace(settings.chromatic_grid_bounds))
        self._fits = ModelTable.of(models)
        self._landmarks = {
            (int(mark.landmark_id), int(mark.spectral_cube_index), float(mark.wavelength_nm)): mark
            for mark in landmarks
        }
        self.chromatic_model_changed.emit(ChromaticModelChange(reason="session_restored"))

    # -- settings commands ----------------------------------------------

    def _model_snapshot(self) -> tuple[ModelTable, bool]:
        """A read-only snapshot of `self._fits`/`chromatic_correction_
        enabled` - never mutates. Every landmark-editing command below
        takes this snapshot *before* checking for a no-op, then only
        mutates from inside its own `apply()`/`revert()` closures (the
        same convention every other command in this codebase follows -
        see `RoiToolbox.delete_rois()`). The table is immutable, so the
        snapshot is the table itself (it used to be a copy of a 69,030-entry dict)."""
        return self._fits, self._settings.chromatic_correction_enabled

    def _clear_models(self) -> None:
        self._fits = ModelTable()
        self._settings.chromatic_correction_enabled = False

    def _restore_models(self, old_models: ModelTable, old_correction_enabled: bool) -> None:
        self._fits = old_models
        self._settings.chromatic_correction_enabled = old_correction_enabled

    @instrumented("ChromaticModule.replace_landmarks")
    def replace_landmarks(self, observations: list[ChromaticLandmarkObservation]) -> None:
        """Replace the whole landmark set in one step (automatic detection
        produces hundreds of observations at once: one undo entry and one
        signal, not one per point). Clears every fitted
        model and disables the correction, like every landmark edit. One
        undo entry ("Chromatic landmarks"), one signal."""
        new_landmarks = {
            (int(o.landmark_id), int(o.spectral_cube_index), float(o.wavelength_nm)): replace(
                o,
                landmark_id=int(o.landmark_id),
                spectral_cube_index=int(o.spectral_cube_index),
                wavelength_nm=float(o.wavelength_nm),
            )
            for o in observations
        }
        old_landmarks = dict(self._landmarks)
        old_models, old_correction_enabled = self._model_snapshot()

        def apply() -> None:
            self._landmarks = dict(new_landmarks)
            self._clear_models()
            self.chromatic_model_changed.emit(ChromaticModelChange(reason="landmarks_changed"))

        def revert() -> None:
            self._landmarks = dict(old_landmarks)
            self._restore_models(old_models, old_correction_enabled)
            self.chromatic_model_changed.emit(ChromaticModelChange(reason="landmarks_changed"))

        apply()
        undo_manager.push(FunctionCommand("Chromatic landmarks", undo_fn=revert, redo_fn=apply))

    @instrumented("ChromaticModule.follow_geometry")
    def follow_geometry(self, change_xy: np.ndarray, processed_shape: tuple[int, int]) -> bool:
        """Re-express the fits, the landmarks and the search area for a rotation, flip or crop that just happened (2026-12-16, maintainer
        decision; `docs/image_tools_tab_audit_2026-12-16.md`, "Chromatic fit after a geometry edit").

        ``change_xy`` is the 2x3 map from the old processed space to the new one (`transform.combined_geometry_affine_xy`), the same map
        the ROIs move by. A fit ``A`` (reference-wavelength pixel -> wavelength pixel) becomes ``G A G^-1``: the same physical map, written
        in the new pixel coordinates. Exact algebra, nothing is resampled or refitted; before this a fit kept after a flip put the ROIs up
        to 1.9 px off at 470 nm on the LbL session, and a deep crop (scale - 1) x the crop origin. ``global_shift_*`` stay the matrix's
        translation, as `refit` writes them. Landmarks move like points. The search area keeps its size, its centre follows, and it is
        kept inside ``processed_shape`` (the new image, height x width), as the crop does.

        No fitting, no landmark set change: the correction stays on or off as it was. One undo entry, meant to be pushed inside the
        geometry edit's own step (`RoiGeometrySync` calls this). Returns whether anything was stored to move."""
        g = np.vstack([np.asarray(change_xy, dtype=np.float64)[:2, :3], [0.0, 0.0, 1.0]])
        g_inverse = np.linalg.inv(g)
        grid = self._settings.chromatic_grid_bounds
        if not self._fits and not self._landmarks and not grid.enabled:
            return False

        def conjugated(model: ChromaticTransformModel) -> ChromaticTransformModel:
            a = np.vstack([np.asarray(model.affine_matrix, dtype=np.float64)[:2, :3], [0.0, 0.0, 1.0]])
            matrix = (g @ a @ g_inverse)[:2, :3]
            return replace(
                model, affine_matrix=[[float(v) for v in row] for row in matrix],
                global_shift_x_px=float(matrix[0, 2]), global_shift_y_px=float(matrix[1, 2]),
            )

        def moved(mark: ChromaticLandmarkObservation) -> ChromaticLandmarkObservation:
            x, y = g[:2, :2] @ (float(mark.x_px), float(mark.y_px)) + g[:2, 2]
            return replace(mark, x_px=float(x), y_px=float(y))

        old = (self._fits, dict(self._landmarks), replace(grid))
        new_fits = self._fits.mapped(conjugated) if self._fits else self._fits
        new_landmarks = {key: moved(mark) for key, mark in self._landmarks.items()}
        new_grid = _grid_following(grid, g, processed_shape)

        def write(state: tuple) -> None:
            self._fits, landmarks, grid_bounds = state
            self._landmarks = dict(landmarks)
            self._settings.chromatic_grid_bounds = replace(grid_bounds)
            self.chromatic_model_changed.emit(ChromaticModelChange(reason="geometry_followed"))

        new = (new_fits, new_landmarks, new_grid)
        write(new)
        undo_manager.push(FunctionCommand("Move chromatic correction", undo_fn=lambda: write(old), redo_fn=lambda: write(new)))
        return True

    @instrumented("ChromaticModule.set_correction_enabled")
    def set_correction_enabled(self, enabled: bool) -> None:
        """Turn the chromatic correction on or off (``affine_for`` and
        everything built on it then returns the identity when off). A
        no-op if unchanged; undo-tracked ("Chromatic correction on/off")."""
        enabled = bool(enabled)
        old = self._settings.chromatic_correction_enabled
        if enabled == old:
            return

        def apply() -> None:
            self._settings.chromatic_correction_enabled = enabled
            self.chromatic_model_changed.emit(ChromaticModelChange(reason="correction_toggled"))

        def revert() -> None:
            self._settings.chromatic_correction_enabled = old
            self.chromatic_model_changed.emit(ChromaticModelChange(reason="correction_toggled"))

        apply()
        undo_manager.push(FunctionCommand("Chromatic correction on/off", undo_fn=revert, redo_fn=apply))

    @instrumented("ChromaticModule.apply_automatic_result")
    def apply_automatic_result(
        self,
        *,
        sample_image_count: int,
        reference_key: tuple[int, float],
        observations: list[ChromaticLandmarkObservation],
        image_keys: list[tuple[int, float]],
        model_keys: list[tuple[int, float]] | None = None,
    ) -> None:
        """Install an automatic detection result in one step: start a fresh
        workflow (settings + wipe), set the landmarks, fit every model, and
        turn the correction on. All-or-nothing: if the fit raises
        (`ValueError`, e.g. incomplete landmarks) the previous landmarks,
        models and settings are restored and nothing is left on the undo
        stack. One undo entry ("Automatic chromatic correction") on success.

        Takes already-resolved values like every command here; the
        landmark ids must be `1..N` (that is what `refit` expects), present
        at every wavelength `sample_wavelengths_for_cube` names. ``model_keys``: the frames that get a model (default ``image_keys``);
        see `refit`."""
        feature_count = len({int(o.landmark_id) for o in observations})
        saved_settings = replace(self._settings, chromatic_grid_bounds=replace(self._settings.chromatic_grid_bounds))
        saved_landmarks = dict(self._landmarks)
        saved_models = self._fits
        undo_manager.begin_batch("Automatic chromatic correction")
        try:
            self.start_workflow(
                sample_image_count=sample_image_count,
                feature_count=feature_count,
                reference_spectral_cube_index=int(reference_key[0]),
                reference_wavelength_nm=float(reference_key[1]),
            )
            self.replace_landmarks(observations)
            self.refit(image_keys, reference_key, model_keys=model_keys)
            self.set_correction_enabled(True)
        except Exception:
            undo_manager.cancel_batch()
            self._settings = saved_settings
            self._landmarks = saved_landmarks
            self._fits = saved_models
            self.chromatic_model_changed.emit(ChromaticModelChange(reason="refit"))
            raise
        undo_manager.end_batch()

    @instrumented("ChromaticModule.clear_correction")
    def clear_correction(self) -> None:
        """The Corrections tab's Clear: drop every landmark **and** every fitted model, and switch the correction off, as one undo step
        ("Clear chromatic correction"). `clear_landmarks` alone left the models in place when there were no landmarks (audit 2026-12-16 B7),
        and the wand could switch the "cleared" correction back on. A no-op when there is nothing to clear and the correction is off."""
        if not self._landmarks and not self._fits and not self._settings.chromatic_correction_enabled:
            return
        old_landmarks = dict(self._landmarks)
        old_models, old_correction_enabled = self._model_snapshot()

        def apply() -> None:
            self._landmarks = {}
            self._clear_models()
            self.chromatic_model_changed.emit(ChromaticModelChange(reason="landmarks_changed"))

        def revert() -> None:
            self._landmarks = dict(old_landmarks)
            self._restore_models(old_models, old_correction_enabled)
            self.chromatic_model_changed.emit(ChromaticModelChange(reason="landmarks_changed"))

        apply()
        undo_manager.push(FunctionCommand("Clear chromatic correction", undo_fn=revert, redo_fn=apply))

    def sample_wavelengths_for_cube(self, wavelengths_nm: list[float]) -> list[float]:
        """Which of `wavelengths_nm` (the reference cube's own available
        wavelengths) should be landmark-marked before calling `refit()` -
        matches `refit()`'s own internal sampling exactly
        (`wavelength_interpolation.sampled_wavelengths`), so a caller can
        prompt for the right set before attempting a fit. 0 nm
        (broadband/no-filter) is dropped, matching the old app's
        `candidate_chromatic_wavelengths` - the UI never lets the user mark
        landmarks on it."""
        candidates = sorted({float(w) for w in wavelengths_nm if float(w) != 0.0})  # 0.0 = the dark frame (`dataset.model.DARK_FRAME_WAVELENGTH_NM`; this layer may not import it)
        return wavelength_interpolation.sampled_wavelengths(candidates, self._settings.chromatic_sample_image_count)

    @instrumented("ChromaticModule.refit")
    def refit(
        self, image_keys: list[tuple[int, float]], reference_key: tuple[int, float], *, model_keys: list[tuple[int, float]] | None = None,
    ) -> None:
        """Refit every `(cube, wavelength)` model in `image_keys` from the
        current landmark set, anchored on `reference_key`. Uses this
        module's own `chromatic_sample_image_count`/`chromatic_feature_
        count`/`chromatic_landmark_model` settings - the wavelength-
        interpolation math itself lives in `wavelength_interpolation.py`
        (extracted from the old app's `_estimate_chromatic_models_task`'s
        `landmark_radial` branch as part of building this method, not
        speculatively beforehand).

        Matches the old app's exact cube-broadcasting behavior: a
        transform is fit once per unique *wavelength* (from landmarks
        marked on `reference_key`'s cube only), then applied identically
        to every cube in `image_keys` at that wavelength - chromatic
        models don't vary by cube today, only by wavelength (per the
        mask/ROI design conversation's own conclusion: per-cube variation
        for chromatic transforms is a later, lower-priority extension, not
        this pass).

        Does **not** enable `chromatic_correction_enabled` - matches the
        old app's `_on_models_ready`, which explicitly turns the toggle
        off after every (re)fit, requiring the user to separately turn
        correction on. Raises `ValueError` (propagated from
        `wavelength_interpolation.fit_wavelength_transforms`) if the
        current landmarks aren't complete enough to fit - the caller's job
        to catch and display, same convention as `GeometryModule.
        apply_measurement_calibration`'s guards. Undo-tracked (old app:
        `"Chromatic correction"`, pushed before its worker dispatch).

        ``model_keys`` (2026-12-16, `docs/corrections_tab_audit_2026-12-16.md` B6): the frames that get a model, when they are more than
        ``image_keys`` (whose reference-cube entries name the wavelengths the landmarks were followed on). The Run passes every non-dark
        frame, ignored ones included: a frame ignored at Run time and un-ignored later had no model, i.e. no correction at all. A wavelength
        outside the followed ones takes the nearest followed wavelength's correction (`np.interp` holds the end values)."""
        reference_cube, reference_wavelength = int(reference_key[0]), float(reference_key[1])
        landmarks_by_wavelength: dict[float, dict[int, tuple[float, float]]] = {}
        for mark in self._landmarks.values():
            if mark.spectral_cube_index != reference_cube:
                continue
            landmarks_by_wavelength.setdefault(mark.wavelength_nm, {})[mark.landmark_id] = (mark.x_px, mark.y_px)

        feature_count = max(int(self._settings.chromatic_feature_count), 1)
        expected_feature_ids = list(range(1, feature_count + 1))
        reference_cube_wavelengths = [float(w) for cube_index, w in image_keys if int(cube_index) == reference_cube]
        sample_wls = self.sample_wavelengths_for_cube(reference_cube_wavelengths)
        model_keys = list(image_keys) if model_keys is None else list(model_keys)
        target_wavelengths = sorted({float(wavelength_nm) for _cube_index, wavelength_nm in model_keys})
        use_similarity = self._settings.chromatic_landmark_model == "similarity"

        fitted = wavelength_interpolation.fit_wavelength_transforms(
            landmarks_by_wavelength,
            sample_wls,
            expected_feature_ids,
            reference_wavelength,
            target_wavelengths,
            use_similarity=use_similarity,
        )
        model_kind = "landmark_similarity" if use_similarity else "landmark_affine"

        # One fit per wavelength, so one record per wavelength and stretch of consecutive cubes (`ModelTable.from_fit`), not one per frame.
        cubes_by_wavelength: dict[float, list[int]] = {}
        for cube_index, wavelength_nm in model_keys:
            cubes_by_wavelength.setdefault(float(wavelength_nm), []).append(int(cube_index))

        def make_model(wavelength_nm: float, first_cube: int) -> ChromaticTransformModel:
            matrix, rmse, feature_count_for_wavelength = fitted[wavelength_nm]
            return ChromaticTransformModel(
                spectral_cube_index=first_cube,
                wavelength_nm=wavelength_nm,
                model_kind=model_kind,
                affine_matrix=[[float(value) for value in row] for row in matrix.tolist()],
                global_shift_x_px=float(matrix[0, 2]),
                global_shift_y_px=float(matrix[1, 2]),
                rmse_px=rmse,
                mean_score=1.0,
                min_score=1.0,
                tile_count=feature_count_for_wavelength,
                inlier_count=feature_count_for_wavelength,
            )

        new_fits = ModelTable.from_fit(cubes_by_wavelength, make_model)
        old_models, old_correction_enabled = self._model_snapshot()

        def apply() -> None:
            self._fits = new_fits
            self._settings.chromatic_correction_enabled = False
            self.chromatic_model_changed.emit(ChromaticModelChange(reason="refit"))

        def revert() -> None:
            self._restore_models(old_models, old_correction_enabled)
            self.chromatic_model_changed.emit(ChromaticModelChange(reason="refit"))

        apply()
        undo_manager.push(FunctionCommand("Chromatic correction", undo_fn=revert, redo_fn=apply))

    @instrumented("ChromaticModule.start_workflow")
    def start_workflow(
        self,
        *,
        sample_image_count: int,
        feature_count: int,
        reference_spectral_cube_index: int,
        reference_wavelength_nm: float,
    ) -> None:
        """Reset the landmark-based registration workflow for a fresh pass -
        the settings-bundling command flagged as open in this module's own
        docstring (`update_settings`/`start_workflow` on `gui/chromatic_
        controller.py`, `develop`/`main`). Sets `chromatic_registration_
        mode="landmark_radial"`, `reference_mode="manual"`, the four given
        values, and forces `chromatic_correction_enabled=False` - matching
        the old app's `start_workflow` exactly - then wipes every landmark
        and fitted model, since starting a fresh workflow with a possibly
        different reference/sample count invalidates whatever was fit
        before (the same reasoning `refit` already applies per-
        edit, just at workflow-reset granularity here).

        Takes every value already resolved rather than reading a dataset or
        a UI widget - matches this codebase's "commands take already-
        resolved values" convention (`RoiToolbox.detect_rois`,
        `MaskModule.apply_candidate`). A caller (the future Workflow panel)
        is responsible for: confirming a dataset is loaded, picking the
        current spectral cube, and choosing `reference_wavelength_nm` -
        typically the middle entry of `self.sample_wavelengths_for_cube(...)`
        on that cube's own available wavelengths, the same "sample first,
        anchor on the middle sample" logic the old app's `start_workflow`
        used, now already available as this module's own query method
        rather than needing to be re-derived. `sample_image_count` is
        stored as given (clamped only to a sane minimum) - the actual
        odd-count normalization already happens downstream, inside
        `sampled_wavelengths()`/`refit()` themselves, against whatever
        candidate wavelength list is current at call time, so duplicating
        that normalization here would just be a second, possibly stale copy
        of the same logic.

        Deliberately does **not** call `auto_detect_landmarks()` the way the
        old app's `start_workflow` immediately did - that dispatches an
        async background-thread computation, which by this rewrite's
        established convention (see `mask/module.py`'s docstring for the
        identical reasoning around mask-candidate computation) is the
        panel's job, not this module's: the panel runs detection off the
        GUI thread and then installs the result (`apply_automatic_result`), same as
        `RoiToolbox.detect_rois()` taking already-detected ROIs. Also does
        not touch current cube/wavelength selection (`SelectionModule`'s
        job) or any UI widget state.

        No-op-skipped only when every given value already matches current
        settings *and* there are no landmarks/models to wipe - unlike a
        plain setter, "start a workflow" is a real action even when the
        target settings happen to already match, as long as it actually
        clears something. Undo-tracked as one combined entry ("Chromatic
        workflow", the old app's own label for this action) covering the
        settings change and the landmark/model wipe together, since a user
        undoing this expects both to come back at once."""
        new_settings = (
            "landmark_radial",
            max(int(sample_image_count), 1),
            max(int(feature_count), 1),
            "manual",
            max(int(reference_spectral_cube_index), 0),
            float(reference_wavelength_nm),
            False,
        )
        old_settings = (
            self._settings.chromatic_registration_mode,
            self._settings.chromatic_sample_image_count,
            self._settings.chromatic_feature_count,
            self._settings.reference_mode,
            self._settings.reference_spectral_cube_index,
            self._settings.reference_wavelength_nm,
            self._settings.chromatic_correction_enabled,
        )
        if new_settings == old_settings and not self._landmarks and not self._fits:
            return

        old_landmarks = dict(self._landmarks)
        old_models = self._fits

        def apply() -> None:
            (
                self._settings.chromatic_registration_mode,
                self._settings.chromatic_sample_image_count,
                self._settings.chromatic_feature_count,
                self._settings.reference_mode,
                self._settings.reference_spectral_cube_index,
                self._settings.reference_wavelength_nm,
                self._settings.chromatic_correction_enabled,
            ) = new_settings
            self._landmarks.clear()
            self._fits = ModelTable()
            self.chromatic_model_changed.emit(ChromaticModelChange(reason="workflow_started"))

        def revert() -> None:
            (
                self._settings.chromatic_registration_mode,
                self._settings.chromatic_sample_image_count,
                self._settings.chromatic_feature_count,
                self._settings.reference_mode,
                self._settings.reference_spectral_cube_index,
                self._settings.reference_wavelength_nm,
                self._settings.chromatic_correction_enabled,
            ) = old_settings
            self._landmarks = dict(old_landmarks)
            self._fits = old_models
            self.chromatic_model_changed.emit(ChromaticModelChange(reason="workflow_started"))

        apply()
        undo_manager.push(FunctionCommand("Chromatic workflow", undo_fn=revert, redo_fn=apply))


def _grid_following(grid: GridBoundsDefinition, change: np.ndarray, processed_shape: tuple[int, int]) -> GridBoundsDefinition:
    """The chromatic search area after a rotation / flip / crop: same size, centre pixel carried by ``change`` (3x3, old -> new processed
    pixel), kept inside the new image (height, width). Unchanged while it is off (the automatic full-image extent has no position)."""
    if not grid.enabled:
        return replace(grid)
    height, width = int(processed_shape[0]), int(processed_shape[1])
    centre = change[:2, :2] @ (grid.x + (grid.width - 1) / 2.0, grid.y + (grid.height - 1) / 2.0) + change[:2, 2]
    new_width, new_height = min(int(grid.width), width), min(int(grid.height), height)
    x = max(0, min(int(round(centre[0] - (new_width - 1) / 2.0)), width - new_width))
    y = max(0, min(int(round(centre[1] - (new_height - 1) / 2.0)), height - new_height))
    return GridBoundsDefinition(x=x, y=y, width=new_width, height=new_height, enabled=True)
