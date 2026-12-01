"""``ModelTable``: the fitted chromatic models, stored once per *run of cubes* instead of once per frame (2026-12-01).

Why. ``ChromaticModule.refit`` fits one transform per wavelength and applies it identically to every cube. A real session
(2,655 cubes x 26 wavelengths) therefore held 69,030 model records that were only **26 different fits**: 27.5 MB of
``session.json`` rebuilt on the GUI thread at every autosave (0.9 s plus garbage collection), 69,030 objects in memory, and 69,030
matrices handed to ``affine_reach``. Here a fit that holds for cubes ``first..last`` at one wavelength is one :class:`ModelRun`.

Nothing is lost or approximated. A run means "every cube from ``first_cube`` to ``last_cube`` has exactly these numbers"; a cube
outside every run has no model (the identity), as before. Two neighbouring cubes are merged into one run only when **every number
is identical to the last bit** (compared as text with ``repr``: ``-0.0`` and ``0.0`` are different, so a round trip is exact).
If a later version fits per cube, the cubes simply fall into more runs.

The table is immutable: replacing it is the whole of an edit, so an undo snapshot is the object itself (it used to be a copy of a
69,030-entry dictionary). Qt-free; the module owns the table, the session file stores it (``to_payload`` / ``from_payload``).
"""

from __future__ import annotations

import logging
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, fields, replace

from .model import ChromaticTransformModel

logger = logging.getLogger(__name__)

# Every field of a record except the cube it belongs to: what a run says about each of its cubes (a field added to the record later is carried along).
BODY_FIELDS: tuple[str, ...] = tuple(f.name for f in fields(ChromaticTransformModel) if f.name != "spectral_cube_index")


@dataclass(frozen=True, slots=True)
class ModelRun:
    """The fit of one wavelength for the cubes ``first_cube`` .. ``last_cube`` (both included): ``model`` is the record of ``first_cube``, and every other cube of the run has the same numbers."""

    wavelength_nm: float
    first_cube: int
    last_cube: int
    model: ChromaticTransformModel

    def __len__(self) -> int:
        return self.last_cube - self.first_cube + 1


def _copy_of(model: ChromaticTransformModel, cube: int) -> ChromaticTransformModel:
    """A record for ``cube`` with these numbers. The matrix is copied so that no two records (and no caller) share a list that could be changed."""
    return replace(model, spectral_cube_index=int(cube), affine_matrix=[list(row) for row in model.affine_matrix])


def _body_key(model: ChromaticTransformModel) -> str:
    """The numbers of a record as text: equal text = equal to the last bit (``repr`` of a float is exact and tells ``-0.0`` from ``0.0``). The cube is not part of it."""
    return repr(tuple(getattr(model, name) for name in BODY_FIELDS))


def _normalised(runs: Iterable[ModelRun]) -> tuple[ModelRun, ...]:
    """The runs in order (wavelength, first cube) with neighbouring runs of identical numbers merged. Raises ``ValueError`` for a run that is empty or overlaps another of the same wavelength."""
    ordered = sorted(runs, key=lambda run: (run.wavelength_nm, run.first_cube))
    merged: list[ModelRun] = []
    last_key = ""
    for run in ordered:
        if run.last_cube < run.first_cube:
            raise ValueError(f"A chromatic model run ends before it starts: cubes {run.first_cube}..{run.last_cube} at {run.wavelength_nm} nm")
        key = _body_key(run.model)
        previous = merged[-1] if merged else None
        if previous is not None and previous.wavelength_nm == run.wavelength_nm:
            if run.first_cube <= previous.last_cube:
                raise ValueError(f"Chromatic model runs overlap at {run.wavelength_nm} nm: cubes {previous.first_cube}..{previous.last_cube} and {run.first_cube}..{run.last_cube}")
            if run.first_cube == previous.last_cube + 1 and key == last_key:
                merged[-1] = ModelRun(previous.wavelength_nm, previous.first_cube, run.last_cube, previous.model)
                continue
        merged.append(run)
        last_key = key
    return tuple(merged)


class ModelTable:
    """Every fitted model, as runs. ``len`` is the number of **frames** that have a model (what the dictionary of records used to hold), ``runs`` the number of different fits."""

    __slots__ = ("_runs", "_index", "_frames")

    def __init__(self, runs: Iterable[ModelRun] = ()) -> None:
        self._runs: tuple[ModelRun, ...] = _normalised(runs)
        index: dict[float, tuple[list[int], list[ModelRun]]] = {}
        for run in self._runs:  # (in order, so each wavelength's first cubes come out sorted for the bisect)
            starts, members = index.setdefault(float(run.wavelength_nm), ([], []))
            starts.append(run.first_cube)
            members.append(run)
        self._index = index
        self._frames = sum(len(run) for run in self._runs)

    # -- making one -------------------------------------------------------------------------------

    @classmethod
    def from_records(cls, records: Iterable[ChromaticTransformModel]) -> ModelTable:
        """The table of one record per frame (a session written before 2026-12-01, a test): neighbouring cubes with identical numbers become one run. A frame given twice keeps the last record, as a dictionary did."""
        by_wavelength: dict[float, dict[int, ChromaticTransformModel]] = {}
        for record in records:
            by_wavelength.setdefault(float(record.wavelength_nm), {})[int(record.spectral_cube_index)] = record
        runs: list[ModelRun] = []
        for wavelength, cubes in by_wavelength.items():
            first = last = None
            template: ChromaticTransformModel | None = None
            template_key = ""
            for cube in sorted(cubes):
                record = cubes[cube]
                key = _body_key(record)
                if template is not None and cube == last + 1 and key == template_key:
                    last = cube
                    continue
                if template is not None:
                    runs.append(ModelRun(wavelength, first, last, _copy_of(template, first)))
                first = last = cube
                template, template_key = record, key
            if template is not None:
                runs.append(ModelRun(wavelength, first, last, _copy_of(template, first)))
        return cls(runs)

    @classmethod
    def of(cls, models: ModelTable | Iterable[ChromaticTransformModel]) -> ModelTable:
        """``models`` itself when it is a table, else the table of those records."""
        return models if isinstance(models, ModelTable) else cls.from_records(models)

    @classmethod
    def from_fit(cls, cubes_by_wavelength: dict[float, Iterable[int]], make_model: Callable[[float, int], ChromaticTransformModel]) -> ModelTable:
        """One run per stretch of consecutive cubes at each wavelength; ``make_model(wavelength, first_cube)`` gives the record of a stretch's first cube. What ``refit`` makes: one fit per wavelength, 26 records instead of 69,030."""
        runs: list[ModelRun] = []
        for wavelength, cubes in cubes_by_wavelength.items():
            ordered = sorted({int(c) for c in cubes})
            start = 0
            while start < len(ordered):
                stop = start
                while stop + 1 < len(ordered) and ordered[stop + 1] == ordered[stop] + 1:
                    stop += 1
                runs.append(ModelRun(float(wavelength), ordered[start], ordered[stop], make_model(float(wavelength), ordered[start])))
                start = stop + 1
        return cls(runs)

    # -- asking -----------------------------------------------------------------------------------

    @property
    def runs(self) -> tuple[ModelRun, ...]:
        return self._runs

    def __len__(self) -> int:
        return self._frames

    def __bool__(self) -> bool:
        return bool(self._runs)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, ModelTable) and self._runs == other._runs

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        return f"ModelTable({self._frames} frames in {len(self._runs)} runs)"

    def run_at(self, cube: int, wavelength_nm: float) -> ModelRun | None:
        """The run that holds ``(cube, wavelength_nm)``, or None (no model: the identity). A dictionary lookup and a bisect."""
        entry = self._index.get(float(wavelength_nm))
        if entry is None:
            return None
        starts, members = entry
        position = bisect_right(starts, int(cube)) - 1
        if position >= 0 and int(cube) <= members[position].last_cube:
            return members[position]
        return None

    def model_at(self, cube: int, wavelength_nm: float) -> ChromaticTransformModel | None:
        """The record of one frame (a copy), or None."""
        run = self.run_at(cube, wavelength_nm)
        return None if run is None else _copy_of(run.model, cube)

    def distinct_models(self) -> tuple[ChromaticTransformModel, ...]:
        """One record per run: the fits there are, whatever number of cubes they cover (the records are the table's own: read, do not change)."""
        return tuple(run.model for run in self._runs)

    def records(self) -> list[ChromaticTransformModel]:
        """One record per frame, ordered by (cube, wavelength) as the dictionary's keys were. **Makes every record again** (69,030 on a large dataset, ~0.4 s): for tests and tools, not for anything that runs per edit."""
        keyed = [((cube, run.wavelength_nm), run) for run in self._runs for cube in range(run.first_cube, run.last_cube + 1)]
        keyed.sort(key=lambda item: item[0])
        return [_copy_of(run.model, key[0]) for key, run in keyed]

    def __iter__(self) -> Iterator[ChromaticTransformModel]:
        return iter(self.records())

    def __getitem__(self, position: int) -> ChromaticTransformModel:
        return self.records()[position]

    def mapped(self, change: Callable[[ChromaticTransformModel], ChromaticTransformModel]) -> ModelTable:
        """The table with ``change`` applied to each run's record (once per run, not once per frame): the numbers of every cube of a run change the same way."""
        return ModelTable(ModelRun(run.wavelength_nm, run.first_cube, run.last_cube, change(_copy_of(run.model, run.first_cube))) for run in self._runs)

    # -- the session file ---------------------------------------------------------------------------

    def to_payload(self) -> list[dict]:
        """One plain dict per run for the session file (``model_runs``): the record's fields without the cube, plus ``first_cube`` and ``last_cube``. Copies, so the file's writer thread shares nothing with the table."""
        out = []
        for run in self._runs:
            entry = {name: getattr(run.model, name) for name in BODY_FIELDS}
            entry["affine_matrix"] = [list(row) for row in run.model.affine_matrix]
            entry["first_cube"], entry["last_cube"] = run.first_cube, run.last_cube
            out.append(entry)
        return out

    @classmethod
    def from_payload(cls, entries: object) -> ModelTable:
        """The table of a session file's ``model_runs``. Lenient like the other blocks (`session._decode_dataclass_list`): an entry that is not a dict, or lacks a wavelength or its cubes, is skipped with a warning and
        an unknown key is ignored. Runs that overlap, or end before they start, can not come from a healthy file: ``ValueError``, so the load says so instead of guessing which one is right."""
        runs: list[ModelRun] = []
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            try:
                first, last = int(entry["first_cube"]), int(entry["last_cube"])
                wavelength = float(entry["wavelength_nm"])
                body = {name: entry[name] for name in BODY_FIELDS if name in entry and name != "wavelength_nm"}
                model = ChromaticTransformModel(spectral_cube_index=first, wavelength_nm=wavelength, **body)
            except (KeyError, TypeError, ValueError):
                logger.warning("Skipping an undecodable chromatic model run in the session file: %.120s", entry, exc_info=True)
                continue
            runs.append(ModelRun(wavelength, first, last, model))
        return cls(runs)
