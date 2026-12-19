"""Which colour a ROI is shown in: the one rule the Image panel's overlay and the ROI table's colour dots share
(2026-12-18). Pure: no Qt. Display only: a stored colour (`AreaRoi.sample_color_hex`) is never changed by it.

* A ROI with a colour of its own (a group's member shade, or one set by hand) shows it,
* except a **reference ROI in a group** while ``references_take_group_color`` is off (the default): it wears the
  Reference colour, so a reference stays recognisable however the groups are coloured. Its stored shade is kept, so
  switching the option on shows it again. (The switch is "Reference ROIs too" in the Color groups… window.)
* A ROI with no colour of its own shows the Reference colour if it is a reference ROI, else the Sample colour.
* An **ignored** ROI (`AreaRoi.ignored`, 2026-12-19) shows `IGNORED_COLOR_HEX` whatever its own colour: grey means "left out of the numbers" in the image and
  in the table. Its stored colour is kept, so un-ignoring brings it back.
"""

from __future__ import annotations

from dataclasses import dataclass

from .palette import DEFAULT_ROI_COLOR_HEX

DEFAULT_REFERENCE_COLOR_HEX = "#38bdf8"
IGNORED_COLOR_HEX = "#7f8794"  # the one grey of an ignored ROI (overlay outline, table dot)


@dataclass(frozen=True)
class RoiColorRule:
    sample: str = DEFAULT_ROI_COLOR_HEX  # the Sample swatch: a sample ROI with no colour of its own
    reference: str = DEFAULT_REFERENCE_COLOR_HEX  # the Reference swatch
    references_take_group_color: bool = False

    def shown(self, own_hex: str | None, *, reference: bool, grouped: bool, ignored: bool = False) -> str:
        """The colour to draw for a ROI whose stored colour is ``own_hex``."""
        if ignored:
            return IGNORED_COLOR_HEX
        if reference and (own_hex is None or (grouped and not self.references_take_group_color)):
            return self.reference
        return own_hex or self.sample


DEFAULT_COLOR_RULE = RoiColorRule()  # frozen, so one shared instance is safe as a default argument
