"""``BackgroundModule`` (sketch §7 "Background", §10).

Owns ``BackgroundSettings``. Emits ``background_model_changed``
(computational - a global-impact change per sketch §6, touches every cell).

**Real command method built 2026-09-21**, replacing the scaffold stub -
and correcting a wrong assumption the 2026-09-20 scaffold made in the
process. The original stub was:

```python
def fit_from_image(self, image: np.ndarray) -> None:
    self._model = estimate.estimate_background(image)
```

Two problems, found by actually running it (`estimate.estimate_background`
raised `AttributeError` - no such function exists in `estimate.py`; see
`git blame`/the build log for how this was caught): first, the obvious
bug - `estimate.py` only ever defined `flatten_background()` (estimate
*and* apply combined in one call, per that file's own docstring at the
time - the estimate/apply split was still deferred future work then; it
was built later the same day, see `apply.py`/`estimate.py`'s own
docstrings - but even with that split, the *module* level still has no
fitted model to cache, for the second reason below). Second, a deeper one
the docstring's "owns the fitted background model"
framing had baked in: checking `processing/preprocess.py` on `develop`
(the real caller) shows `flatten_background()` is invoked **live, inline,
per rendered frame**, from `BackgroundSettings` fields directly - there is
no persisted "fitted model" object anywhere in the current app for this
stage, unlike Chromatic's genuinely-stored per-(cube, wavelength) affine
models. `BackgroundSettings` itself confirms this: every field is a
parameter/toggle, none is a result. So this module's honest job today is
what `GeometryModule` already does - **own settings**, not fit-and-cache a
model - and `set_flatten_background_settings()` below replaces
`fit_from_image`/`model()` entirely rather than fixing them in place.

**One combined command, not six granular ones** - deliberately unlike
`GeometryModule`'s per-toggle setters. Checked the old app's actual UI
wiring (`gui/main_window.py`'s `_update_image_processing_settings`) rather
than assuming: it's a settings-panel-with-an-Apply-button (every
Background field read from its widget and written in one call, one
`_push_undo_point("Image processing")` for the whole group), not
per-field live-editing the way Geometry's crop/rotate/flip toolbar buttons
are. Matched that shape - one command, one undo entry, same label.
"""

from __future__ import annotations

import logging
from dataclasses import replace

from PyQt6.QtCore import QObject, pyqtSignal

from ...diagnostics import instrumented
from ...undo import FunctionCommand, undo_manager
from .model import BINNING_OPTIONS, BackgroundComputationalChange, BackgroundSettings

_LOGGER = logging.getLogger(__name__)


def _binning_option(binning: object) -> int:
    """A stored binning as one of `BINNING_OPTIONS` (2026-12-16, audit S4): the largest option not above it (1 for anything
    smaller or unreadable). A session holding another value (hand-edited, e.g. 3) used to compute with it while the tab showed
    "2x2"; now what is shown is what is computed, and the change is logged."""
    try:
        value = int(binning)
    except (TypeError, ValueError):
        value = 1
    option = max([o for o in BINNING_OPTIONS if o <= value], default=1)
    if option != binning:
        _LOGGER.warning("Background binning %r in the session is not an option; using %dx%d", binning, option, option)
    return option


BACKGROUND_UNDO_LABEL = "Background removal settings"
"""The undo step's label (was "Image processing", the old app's group name, until 2026-12-16)."""


class BackgroundModule(QObject):
    """Owns background-flatten settings for the active dataset."""

    background_model_changed = pyqtSignal(BackgroundComputationalChange)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._settings = BackgroundSettings()

    # -- query interface ------------------------------------------------

    def settings(self) -> BackgroundSettings:
        """A defensive copy - the caller's own; mutating it has no effect
        on this module's state, since command methods are the only way to
        change it (same guarantee `GeometryModule.settings()` makes)."""
        return replace(self._settings)

    # -- session restore ------------------------------------------------

    @instrumented("BackgroundModule.restore_settings")
    def restore_settings(self, settings: BackgroundSettings) -> None:
        """Replace this module's whole state as a session load, not a user
        edit - not undo-tracked, but does emit, for the same reasons
        `GeometryModule.restore_settings` documents."""
        self._settings = replace(settings, flatten_background_binning=_binning_option(settings.flatten_background_binning))
        self.background_model_changed.emit(BackgroundComputationalChange(reason="session_restored"))

    # -- commands -----------------------------------------------------------

    @instrumented("BackgroundModule.set_flatten_background_settings")
    def set_flatten_background_settings(
        self,
        *,
        enabled: bool,
        sigma_px: float,
        binning: int,
        exclude_area_rois: bool,
        exclude_mask: bool,
        exclusion_dilation_px: int,
    ) -> None:
        """Set every background-flatten field at once - matching the old
        app's own "Apply" grouping (see module docstring). A no-op (no
        undo entry) if every value already matches, same convention as
        every other command in this codebase."""
        new = BackgroundSettings(
            flatten_background_enabled=bool(enabled),
            flatten_background_sigma_px=max(float(sigma_px), 0.0),
            flatten_background_binning=max(int(binning), 1),
            flatten_background_exclude_area_rois=bool(exclude_area_rois),
            flatten_background_exclude_mask=bool(exclude_mask),
            flatten_background_exclusion_dilation_px=max(int(exclusion_dilation_px), 0),
        )
        old = replace(self._settings)
        if old == new:
            return

        def apply() -> None:
            self._settings = replace(new)
            self.background_model_changed.emit(BackgroundComputationalChange(reason="flatten_background_settings"))

        def revert() -> None:
            self._settings = replace(old)
            self.background_model_changed.emit(BackgroundComputationalChange(reason="flatten_background_settings"))

        apply()
        undo_manager.push(FunctionCommand(BACKGROUND_UNDO_LABEL, undo_fn=revert, redo_fn=apply))
