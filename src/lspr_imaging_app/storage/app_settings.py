"""App-level settings - the one thing that isn't scoped to a dataset or a
session: which dataset to reopen on launch, theme, window
geometry, and named panel-layout-preset blobs.

Before this module, the rewrite had **no app-level persistence at all** -
`panels/layout_presets.py`'s own docstring flagged "not persisted across
restarts yet - no app-level settings/QSettings layer in the rewrite" for
both theme and layout presets. This is that layer, built once so every
future app-level setting is one more dataclass field, not a new mechanism.

**A JSON file, not `QSettings`** - same reasoning `storage/session.py` is
Qt-free: testable with zero Qt, and inspectable/resettable like the other
settings files this suite already writes. Lives in the shared per-user
suite config directory (`platformdirs.user_config_dir("lspr-suite")`) that
`lspr_acq_shell.user_profile` already uses for `lspr_settings.json`/
`lspr_users.json`, under its own filename so it can collide with neither
that nor the stable LSPRi app's own `QSettings("LSPR", "LSPRImaging")`
registry key while both are launchable side by side from the Suite
Launcher.

**What is deliberately dataset/session-scoped instead, and stays out of
this file**: which *session* is active for a given dataset -
`storage/session_index.py`'s `sessions/index.json` lives inside the
dataset's own `home` folder, not here, so that choice travels with the
dataset (e.g. copied to another machine) rather than being tied to one
machine's app settings. This file only remembers the last dataset's
**path**, which is inherently machine-specific.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

from platformdirs import user_config_dir

from ..applog.events import log_event  # the events module, not the package: `applog.setup` imports Qt
from ..atomic_files import write_bytes_atomic
from .ui_state_keys import migrate_legacy_fields

logger = logging.getLogger(__name__)

APP_SETTINGS_SCHEMA_NAME = "lspri_rewrite_app_settings"
APP_SETTINGS_SCHEMA_VERSION = "1.1"
# 1.1 (2026-10-07): 26 per-panel fields moved into `ui_state` (see `ui_state_keys.py`);
# a 1.0 file is migrated on load, additive for older readers (unknown keys are ignored).

_SETTINGS_FILENAME = "lspri_eva_rewrite_settings.json"


def default_settings_path() -> Path:
    return Path(user_config_dir("lspr-suite", appauthor=False)) / _SETTINGS_FILENAME


@dataclass
class AppSettings:
    """One field per concern - same "one field per owning thing" shape as
    `session.SessionState`, so a new app-level setting is one field plus one
    line in `load_app_settings`/`save_app_settings`, not a new mechanism."""

    last_dataset_folder: str | None = None
    auto_reopen_last_dataset: bool = True
    theme: str = "dark"
    # base64-encoded QByteArray from QMainWindow.saveGeometry()/saveState() -
    # kept as plain strings here so this file stays Qt-free and testable
    # without a QApplication; the caller (app_rewrite.py) does the QByteArray
    # <-> base64 conversion.
    main_window_geometry: str | None = None
    main_window_state: str | None = None
    active_layout_preset: str | None = None
    layout_presets: dict[str, str] = field(default_factory=dict)
    # (Removed 2026-11-11 with the Workflow panel: `auto_apply_preset_on_stage_change`,
    # `active_workflow_stage`, `expanded_subsections`. A settings file that still has
    # them loads fine: `_decode` ignores keys it does not know.)
    # Everything a user can change in a control (Export options, toggles, picks,
    # the Histogram's display options, the Image panel's view and overlays, the
    # Chromatic tab's values, the highlight range...), as "area/name" -> JSON
    # value; see `panels/ui_state.py`. The keys wired by hand, their defaults and
    # the retired fields they replaced are one table: `storage/ui_state_keys.py`.
    ui_state: dict[str, object] = field(default_factory=dict)


def _decode(payload: dict) -> AppSettings:
    known = {f.name for f in fields(AppSettings)}
    kwargs = {key: value for key, value in payload.items() if key in known}
    if not isinstance(kwargs.get("layout_presets"), dict):
        kwargs.pop("layout_presets", None)
    if not isinstance(kwargs.get("ui_state"), dict):
        kwargs.pop("ui_state", None)
    # Older settings files keep per-panel values as top-level fields.
    ui_state = dict(kwargs.get("ui_state", {}))
    if migrate_legacy_fields(payload, ui_state):
        kwargs["ui_state"] = ui_state
    try:
        return replace(AppSettings(), **kwargs)
    except (TypeError, ValueError):
        logger.warning("Ignoring an undecodable app settings file; using defaults", exc_info=True)
        return AppSettings()


def load_app_settings(path: Path | None = None) -> AppSettings:
    """Read the app settings file, or defaults if there isn't one yet.

    A missing file is the ordinary first-ever-launch case, not an error -
    same contract as `session.load_session`'s `None`. A file that is
    unreadable, isn't this schema, or is a future major version also falls
    back to defaults (unlike `load_session`, which raises): losing a
    dataset-scoped session file would look identical to a dataset that was
    never analyzed, which matters; losing app-level convenience settings
    (last folder, theme, window size) does not - starting fresh is a safe,
    silent recovery here, not a data-loss risk."""
    path = path if path is not None else default_settings_path()
    if not path.is_file():
        return AppSettings()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("Could not read app settings at %s; using defaults", path, exc_info=True)
        return AppSettings()
    if not isinstance(payload, dict) or payload.get("schema_name") != APP_SETTINGS_SCHEMA_NAME:
        logger.warning("App settings at %s are not recognised; using defaults", path)
        return AppSettings()
    version = str(payload.get("schema_version", "0.0"))
    if version.split(".")[0] != APP_SETTINGS_SCHEMA_VERSION.split(".")[0]:
        logger.warning(
            "App settings at %s are schema version %s, which this build "
            "(supporting %s) cannot read; using defaults",
            path, version, APP_SETTINGS_SCHEMA_VERSION,
        )
        return AppSettings()
    return _decode(payload)


def settings_file_bytes(state: AppSettings) -> bytes:
    """The settings file's contents for ``state``. `asdict` copies every nested dict and list, so the bytes never change
    when ``state`` does afterwards."""
    payload = {
        "schema_name": APP_SETTINGS_SCHEMA_NAME,
        "schema_version": APP_SETTINGS_SCHEMA_VERSION,
        **asdict(state),
    }
    return json.dumps(payload, indent=2).encode("utf-8")


def save_app_settings(state: AppSettings, path: Path | None = None) -> Path:
    """Write the settings now, on the calling thread (tests, tools). The running app writes through `BackgroundSettingsFile`."""
    path = path if path is not None else default_settings_path()
    write_bytes_atomic(path, settings_file_bytes(state))
    return path


SAVE_AT_QUIT_TIMEOUT_S = 5.0
"""How long `BackgroundSettingsFile.close()` (quit) waits for the last write. The file is ~20 KB and is written in a few ms on a quiet
disk; this only bounds a disk that has stopped answering, so the app still closes."""


class BackgroundSettingsFile:
    """Writes the app settings file on a background thread, so the GUI thread never waits for the disk.

    **Why:** the file is written ~0.4 s after any remembered control changes (`panels/ui_state.py`). On a quiet disk that takes ~4 ms,
    but while the disk is busy (the last dataset reopening at launch reads thousands of zarr files) every step of the write (temporary
    file, write, fsync, rename) waited, and the window froze for 0.4-1.0 s (`docs/settings_write_off_gui_thread_2026-12-27.md`).

    - `save(state)` runs on the caller's thread and only turns ``state`` into bytes (`settings_file_bytes`, under 1 ms): the live
      settings are read there and nowhere else. The bytes go to one plain `threading.Thread`, which writes them with
      `atomic_files.write_bytes_atomic` (temporary file, fsync, rename: unchanged).
    - **Newest wins:** one waiting slot. A save made while a write runs replaces the one waiting behind it; every save holds the whole
      file, so the newest one includes the older ones' changes. One thread, so writes never overlap and the file ends with the newest.
    - **A failed write** (disk full, file locked) is logged as a WARNING with the reason; the settings in memory are kept, and the next
      save writes them all again.
    - `close()` (quit, after the last `save`) waits up to `SAVE_AT_QUIT_TIMEOUT_S` for the waiting and running writes. A save after
      `close()` is written at once on the caller's thread, so nothing handed over late is lost.

    Qt-free: a test drives it with plain calls and a ``write`` of its own."""

    def __init__(self, path: Path | None = None, write: Callable[[Path, bytes], object] = write_bytes_atomic) -> None:
        self._path = path if path is not None else default_settings_path()
        self._write = write
        self._cond = threading.Condition()
        self._pending: bytes | None = None
        self._writing = False
        self._closed = False
        self._thread: threading.Thread | None = None

    @property
    def path(self) -> Path:
        return self._path

    def save(self, state: AppSettings) -> None:
        data = settings_file_bytes(state)
        with self._cond:
            if not self._closed:
                self._pending = data
                if self._thread is None:
                    self._thread = threading.Thread(target=self._run, name="app-settings-writer", daemon=True)
                    self._thread.start()
                self._cond.notify_all()
                return
        self._write_logged(data)  # after close(): the worker is gone, so write here

    def wait_idle(self, timeout_s: float | None = None) -> bool:
        """Block until nothing waits or is being written. ``False`` on timeout."""
        with self._cond:
            return self._cond.wait_for(lambda: self._pending is None and not self._writing, timeout_s)

    def close(self, timeout_s: float = SAVE_AT_QUIT_TIMEOUT_S) -> bool:
        """Finish the waiting and running writes, then stop the thread. ``False`` (and a WARNING) when they did not finish in time;
        the thread is a daemon, so a disk that has stopped answering cannot keep the app from closing."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()
            thread = self._thread
        if thread is None:
            return True
        thread.join(timeout_s)
        if thread.is_alive():
            logger.warning(
                "The app settings were still being written to %s after %.0f s at quit; the latest changes may not be saved",
                self._path, timeout_s,
            )
            return False
        return True

    def _run(self) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._pending is not None or self._closed)
                data = self._pending
                if data is None:
                    return  # closed, and nothing left to write
                self._pending = None
                self._writing = True
            try:
                self._write_logged(data)
            finally:
                with self._cond:
                    self._writing = False
                    self._cond.notify_all()

    def _write_logged(self, data: bytes) -> None:
        start = time.perf_counter()
        try:
            self._write(self._path, data)
        except Exception:  # noqa: BLE001 - the writer thread must survive it; reported, and the next save tries again
            logger.warning("Could not save the app settings to %s; they are kept in memory and saved with the next change", self._path, exc_info=True)
            return
        log_event(logger, "app_settings.write", logging.DEBUG, write_ms=round((time.perf_counter() - start) * 1000.0, 1), bytes=len(data))


class SettingsWriter:
    """The one write path into `AppSettings` for app-level state (last dataset, theme, window and dock layout, Preferences). Everything
    a panel's controls change goes through the `UiStateStore` instead (`panels/ui_state.py`), which batches its own writes.

    `on_settings_changed` writes the settings out (the app passes `BackgroundSettingsFile.save`, which writes off the GUI thread); None keeps them in memory only (tests)."""

    def __init__(self, settings: AppSettings, on_settings_changed: Callable[[AppSettings], None] | None) -> None:
        self.settings = settings
        self._on_settings_changed = on_settings_changed

    def persist(self, **changes: object) -> None:
        for key, value in changes.items():
            setattr(self.settings, key, value)
        if self._on_settings_changed is not None:
            self._on_settings_changed(self.settings)
