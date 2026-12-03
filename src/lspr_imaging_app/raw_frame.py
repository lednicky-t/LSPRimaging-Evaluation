"""One camera frame saved as `RawImage_<N>.raw` (2026-12-03): the header and the pixels.

Layout, little-endian: a 20-byte header - width (uint32), height (uint32), bytes per pixel (uint16), bit depth (uint16),
camera frame counter (uint64) - followed by width x height uint16 pixels, row by row (the first `width` values are the top
row). Nothing is compressed and there is nothing after the pixels, so a file's size follows from its header; a file of any
other size is refused rather than read in part. Pixel values are the camera's own (10-bit data stays 0..1023): no scaling.

N counts the frames of the whole run from 1, one LED after the other (`dataset/raw_stack.py` turns N into cube and
wavelength). Like `plane_reader.py`, which uses this, it needs only numpy, so scan and export worker processes can read
frames without loading the rest of the app.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np

RAW_SUFFIX = ".raw"
RAW_NAME_PATTERN = re.compile(r"^RawImage_(?P<number>\d+)\.raw$", re.IGNORECASE)

_HEADER = struct.Struct("<IIHHQ")
HEADER_BYTES = _HEADER.size  # 20


@dataclass(frozen=True, slots=True)
class RawFrameHeader:
    width: int
    height: int
    bit_depth: int
    frame_counter: int

    @property
    def file_bytes(self) -> int:
        """The size a complete file with this header has (2 bytes per pixel)."""
        return HEADER_BYTES + 2 * self.width * self.height


def raw_frame_number(name: str) -> int | None:
    """N of a file named `RawImage_N.raw` (N >= 1), else None."""
    match = RAW_NAME_PATTERN.match(name)
    if match is None:
        return None
    number = int(match.group("number"))
    return number if number >= 1 else None


def _parse_header(data: bytes, name: str) -> RawFrameHeader:
    if len(data) < HEADER_BYTES:
        raise ValueError(f"{name}: shorter than the {HEADER_BYTES}-byte RAW header.")
    width, height, bytes_per_pixel, bit_depth, frame_counter = _HEADER.unpack_from(data)
    if width < 1 or height < 1 or bytes_per_pixel != 2 or not 1 <= bit_depth <= 16:
        raise ValueError(f"{name}: unsupported RAW header ({width} x {height}, {bytes_per_pixel} bytes/pixel, {bit_depth}-bit).")
    return RawFrameHeader(width=width, height=height, bit_depth=bit_depth, frame_counter=frame_counter)


def read_raw_header(path: str | Path) -> RawFrameHeader:
    with open(path, "rb") as handle:
        return _parse_header(handle.read(HEADER_BYTES), Path(path).name)


def read_raw_frame(path: str | Path) -> np.ndarray:
    """The frame as a new, writable (height, width) uint16 array. Raises ValueError for a file whose size does not match
    its header (a cut-off write, or not this format)."""
    name = Path(path).name
    with open(path, "rb") as handle:
        header = _parse_header(handle.read(HEADER_BYTES), name)
        pixels = np.empty((header.height, header.width), dtype="<u2")
        got = handle.readinto(memoryview(pixels).cast("B"))
        if got != pixels.nbytes or handle.read(1):
            raise ValueError(f"{name}: the file size does not match its header (expected {header.file_bytes:,} bytes).")
    return pixels.astype(np.uint16, copy=False)
