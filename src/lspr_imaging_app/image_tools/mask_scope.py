"""Which timeline a mask edit lands in: persistent (from this frame on) or individual (this exact (cube, wavelength) frame only).

One tiny shared object, mirroring ``active_tool.py``'s ``ActiveToolModule``, so every toggle shows and drives the same state. The
rule of what it shows and what a click does is `scope_choice.py` (2026-12-04): the frame's own mask where it has one, else the
user's choice. `panels/image/scope_binding.py` connects it to the mask. Two out-of-sync toggles would make "which scope does
Add / Subtract use" ambiguous, a real correctness risk for where an edit lands.

The choice is not undoable and not part of the document; a conversion made by a click is (`MaskModule`'s commands).
"""

from __future__ import annotations

import enum

from PyQt6.QtCore import QObject

from .scope_choice import ScopeChoice


class MaskScope(enum.Enum):
    PERSISTENT = "persistent"
    INDIVIDUAL = "individual"


class MaskScopeModule(ScopeChoice):
    """The Mask's Scope (`scope_choice.py`); ``where`` is a frame ``(cube, wavelength)``."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(MaskScope.PERSISTENT, parent)
