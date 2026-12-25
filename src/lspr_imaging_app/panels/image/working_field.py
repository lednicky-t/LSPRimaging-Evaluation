"""The working field of the frame the Image panel shows, for its background estimate (`corrections/field_of_view.py`).

Made from the same frames and matrices as the scan's (`analysis/scan.py`: the cube's spectral frames, each frame's
`CorrectionsModule.affine_for`), so a displayed pixel and an analysed pixel are the same number. Read on the GUI thread when the
panel builds a `RenderRequest`; the render thread only gets the result.
"""

from __future__ import annotations

from collections.abc import Callable

from ...image_tools.corrections.field_of_view import WorkingField
from ...image_tools.corrections.module import CorrectionsModule


def frame_working_field(
    transforms: CorrectionsModule,
    wavelengths: list[float],
    is_spectral: Callable[[int, float], bool] | None,
    frame: tuple[int, float],
) -> WorkingField | None:
    """The working field of ``frame`` among the spectral frames of its cube (``wavelengths``: every wavelength of the cube;
    ``is_spectral`` None = all are spectral). None when there is nothing outside it (chromatic correction off, one wavelength)."""
    cube = int(frame[0])
    spectral = [float(w) for w in wavelengths if is_spectral is None or is_spectral(cube, float(w))]
    if len(spectral) < 2:
        return None
    return WorkingField.of(transforms.affine_for(frame), [transforms.affine_for((cube, w)) for w in spectral])
