"""The Analysis tab's one line about the saved scan file, and the facts the Sensorgram's header shows, read off the GUI thread.

**Why.** `scan_store.describe_file` opens `scan.h5` with h5py. Launch logs (`gui.stall` records) showed the GUI thread
stuck in it for 2.7-4.3 s: the scan-results thread was reading the same file at that moment (`analysis.scan_loaded`, 4 s), and h5py has
**one lock for the whole library**, so a second reader has to wait for the first, even for 3 MB. The rule is that file reads are not done
on the GUI thread (`CLAUDE.md`, "Long work off the GUI thread"); this was the one that had been left.

**How.** `show(path)` starts a plain `threading.Thread` (HDF5 only, no OME-Zarr read, so the `QThreadPool` rule does not apply) and the
line is put into the status on the GUI thread when it is in. The newest request wins: a line for a path that is no longer the current
scan file (another session was opened meanwhile) is dropped. Until the line is in, the status reads "Reading the scan file...". A path with no file
says "No scan yet." at once.

**One read, two readers.** The same read hands its :class:`~.scan_store.ScanFileFacts` to ``on_facts`` (the Sensorgram's header), so the file
is not opened twice. ``show(path, status=False)`` refreshes only the facts (after a scan, whose own message stays in the status); a status asked
for by an earlier request that a newer one overtook is still given when the newest read is in.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal

from .scan_store import ScanFileFacts, read_file_facts

logger = logging.getLogger(__name__)

NO_SCAN_TEXT = "No scan yet."
READING_TEXT = "Reading the scan file..."


class ScanFileLine(QObject):
    _done = pyqtSignal(int, object, object)  # request number, path, ScanFileFacts | None: thread -> GUI thread hand-off

    def __init__(
        self,
        set_status: Callable[[str], None],
        current_path: Callable[[], Path | None],
        parent: QObject | None = None,
        describe: Callable[[Path], ScanFileFacts | None] = read_file_facts,
        on_facts: Callable[[Path | None, ScanFileFacts | None], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._set_status = set_status
        self._current_path = current_path
        self._describe = describe
        self._on_facts = on_facts
        self._request = 0
        self._status_wanted = False  # a request asked for the status line and its answer has not been shown yet
        self._done.connect(self._on_done)

    def show(self, path: Path | None, *, status: bool = True) -> None:
        """Read the facts of `path` (GUI thread) and give them to ``on_facts``; ``status``: also put the line into the status. No path or no
        file: "No scan yet." / no facts at once; otherwise the file is read on a thread."""
        self._request += 1
        self._status_wanted = self._status_wanted or status
        if path is None or not path.exists():  # nothing to read (a stat, not an HDF5 open): no need to wait for a thread
            self._deliver(path, None)
            return
        if status:
            self._set_status(READING_TEXT)
        number = self._request

        def read() -> None:
            try:
                facts = self._describe(path)
            except Exception:  # nothing may escape a thread silently; the line is only a convenience
                logger.exception("Reading the scan file's description failed")
                facts = None
            self._done.emit(number, path, facts)

        threading.Thread(target=read, name="scan-file-line", daemon=True).start()

    def _on_done(self, number: int, path: object, facts: object) -> None:
        if number != self._request or path != self._current_path():
            return  # a newer request exists, or the session changed while the file was being read
        self._deliver(path if isinstance(path, Path) else None, facts if isinstance(facts, ScanFileFacts) else None)

    def _deliver(self, path: Path | None, facts: ScanFileFacts | None) -> None:
        if self._status_wanted:
            self._status_wanted = False
            self._set_status(facts.line() if facts is not None else NO_SCAN_TEXT)
        if self._on_facts is not None:
            self._on_facts(path, facts)
