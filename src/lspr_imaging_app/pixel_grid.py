"""The pixels the app works in, as a window of a dataset's stored planes (`docs/measured_area_reader_crop_2026-12-25.md`).

An OME-Zarr export made with "Grid aligned to the ROIs" pads the left / top of every stored plane with empty pixels, so that the file's
chunk grid lines up with the ROIs. The padding is a storage detail: the readers (`plane_reader`) hand out only the measured window, and
every position the app keeps (ROIs, masks, chromatic landmarks and fits, ...) is counted from that window's top-left pixel. A session
records the window it was made in (`SessionState.pixel_grid`), so a session made in another window is moved once when it is opened
(`storage/session_grid.py`).

Pure and Qt-free: plain numbers only.
"""

from __future__ import annotations

from dataclasses import dataclass

_WINDOW_KEYS = ("x", "y", "width", "height")
_PLANE_KEYS = ("plane_width", "plane_height")


@dataclass(frozen=True)
class PixelGrid:
    """A window of a dataset's stored planes: the stored pixel (``x``, ``y``) is the app's pixel (0, 0), and the window is ``width`` x
    ``height`` stored pixels of a stored plane of ``plane_width`` x ``plane_height``. A TIFF stack, or an export without padding, is its
    whole plane (``x = y = 0``). Built through `window` / `whole`, which check that the window lies inside its plane."""

    x: int
    y: int
    width: int
    height: int
    plane_width: int
    plane_height: int

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError(f"a pixel grid needs pixels: {self}")
        if self.x < 0 or self.y < 0 or self.x + self.width > self.plane_width or self.y + self.height > self.plane_height:
            raise ValueError(f"the window does not lie inside its stored plane: {self}")

    @classmethod
    def whole(cls, shape: tuple[int, int]) -> PixelGrid:
        """The whole of a stored plane of ``shape`` (height, width)."""
        height, width = int(shape[0]), int(shape[1])
        return cls(0, 0, width, height, width, height)

    @property
    def shape(self) -> tuple[int, int]:
        """(height, width): the shape of a plane as the app reads it."""
        return (self.height, self.width)

    @property
    def plane_shape(self) -> tuple[int, int]:
        """(height, width) of the stored plane."""
        return (self.plane_height, self.plane_width)

    def window_payload(self) -> dict:
        """The window alone, as the export records it (`lspr.export_frame.valid_region`)."""
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}

    def to_payload(self) -> dict:
        """The session file's ``pixel_grid`` block."""
        return {**self.window_payload(), "plane_width": self.plane_width, "plane_height": self.plane_height}

    @classmethod
    def from_payload(cls, payload: object) -> PixelGrid:
        """A session file's ``pixel_grid`` block. ``ValueError`` for anything but six whole numbers that make a window inside its plane."""
        return cls(*_whole_numbers(payload, _WINDOW_KEYS + _PLANE_KEYS))

    @classmethod
    def from_window_payload(cls, payload: object, plane_shape: tuple[int, int]) -> PixelGrid:
        """An export's ``valid_region`` (the window alone) on a stored plane of ``plane_shape`` (height, width). ``ValueError`` as `from_payload`."""
        return cls(*_whole_numbers(payload, _WINDOW_KEYS), int(plane_shape[1]), int(plane_shape[0]))


def _whole_numbers(payload: object, keys: tuple[str, ...]) -> list[int]:
    if not isinstance(payload, dict):
        raise ValueError(f"a pixel grid is a JSON object, not {type(payload).__name__}")
    values = []
    for key in keys:
        value = payload.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"the pixel grid's {key!r} is not a whole number: {value!r}")
        values.append(int(value))
    return values


def measured_region(frame: tuple[int, int, int, int], source_shape: tuple[int, int]) -> PixelGrid:
    """The stored pixels of an export frame that have a source pixel behind them: the window the app reads.

    ``frame`` = (origin_x, origin_y, width, height) of the stored window in the exported image's own pixels (a negative origin pads the
    left / top; `dataset/chunk_plan.export_frame`); ``source_shape`` = (height, width) of that image. The export records this window as
    `lspr.export_frame.valid_region`, and the session carry counts the carried positions from it."""
    origin_x, origin_y, width, height = (int(v) for v in frame)
    source_height, source_width = int(source_shape[0]), int(source_shape[1])
    return PixelGrid(
        x=max(-origin_x, 0),
        y=max(-origin_y, 0),
        width=min(origin_x + width, source_width) - max(origin_x, 0),
        height=min(origin_y + height, source_height) - max(origin_y, 0),
        plane_width=width,
        plane_height=height,
    )
