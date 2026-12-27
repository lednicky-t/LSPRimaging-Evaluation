"""Many saved logs at once: what keeps the window from answering, ranked across runs::

    python -m lspr_imaging_app.applog report logs/                          # every lspri-*.jsonl in the folder
    python -m lspr_imaging_app.applog report logs/ --last 5                 # the five newest runs
    python -m lspr_imaging_app.applog report logs/ --split 20261227-1400    # runs before / after a fix

**Why.** ``summary`` reads one file; a slowdown that comes back every start-up, or a fix that helped, shows only across runs. This puts
the three kinds of timing record of many runs side by side, each grouped and ranked by the total time it cost:

- **GUI stalls** (``gui.stall``, `gui_stall.py`): the window did not answer for over 300 ms. Grouped by the function the GUI thread was in
  (line numbers dropped, so one function is one row). ``lock wait`` is the longest ``watch_gap_ms``: far above 100 ms means another thread
  held Python's interpreter lock meanwhile. A stall in the event loop itself (`EVENT_LOOP_PLACES`) is Qt's own work with no Python on top:
  the slow events say which.
- **Slow Qt events** (``gui.slow_event``, `event_timing.py`, only in runs with ``LSPR_EVENT_TIMING=1``): one event took over 200 ms.
  Grouped by event type, receiving widget class and the application line that sent it. ``cpu %`` is the GUI thread's own CPU time over
  the wall time: near 100 = the GUI thread worked; near 0 = it waited (interpreter lock, disk). **Caution:** the time runs from this
  event's start to the next event's start, so it includes any Python that ran after the event, until Qt delivered another one. ``in py
  stall`` counts the records that overlap a stall whose GUI-thread place is application Python: for those the event is only the last
  one Qt delivered before that Python ran, and the stall's place (``--details``) is the real suspect (a slow ``ToolTipChange`` is
  typically a handler that set a tooltip and then went on computing).
- **Interactions** (``gui.interaction``, `input_timing.py`, same runs): each click / key / wheel turn, grouped by kind and target, with
  the time until the window was done (``settled_ms``) and its first answer (``response_ms``). Ranked by the time over
  `TARGET_MS` (100 ms, where an answer stops feeling instant), so a frequent slow click outranks a rare one. An input made **during
  continuous work** (Play, a task that keeps posting progress: `during_continuous_work`) has no "done" moment of its own, since the
  work's own redraws count as its follow-ups until the 10 s cap. Those are listed apart and judged by their worst single wait: the first
  answer or the longest stretch, whichever is longer.
- **Drags** (``gui.drag``): per target, the moves per second the user saw and how long a move waited (p95), and the drop.
- **Timed sections** (records with ``dur_ms``): the app's own stage timings, as in ``summary``.

With ``--split`` each group also gets a before / after line: its time **per run** (the group's total over the number of runs in that
half, counting runs where it did not happen), so a fix that removes a stall from most start-ups shows as a drop.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .aggregate import _percentile
from .entry import LogEntry

LOG_GLOB = "lspri-*.jsonl"
_PACKAGE_PREFIX = "lspr_imaging_app."
# Where the stall watchdog finds the GUI thread when it is inside Qt with no application Python above `app.exec()`.
EVENT_LOOP_PLACES = frozenset({"app_rewrite.main"})
# A "stall" the watchdog looked at less than once per 10 s, for over a minute, is the computer asleep, not the app: the watching thread
# looks ten times a second, and even with the interpreter lock held elsewhere it got ~1 look a second (a 10 h stall had 1 look).
ASLEEP_MIN_MS = 60_000.0
ASLEEP_MAX_LOOKS_PER_S = 0.1
# A stall's start is the last beat before it (beats every 50 ms) and its record is written up to a watchdog look (100 ms) after it ends.
_OVERLAP_SLACK_S = 0.15
TARGET_MS = 100.0  # an answer within this feels instant
# An input is "during continuous work" when the GUI thread was already busy before it (Play: ~20 stretches a second), when its
# measurement ran to the cap, or when its follow-ups came as a steady stream (records without ``busy_before``, a task's progress).
CONTINUOUS_BEFORE = 5  # busy_before: stretches in the second before the input
CONTINUOUS_RATE_PER_S = 5.0  # stretches per second over ... (Play ran at 7-9; a slow click's own follow-ups at up to ~4)
CONTINUOUS_MIN_MS = 1000.0  # ... a settled time at least this long
_LINE = re.compile(r":\d+$")
_KEY_WIDTH = 62


@dataclass(frozen=True)
class Run:
    """One saved log: its session id (``YYYYMMDD-HHMMSS-pid``, sorts by start time), app version, length and records."""

    session: str
    version: str
    seconds: float
    entries: Sequence[LogEntry]


@dataclass
class Group:
    """All records of one kind and key: their times (ms), the runs they came from, and the details of the longest one."""

    key: str
    times: list[float] = field(default_factory=list)
    cpu: list[float] = field(default_factory=list)  # slow events only: the GUI thread's CPU ms per record
    waits: list[float] = field(default_factory=list)  # stalls only: watch_gap_ms per record
    runs_in_order: list[str] = field(default_factory=list)  # the session of each entry of `times`
    stall_places: Counter = field(default_factory=Counter)  # slow events only: places of the Python stalls they overlapped (`_overlapping_place`)
    in_stall: int = 0  # slow events only: records that overlapped one
    second: list[float] = field(default_factory=list)  # interactions: response_ms; drags: moves_per_s
    third: list[float] = field(default_factory=list)  # drags: drop_ms
    detail: str = ""  # of the longest record
    _longest: float = -1.0

    def add(self, session: str, ms: float, detail: str = "", *, cpu: float | None = None, wait: float | None = None) -> None:
        self.times.append(ms)
        self.runs_in_order.append(session)
        if cpu is not None:
            self.cpu.append(cpu)
        if wait is not None:
            self.waits.append(wait)
        if ms > self._longest:
            self._longest, self.detail = ms, detail

    @property
    def sessions(self) -> set[str]:
        return set(self.runs_in_order)

    @property
    def total(self) -> float:
        return sum(self.times)

    @property
    def over_target(self) -> float:
        """Interactions: ms beyond `TARGET_MS`, summed: what made the app feel slow."""
        return sum(max(ms - TARGET_MS, 0.0) for ms in self.times)

    def percentile(self, fraction: float) -> float:
        return _percentile(sorted(self.times), fraction)

    def cpu_percent(self) -> float | None:
        wall = sum(self.times)
        return None if not self.cpu or wall <= 0 else 100.0 * sum(self.cpu) / wall


@dataclass
class Report:
    runs: list[Run]
    stalls: dict[str, Group]
    slow_events: dict[str, Group]
    timings: dict[str, Group]
    asleep: list[tuple[str, float]]  # (session, ms) of stall records left out: the computer was asleep (`is_asleep`)
    interactions: dict[str, Group] = field(default_factory=dict)
    drags: dict[str, Group] = field(default_factory=dict)
    busy_interactions: dict[str, Group] = field(default_factory=dict)  # inputs during continuous work; times = worst single wait


# -- reading ----------------------------------------------------------------------------------------------------------------------
def log_files(paths: Iterable[Path]) -> list[Path]:
    """The log files named, a folder standing for every `LOG_GLOB` in it; oldest first (the names start with the start time)."""
    found: list[Path] = []
    for path in paths:
        found.extend(sorted(path.glob(LOG_GLOB)) if path.is_dir() else [path])
    return sorted(set(found), key=lambda item: item.name)


def make_run(path: Path, header: dict, entries: Sequence[LogEntry]) -> Run:
    session = str(header.get("session") or path.stem.removeprefix("lspri-"))
    start = float(header.get("started") or (entries[0].t if entries else 0.0))
    seconds = max((entries[-1].t - start) if entries else 0.0, 0.0)
    return Run(session=session, version=str(header.get("version", "?")), seconds=seconds, entries=entries)


# -- grouping ---------------------------------------------------------------------------------------------------------------------
def place_key(where: str) -> str:
    """``panels.roi_table.model.RoiTreeModel.parent:808`` -> ``panels.roi_table.model.RoiTreeModel.parent``."""
    return _LINE.sub("", where.strip()) or "?"


def caller_key(caller: str) -> str:
    """The innermost application frame of a slow event's caller, without its line; `event loop` when Qt sent the event from its queue."""
    first = caller.split(" < ", 1)[0].strip()
    if not first or first == "-":
        return "event loop"
    short = place_key(first.removeprefix(_PACKAGE_PREFIX))
    return "event loop" if short in EVENT_LOOP_PLACES else short


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def is_asleep(ms: float, samples: float | None) -> bool:
    """A stall record that is the computer sleeping (see `ASLEEP_MIN_MS`); a record without ``samples`` is taken as real."""
    return samples is not None and ms >= ASLEEP_MIN_MS and samples / (ms / 1000.0) < ASLEEP_MAX_LOOKS_PER_S


def _python_stalls(entries: Sequence[LogEntry]) -> list[tuple[float, float, str]]:
    """(start, end, place) in wall seconds of the run's stalls spent in application Python (not the event loop, not asleep)."""
    spans = []
    for entry in entries:
        fields = entry.fields or {}
        ms = _number(fields.get("dur_ms")) if entry.event == "gui.stall" else None
        if ms is None or is_asleep(ms, _number(fields.get("samples"))):
            continue
        place = place_key(str(fields.get("where", "?")))
        if place not in EVENT_LOOP_PLACES:
            spans.append((entry.t - ms / 1000.0, entry.t, place))
    return spans


def _overlapping_place(spans: Sequence[tuple[float, float, str]], start: float, end: float) -> str | None:
    """The place of the Python stall that overlaps [start, end] most, or None."""
    best, best_overlap = None, 0.0
    for stall_start, stall_end, place in spans:
        overlap = min(end, stall_end + _OVERLAP_SLACK_S) - max(start, stall_start - _OVERLAP_SLACK_S)
        if overlap > best_overlap:
            best, best_overlap = place, overlap
    return best


def during_continuous_work(fields: dict) -> bool:
    """A ``gui.interaction`` made while something kept the GUI thread busy anyway (see `CONTINUOUS_BEFORE`)."""
    before = _number(fields.get("busy_before"))
    if before is not None and before >= CONTINUOUS_BEFORE:
        return True
    if fields.get("ended") == "capped":
        return True
    settled = _number(fields.get("settled_ms")) or 0.0
    stretches = _number(fields.get("stretches")) or 0.0
    return settled >= CONTINUOUS_MIN_MS and stretches / (settled / 1000.0) >= CONTINUOUS_RATE_PER_S


def build_report(runs: Sequence[Run]) -> Report:
    stalls: dict[str, Group] = {}
    slow: dict[str, Group] = {}
    timings: dict[str, Group] = {}
    asleep: list[tuple[str, float]] = []
    interactions: dict[str, Group] = {}
    drags: dict[str, Group] = {}
    busy_interactions: dict[str, Group] = {}
    for run in runs:
        python_stalls = _python_stalls(run.entries)
        for entry in run.entries:
            fields = entry.fields or {}
            if entry.event == "gui.stall":
                ms = _number(fields.get("dur_ms"))
                if ms is None:
                    continue
                if is_asleep(ms, _number(fields.get("samples"))):
                    asleep.append((run.session, ms))
                    continue
                key = place_key(str(fields.get("where", "?")))
                detail = f"stack: {fields.get('stack', '-')}\nthreads: {fields.get('threads', '-')}\nlast input: {fields.get('last_input', '-')}"
                stalls.setdefault(key, Group(key)).add(run.session, ms, detail, wait=_number(fields.get("watch_gap_ms")))
            elif entry.event == "gui.slow_event":
                ms = _number(fields.get("gap_ms"))
                if ms is None:
                    continue
                receiver = str(fields.get("receiver", "?")).split(" '", 1)[0]  # the class; object names differ per instance
                key = f"{fields.get('qt_event', '?')} on {receiver} from {caller_key(str(fields.get('caller', '')))}"
                detail = f"caller: {fields.get('caller', '-')}\nnext event: {fields.get('next_qt_event', '-')}\nlast input: {fields.get('last_input', '-')}"
                group = slow.setdefault(key, Group(key))
                group.add(run.session, ms, detail, cpu=_number(fields.get("cpu_ms")))
                place = _overlapping_place(python_stalls, entry.t - ms / 1000.0, entry.t)  # (the record is written when the next event starts)
                if place is not None:
                    group.in_stall += 1
                    group.stall_places[place] += 1
            elif entry.event == "gui.interaction":
                ms = _number(fields.get("settled_ms"))
                if ms is None:
                    continue
                key = f"{fields.get('kind', '?')} {fields.get('target', '?')}"
                detail = (f"response {fields.get('response_ms')} ms, busy {fields.get('busy_ms')} ms in {fields.get('stretches')} stretch(es), "
                          f"longest {fields.get('longest_ms')} ms, ended: {fields.get('ended')}")
                response = _number(fields.get("response_ms")) or 0.0
                if during_continuous_work(fields):
                    worst = max(response, _number(fields.get("longest_ms")) or 0.0)
                    group = busy_interactions.setdefault(key, Group(key))
                    group.add(run.session, worst, detail)
                else:
                    group = interactions.setdefault(key, Group(key))
                    group.add(run.session, ms, detail)
                group.second.append(response)
            elif entry.event == "gui.drag":
                ms = _number(fields.get("move_p95_ms"))
                if ms is None:
                    continue
                key = str(fields.get("target", "?"))
                detail = f"{fields.get('moves')} moves in {fields.get('dur_ms')} ms, slowest move {fields.get('move_max_ms')} ms"
                group = drags.setdefault(key, Group(key))
                group.add(run.session, ms, detail)
                group.second.append(_number(fields.get("moves_per_s")) or 0.0)
                group.third.append(_number(fields.get("drop_ms")) or 0.0)
            elif entry.dur_ms is not None and entry.event:
                timings.setdefault(entry.event, Group(entry.event)).add(run.session, float(entry.dur_ms))
    return Report(list(runs), stalls, slow, timings, asleep, interactions, drags, busy_interactions)


# -- text -------------------------------------------------------------------------------------------------------------------------
def _short(text: str, width: int = _KEY_WIDTH) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."


def _ranked(groups: dict[str, Group], top: int) -> list[Group]:
    return sorted(groups.values(), key=lambda group: -group.total)[:top]


def _runs_text(report: Report) -> list[str]:
    lines = [f"{len(report.runs)} runs", f"  {'session':<22}{'version':<22}{'minutes':>8}{'stalls':>8}{'stall s':>9}{'slow ev':>9}"]
    stalls_by_run: dict[str, list[float]] = {}
    for group in report.stalls.values():
        for ms, session in zip(group.times, group.runs_in_order):
            stalls_by_run.setdefault(session, []).append(ms)
    for run in report.runs:
        stall_ms = stalls_by_run.get(run.session, [])
        slow = sum(1 for entry in run.entries if entry.event == "gui.slow_event")
        lines.append(f"  {run.session:<22}{_short(run.version, 21):<22}{run.seconds / 60:>8.1f}{len(stall_ms):>8}{sum(stall_ms) / 1000:>9.1f}{slow:>9}")
    if report.asleep:
        hours = sum(ms for _session, ms in report.asleep) / 3.6e6
        lines.append(f"  left out: {len(report.asleep)} stall record(s), {hours:.1f} h in all, where the computer was asleep (watchdog looked < once per 10 s)")
    return lines


def _stalls_text(report: Report, top: int, details: bool) -> list[str]:
    lines = ["GUI STALLS (window did not answer > 300 ms), by where the GUI thread was"]
    if not report.stalls:
        return lines + ["  none recorded"]
    lines.append(f"  {'place':<{_KEY_WIDTH}}{'n':>5}{'runs':>6}{'total s':>9}{'p50 ms':>8}{'max ms':>8}{'lock wait':>10}")
    for group in _ranked(report.stalls, top):
        label = f"{group.key} (Qt, no Python on top)" if group.key in EVENT_LOOP_PLACES else group.key
        wait = f"{max(group.waits):>10.0f}" if group.waits else f"{'-':>10}"
        lines.append(f"  {_short(label):<{_KEY_WIDTH}}{len(group.times):>5}{len(group.sessions):>6}{group.total / 1000:>9.1f}"
                     f"{group.percentile(0.5):>8.0f}{max(group.times):>8.0f}{wait}")
        if details:
            lines.extend("      " + _short(line, 150) for line in group.detail.splitlines())
    return lines


def _slow_text(report: Report, top: int, details: bool) -> list[str]:
    lines = ["SLOW QT EVENTS (> 200 ms; runs with LSPR_EVENT_TIMING=1), by event, widget class and sender"]
    if not report.slow_events:
        return lines + ["  none recorded (start the app with LSPR_EVENT_TIMING=1 to record them)"]
    lines.append("  (time = this event's start to the next one's: Python run after the event counts too; see 'in py stall')")
    lines.append(f"  {'event on widget from sender':<{_KEY_WIDTH}}{'n':>5}{'runs':>6}{'total s':>9}{'p50 ms':>8}{'max ms':>8}{'cpu %':>7}{'in py stall':>12}")
    for group in _ranked(report.slow_events, top):
        cpu = group.cpu_percent()
        cpu_text = f"{cpu:>7.0f}" if cpu is not None else f"{'-':>7}"
        lines.append(f"  {_short(group.key):<{_KEY_WIDTH}}{len(group.times):>5}{len(group.sessions):>6}{group.total / 1000:>9.1f}"
                     f"{group.percentile(0.5):>8.0f}{max(group.times):>8.0f}{cpu_text}{group.in_stall:>12}")
        if details:
            lines.extend("      " + _short(line, 150) for line in group.detail.splitlines())
            if group.stall_places:
                lines.append("      overlapping Python stalls: " + ", ".join(f"{place} x{count}" for place, count in group.stall_places.most_common(3)))
    return lines


def _interactions_text(report: Report, top: int, details: bool) -> list[str]:
    lines = [f"INTERACTIONS (click / key / wheel until the window was done; runs with LSPR_EVENT_TIMING=1), ranked by time over {TARGET_MS:.0f} ms"]
    if not report.interactions:
        return lines + ["  none recorded"]
    lines.append(f"  {'input':<{_KEY_WIDTH}}{'n':>5}{'runs':>6}{'over s':>8}{'p50 ms':>8}{'p95 ms':>8}{'max ms':>8}{'first p50':>10}")
    for group in sorted(report.interactions.values(), key=lambda group: -group.over_target)[:top]:
        first = _percentile(sorted(group.second), 0.5)
        lines.append(f"  {_short(group.key):<{_KEY_WIDTH}}{len(group.times):>5}{len(group.sessions):>6}{group.over_target / 1000:>8.1f}"
                     f"{group.percentile(0.5):>8.0f}{group.percentile(0.95):>8.0f}{max(group.times):>8.0f}{first:>10.0f}")
        if details:
            lines.append("      slowest: " + group.detail)
    return lines


def _busy_interactions_text(report: Report, top: int, details: bool) -> list[str]:
    lines = ["INPUTS DURING CONTINUOUS WORK (Play, a running task): worst single wait = first answer or longest stretch, ranked by time over "
             f"{TARGET_MS:.0f} ms"]
    if not report.busy_interactions:
        return lines + ["  none recorded"]
    lines.append(f"  {'input':<{_KEY_WIDTH}}{'n':>5}{'runs':>6}{'over s':>8}{'p50 ms':>8}{'max ms':>8}{'first p50':>10}")
    for group in sorted(report.busy_interactions.values(), key=lambda group: -group.over_target)[:top]:
        first = _percentile(sorted(group.second), 0.5)
        lines.append(f"  {_short(group.key):<{_KEY_WIDTH}}{len(group.times):>5}{len(group.sessions):>6}{group.over_target / 1000:>8.1f}"
                     f"{group.percentile(0.5):>8.0f}{max(group.times):>8.0f}{first:>10.0f}")
        if details:
            lines.append("      worst: " + group.detail)
    return lines


def _drags_text(report: Report, top: int, details: bool) -> list[str]:
    lines = ["DRAGS (mouse moved with a button held), by target, slowest moves first"]
    if not report.drags:
        return lines + ["  none recorded"]
    lines.append(f"  {'target':<{_KEY_WIDTH}}{'n':>5}{'runs':>6}{'moves/s':>9}{'move p95':>10}{'drop max':>10}")
    for group in sorted(report.drags.values(), key=lambda group: -max(group.times))[:top]:
        rate = _percentile(sorted(group.second), 0.5)
        lines.append(f"  {_short(group.key):<{_KEY_WIDTH}}{len(group.times):>5}{len(group.sessions):>6}{rate:>9.0f}{max(group.times):>10.0f}"
                     f"{max(group.third, default=0.0):>10.0f}")
        if details:
            lines.append("      slowest: " + group.detail)
    return lines


def _timings_text(report: Report, top: int) -> list[str]:
    lines = ["TIMED SECTIONS (the app's own stage timings, any thread)"]
    if not report.timings:
        return lines + ["  none recorded"]
    lines.append(f"  {'event':<{_KEY_WIDTH}}{'n':>5}{'runs':>6}{'total s':>9}{'p50 ms':>8}{'p95 ms':>8}{'max ms':>8}")
    for group in _ranked(report.timings, top):
        lines.append(f"  {_short(group.key):<{_KEY_WIDTH}}{len(group.times):>5}{len(group.sessions):>6}{group.total / 1000:>9.1f}"
                     f"{group.percentile(0.5):>8.0f}{group.percentile(0.95):>8.0f}{max(group.times):>8.0f}")
    return lines


def split_text(runs: Sequence[Run], split: str, top: int) -> list[str]:
    """Before / after `split` (a session id prefix such as ``20261227-1400``): each group's time per run in each half."""
    before = [run for run in runs if run.session < split]
    after = [run for run in runs if run.session >= split]
    lines = [f"BEFORE / AFTER {split}: {len(before)} runs before, {len(after)} after (ms per run; groups absent from a run count as 0)"]
    if not before or not after:
        return lines + ["  one side has no runs: nothing to compare"]
    first, second = build_report(before), build_report(after)
    for title, name in (("stalls", "stalls"), ("slow Qt events", "slow_events"), ("timed sections", "timings")):
        old: dict[str, Group] = getattr(first, name)
        new: dict[str, Group] = getattr(second, name)
        keys = sorted(set(old) | set(new), key=lambda key: -max(_cost(old.get(key), len(before)), _cost(new.get(key), len(after))))[:top]
        if not keys:
            continue
        lines.append(f"  {title}")
        lines.append(f"    {'':<{_KEY_WIDTH}}{'before':>10}{'after':>10}{'change':>9}")
        for key in keys:
            was, now = _cost(old.get(key), len(before)), _cost(new.get(key), len(after))
            change = f"{100.0 * (now - was) / was:>+8.0f}%" if was > 0 else f"{'new':>9}"
            lines.append(f"    {_short(key):<{_KEY_WIDTH}}{was:>10.0f}{now:>10.0f}{change}")
    shared = [key for key in first.interactions if key in second.interactions]  # how often the user clicked differs: compare the typical answer
    if shared:
        lines.append("  interactions seen on both sides (median ms until done)")
        lines.append(f"    {'':<{_KEY_WIDTH}}{'before':>10}{'after':>10}{'change':>9}")
        shared.sort(key=lambda key: -first.interactions[key].percentile(0.5))
        for key in shared[:top]:
            was, now = first.interactions[key].percentile(0.5), second.interactions[key].percentile(0.5)
            change = f"{100.0 * (now - was) / was:>+8.0f}%" if was > 0 else f"{'-':>9}"
            lines.append(f"    {_short(key):<{_KEY_WIDTH}}{was:>10.0f}{now:>10.0f}{change}")
    return lines


def _cost(group: Group | None, runs: int) -> float:
    return 0.0 if group is None or runs == 0 else group.total / runs


def report_text(runs: Sequence[Run], *, top: int = 15, details: bool = False, split: str = "") -> str:
    report = build_report(runs)
    sections = [_runs_text(report), _interactions_text(report, top, details), _busy_interactions_text(report, top, details), _drags_text(report, top, details),
                _stalls_text(report, top, details), _slow_text(report, top, details), _timings_text(report, top)]
    if split:
        sections.append(split_text(runs, split, top))
    return "\n\n".join("\n".join(section) for section in sections)
