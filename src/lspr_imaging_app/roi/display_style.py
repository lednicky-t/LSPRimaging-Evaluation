"""How ROIs are drawn: the one place the Sample / Reference display style lives.

Read by every view of the ROIs (the Image panel's overlay, the ROI table's colour dots), written only by the
ribbon controls through `set`. Display-only (cosmetic): it never changes a ROI or a result. Remembered across
restarts by the Image panel (`restore_ui_state`), which fills this object once at start.

``sample.color`` is the colour of a ROI that has **no colour of its own** (a ROI in a group, or one coloured by
hand, keeps its own `AreaRoi.sample_color_hex`). Which colour a ROI is shown in is `color_rule()` (`roi/color_rule.py`):
a reference ROI in a group wears ``reference.color`` unless ``references_take_group_color`` is on.
"""

from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QObject, pyqtSignal

from .color_rule import DEFAULT_REFERENCE_COLOR_HEX, RoiColorRule
from .palette import DEFAULT_ROI_COLOR_HEX

DEFAULT_SAMPLE_COLOR = DEFAULT_ROI_COLOR_HEX
DEFAULT_REFERENCE_COLOR = DEFAULT_REFERENCE_COLOR_HEX

_FIELDS = ("visible", "color", "alpha")


@dataclass
class RoiCircleStyle:
    visible: bool
    color: str  # "#rrggbb"
    alpha: float  # 0..1


class RoiDisplayStyle(QObject):
    changed = pyqtSignal(str)  # "sample" | "reference": that kind's style changed

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.sample = RoiCircleStyle(True, DEFAULT_SAMPLE_COLOR, 1.0)
        self.reference = RoiCircleStyle(True, DEFAULT_REFERENCE_COLOR, 1.0)
        self.references_take_group_color = False  # the Color groups… window's "Reference ROIs too"

    def color_rule(self) -> RoiColorRule:
        """The colour rule with the colours as they are now."""
        return RoiColorRule(self.sample.color, self.reference.color, self.references_take_group_color)

    def set_references_take_group_color(self, on: bool) -> None:
        """Whether a group's reference ROIs show the group's colour (on) or the Reference colour (off)."""
        if bool(on) != self.references_take_group_color:
            self.references_take_group_color = bool(on)
            self.changed.emit("reference")

    def style(self, kind: str) -> RoiCircleStyle:
        """The style of ``"sample"`` or ``"reference"``."""
        return self.sample if kind == "sample" else self.reference

    def set(self, kind: str, field: str, value: object) -> None:
        """Change one field of a kind's style and tell every view."""
        if field not in _FIELDS:
            raise ValueError(f"field must be one of {_FIELDS}, got {field!r}")
        setattr(self.style(kind), field, value)
        self.changed.emit(kind)
