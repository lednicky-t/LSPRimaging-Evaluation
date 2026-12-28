"""From a stored scan to what the Spectra panel draws. Pure, no Qt.

``compute_spectra`` takes the display's view of ``scan.h5`` (:class:`~.display_scan.DisplayScan`) and, for some ROIs on one cube, applies the layers of
``query.py``: the formula (absorbance by default), the fit and the metric. Formula, fit and metric are **never stored** (CLAUDE.md): this
runs again whenever one of them changes, on a worker thread (a polynomial fit is ~1 ms, a Gaussian more, and 160 ROIs add up; never on the
GUI thread). Each ROI is treated alone; nothing is pooled across ROIs.

A wavelength without a value (no valid pixel on either side) is left out of the spectrum, the fit and the metric, and counted in
``n_missing`` so the panel can say so; it is never filled in.

The error bars need the spread and pixel counts of the cube shown, which the view reads from the file one cube at a time
(`DisplayScan.cube_detail`). When that read is refused (a running scan has written newer numbers for the cube) or fails, the spectra are drawn
without error bars and each says why; the values and fits never depend on it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from .query import FormulaSpectrum, fit_and_metric, formula_spectrum
from .settings import MetricSettings
from .spectrum_errors import formula_errors, standard_error
from .template_shift import MIN_TEMPLATE_POINTS, ReferenceTemplate

if TYPE_CHECKING:  # only a type here: importing it would load h5py into the helper process that runs `fit_spectra`
    from .display_scan import CubeDetail, DisplayScan

SAMPLE, REFERENCE = 0, 1


@dataclass(frozen=True)
class SpectraRequest:
    """What to compute: the ROIs, one cube (its index in the dataset), the formula and the fit / metric settings (copies)."""

    roi_ids: tuple[int, ...]
    cube: int
    formula_key: str
    metric: MetricSettings
    groups: tuple[tuple[int, ...], ...] = ()  # the session's ROI groups (member ids): the response shape learns its weights per group


@dataclass
class RoiSpectrum:
    roi_id: int
    wavelengths_nm: np.ndarray
    values: np.ndarray
    errors: np.ndarray  # one-sigma error of each value (see spectrum_errors); NaN where unknown
    fit_wavelengths_nm: np.ndarray | None = None  # None: no fit asked for, or it could not be made
    fit_values: np.ndarray | None = None
    metric_wavelength_nm: float | None = None
    metric_value: float | None = None
    n_missing: int = 0  # wavelengths of the scan without a value for this ROI on this cube
    note: str = ""  # why there is nothing to draw, or what went wrong with the fit
    shift_nm: float | None = None  # template shift only (template_shift.py): the sideways shift against the ROI's reference spectrum, and what was measured with it
    scale: float | None = None  # amplitude relative to the reference
    tilt: float | None = None  # change of the baseline across the range, in the units of the spectrum (not part of the shift)


@dataclass
class SpectrumFitJob:
    """A spectrum ready for its fit (`fit_spectra`): the result so far (data, errors, notes), the formula spectrum and, for the template shift,
    the ROI's reference. Small and picklable, so the fit can run in the helper process (``trace_pool.TracePool.run_spectra``)."""

    result: RoiSpectrum
    spectrum: FormulaSpectrum
    template: ReferenceTemplate | None


TemplateCache = dict  # (roi_id, formula_key, metric.template_key()) -> ReferenceTemplate | None, for one stored scan; the response shape keeps its
# traces of every ROI there too, under ("response", formula_key, metric.response_key(), groups) -> {roi id: trace} or the error message


def compute_spectra(
    stored: DisplayScan,
    request: SpectraRequest,
    *,
    templates: TemplateCache | None = None,
    fit_runner: Callable[[list[SpectrumFitJob], MetricSettings], list[RoiSpectrum]] | None = None,
    reference_notes: Mapping[int, str] | None = None,
) -> list[RoiSpectrum]:
    """One :class:`RoiSpectrum` per requested ROI, in the order requested. A ROI that is not in the file (added after the scan), or a cube
    that was never scanned, gives an empty spectrum with a ``note``.

    ``templates``: a cache of the ROIs' reference spectra (template shift) kept by the caller for this stored scan; the reference of a ROI is the
    mean of its reference cubes, the same for every cube shown, so it is built once instead of at every cube change. ``fit_runner``: run the fits
    elsewhere (the helper process); None = here. The numbers are the same either way (`fit_spectra` is what runs). ``reference_notes``: why a sample has no
    reference (`ScanResultsModule.reference_notes`), said instead of the general "no value" when that is the reason."""
    prepared = prepare_spectra(stored, request, templates, reference_notes)
    jobs = [p for p in prepared if isinstance(p, SpectrumFitJob)]
    if not jobs:
        return [p for p in prepared if isinstance(p, RoiSpectrum)]
    fitted = iter((fit_runner or fit_spectra)(jobs, request.metric))
    return [next(fitted) if isinstance(p, SpectrumFitJob) else p for p in prepared]


def _cube_detail(stored: DisplayScan, cube_row: int) -> CubeDetail | str:
    """The spread and pixel counts of the cube for the error bars, or why there are none (a line for the spectrum's note)."""
    from .scan_store import ScanFileChanged, ScanFileError  # imported here: this module must not load h5py (see the imports)

    try:
        return stored.cube_detail(cube_row)
    except ScanFileChanged:
        return "No error bars: the scan file holds newer numbers for this cube (a scan wrote it); they come back when the scan has finished."
    except ScanFileError as exc:
        return f"No error bars: {exc}"


def prepare_spectra(
    stored: DisplayScan, request: SpectraRequest, templates: TemplateCache | None = None, reference_notes: Mapping[int, str] | None = None,
) -> list[RoiSpectrum | SpectrumFitJob]:
    """Per requested ROI, in order: a finished :class:`RoiSpectrum` (nothing to fit: a note says why) or a :class:`SpectrumFitJob`."""
    empty = np.empty(0)
    why_no_reference = reference_notes or {}
    try:
        cube_row = stored.cube_indices.index(int(request.cube))
    except ValueError:
        return [RoiSpectrum(r, empty, empty, empty, note="This cube is not in the scan file.") for r in request.roi_ids]
    detail: CubeDetail | str | None = None  # read once, when the first ROI with values needs it
    mean = stored.mean
    wavelengths = stored.abscissa_nm()  # under a spectral correction: where the light of each point really is (the nominal wavelengths without one)
    band_moments = stored.passband_moments()  # the full profile's bands (None otherwise)
    band_widths = stored.band_widths()
    metric = request.metric
    rows: dict[int, int] = {}
    for row, stored_id in enumerate(stored.roi_ids):
        rows.setdefault(stored_id, row)  # the first row of an id, as list.index gave
    out: list[RoiSpectrum | SpectrumFitJob] = []
    response = _response_traces(stored, request, templates) if metric.uses_response else None
    reference_cube_rows: np.ndarray | None = None  # the rows of the template shift's reference cubes, found when the first template is built
    for roi_id in request.roi_ids:
        row = rows.get(roi_id)
        if row is None:
            out.append(RoiSpectrum(roi_id, empty, empty, empty, note=why_no_reference.get(roi_id) or "This ROI is not in the scan file: press Update (Analysis tab)."))
            continue
        if not stored.cell_hash[cube_row, row]:
            out.append(RoiSpectrum(roi_id, empty, empty, empty, note=why_no_reference.get(roi_id) or "This cube has not been scanned yet."))
            continue
        sample, reference = mean[cube_row, row, :, SAMPLE], mean[cube_row, row, :, REFERENCE]
        usable = np.isfinite(sample) & np.isfinite(reference) & stored.has_pixels[cube_row, row]
        n_missing = int((~usable).sum())
        if not usable.any():
            out.append(RoiSpectrum(roi_id, empty, empty, empty, n_missing=n_missing, note=why_no_reference.get(roi_id) or "No wavelength has a value for this ROI."))
            continue
        spectrum = formula_spectrum(wavelengths[usable], sample[usable], reference[usable], request.formula_key, passband=None if band_moments is None else band_moments[usable], band=None if band_widths is None else band_widths[usable])
        if detail is None:
            detail = _cube_detail(stored, cube_row)
        if isinstance(detail, str):
            result = RoiSpectrum(roi_id, spectrum.wavelengths_nm, spectrum.values, np.full(spectrum.values.shape, np.nan), n_missing=n_missing, note=detail)
        else:
            n_sample, n_reference = detail.n_valid[row, :, SAMPLE], detail.n_valid[row, :, REFERENCE]
            errors = formula_errors(
                spectrum.sample_values, spectrum.reference_values,
                standard_error(detail.std[row, :, SAMPLE][usable], n_sample[usable]),
                standard_error(detail.std[row, :, REFERENCE][usable], n_reference[usable]),
                request.formula_key,
            )
            result = RoiSpectrum(roi_id, spectrum.wavelengths_nm, spectrum.values, errors, n_missing=n_missing)
        if response is not None:  # no fit: the readout of this cube, from the traces of every ROI (response_shape.py)
            _fill_response(result, response, roi_id, cube_row)
            out.append(result)
            continue
        template = None
        if metric.uses_template:  # the reference of THIS ROI: the mean of its reference cubes (all cubes of the ROI are needed, not only the one shown)
            from .scan_trace import trace_input  # imported here: scan_trace itself imports this module
            from .trace_fit import reference_rows, reference_template

            key = (roi_id, request.formula_key, metric.template_key())
            if templates is not None and key in templates:
                template = templates[key]
            else:
                if reference_cube_rows is None:
                    reference_cube_rows = reference_rows(np.asarray(stored.cube_indices), len(stored.cube_indices), metric)
                template = reference_template(trace_input(stored, roi_id, rows=reference_cube_rows), request.formula_key, metric)
                if templates is not None:
                    templates[key] = template
            if template is None:
                first, last = metric.reference_cube_range()
                if len(wavelengths) < MIN_TEMPLATE_POINTS:
                    result.note = f"The template shift needs at least {MIN_TEMPLATE_POINTS} scanned wavelengths (this scan has {len(wavelengths)})."
                else:
                    result.note = f"The reference cubes {first}-{last} have no usable data for this ROI: choose other reference cubes."
                out.append(result)
                continue
        out.append(SpectrumFitJob(result, spectrum, template))
    return out


def _response_traces(stored: DisplayScan, request: SpectraRequest, cache: TemplateCache | None) -> dict[int, np.ndarray] | str:
    """The response-shape traces of every ROI (or the reason there are none), cached for this stored scan."""
    from .response_shape import ResponseError
    from .scan_trace import response_groups, response_traces  # imported here: scan_trace itself imports this module

    key = ("response", request.formula_key, request.metric.response_key(), response_groups(request.groups))
    if cache is not None and key in cache:
        return cache[key]
    try:
        found: dict[int, np.ndarray] | str = response_traces(stored, request.formula_key, request.metric, request.groups)
    except ResponseError as exc:
        found = str(exc)
    if cache is not None:
        cache[key] = found
    return found


def _fill_response(result: RoiSpectrum, response: dict[int, np.ndarray] | str, roi_id: int, cube_row: int) -> None:
    """The response-shape metric of one spectrum: its position (nm) and the height of the measured spectrum there (the marker); a note when there is none."""
    if isinstance(response, str):
        result.note = response
        return
    trace = response.get(int(roi_id))
    value = float("nan") if trace is None else float(trace[cube_row])
    if not np.isfinite(value):
        result.note = "No response-shape value for this spectrum (a wavelength is missing, or the ROI has no baseline cubes)."
        return
    result.metric_wavelength_nm = value
    result.metric_value = float(np.interp(value, result.wavelengths_nm, result.values))


def _batch_solved(jobs: list[SpectrumFitJob], metric: MetricSettings) -> dict[int, np.ndarray | None]:
    """For the iterative fits (Gaussian, Voigt): every job's coefficients from one solver call per set of windowed wavelengths (160
    spectra one at a time took 0.67 s Gaussian / 0.85 s Voigt per cube). Job index -> coefficients, or None where the batch did not converge
    (that spectrum goes to scipy, as the per-spectrum path sends it). Jobs not listed are fitted the usual way. The solvers fit each row alone, so
    the coefficients are those of a one-row call."""
    from .fit_window import spectrum_window
    from .gaussian_fit import solve_gaussian
    from .query import _window_index
    from .voigt_fit import solve_voigt

    method = str(metric.fit_method).strip().lower()
    if method not in ("gaussian", "voigt") or metric.uses_template or len(jobs) < 2:
        return {}
    min_points = 4 if method == "gaussian" else 5
    groups: dict[bytes, tuple[np.ndarray, list[int], list[np.ndarray], np.ndarray | None]] = {}
    for i, job in enumerate(jobs):
        wl_min, wl_max = spectrum_window(job.spectrum.wavelengths_nm, job.spectrum.values, metric)
        wl_all = np.asarray(job.spectrum.wavelengths_nm, dtype=np.float64)
        index = _window_index(wl_all, job.spectrum.values, wl_min, wl_max)
        x, y = wl_all[index], np.asarray(job.spectrum.values, dtype=np.float64)[index]
        widths = None if job.spectrum.band is None else np.asarray(job.spectrum.band, dtype=np.float64)[index]  # the bands of the points the fit sees
        if x.size < min_points:
            continue  # the per-spectrum path gives its "too few points" result
        entry = groups.setdefault(x.tobytes() + (b"" if widths is None else widths.tobytes()), (x, [], [], widths))
        entry[1].append(i)
        entry[2].append(y)
    solved: dict[int, np.ndarray | None] = {}
    for x, indices, rows, widths in groups.values():
        if method == "gaussian":
            params, ok = solve_gaussian(x, np.vstack(rows), band_sigma=None if widths is None else widths[:, 0])
        else:
            params, ok = solve_voigt(x, np.vstack(rows), band=None if widths is None else (widths[:, 1], widths[:, 2]))
        for k, i in enumerate(indices):
            solved[i] = params[k] if ok[k] else None
    return solved


def fit_spectra(jobs: list[SpectrumFitJob], metric: MetricSettings) -> list[RoiSpectrum]:
    """The fit and the metric of each job (``query.fit_and_metric``), in order. Pure numpy / scipy: runs in the helper process as well.
    The Gaussian and Voigt solvers run once for all jobs (``_batch_solved``); what follows the solve is per job, as before."""
    out: list[RoiSpectrum] = []
    solved = _batch_solved(jobs, metric)
    for index, job in enumerate(jobs):
        result, spectrum, template = job.result, job.spectrum, job.template
        try:
            if index in solved:
                coefficients = solved[index]  # None: the batch did not converge on it -> scipy, as the one-spectrum path would
                fit, x, y = fit_and_metric(spectrum, metric, template=template, solved=coefficients, gaussian_fast_first=coefficients is not None)
            else:
                fit, x, y = fit_and_metric(spectrum, metric, template=template)
            if fit is not None:
                if fit.fitted_wavelengths_nm.size > 1:
                    result.fit_wavelengths_nm, result.fit_values = fit.fitted_wavelengths_nm, fit.fitted_values
                    if template is not None:
                        result.shift_nm, result.scale, _offset, result.tilt = (float(v) for v in fit.coefficients)
                elif template is not None:
                    result.note = "No shift could be found for this spectrum (too few points, or a shift beyond 60 nm)."
                else:
                    result.note = "The fit needs at least two points."
            result.metric_wavelength_nm, result.metric_value = x, y
        except (RuntimeError, ValueError, FloatingPointError, np.linalg.LinAlgError) as exc:  # degenerate data
            result.note = f"The fit failed: {exc}"
        out.append(result)
    return out
