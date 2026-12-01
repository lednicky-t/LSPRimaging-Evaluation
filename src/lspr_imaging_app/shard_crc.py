"""CRC32C (Castagnoli), the checksum of a zarr v3 shard's index.

Moved here from `io/_zarr_export_worker.py` on 2026-11-02 (layering): the export worker writes the checksum and the plane readers
(`plane_reader.py`, which sit below `io`) check it. Uses the `crc32c` package when it is installed (~30 us per index) and a pure-Python
table loop otherwise (~110-180 ms per index). Standard library only apart from that optional package, so a worker process loads it for nothing.

2026-12-01: the package is looked for **once**, at import (it was looked for on every call, and a failed import is not remembered by Python,
so a missing package also cost a module search per shard), and the slow loop says so once, as a WARNING, the first time it is used: a
missing package made OME-Zarr reads ~5000x slower in the checksum without a word (`docs/perf_resource_sanity_pass_2026-12-01.md`).
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

try:
    import crc32c as _lib  # type: ignore[import-untyped]
except ImportError:
    _lib = None

_warned = False


def _build_crc32c_table() -> list[int]:
    poly = 0x82F63B78
    table: list[int] = []
    for i in range(256):
        crc = i
        for _ in range(8):
            crc = (crc >> 1) ^ poly if crc & 1 else crc >> 1
        table.append(crc)
    return table


_CRC32C_TABLE = _build_crc32c_table()


def _crc32c_python(data: bytes) -> int:
    """The pure-Python table loop (identical result to the package; tests compare the two)."""
    crc = 0xFFFFFFFF
    for byte in data:
        crc = (crc >> 8) ^ _CRC32C_TABLE[(crc ^ byte) & 0xFF]
    return crc ^ 0xFFFFFFFF


def _crc32c(data: bytes) -> int:
    """CRC32C (Castagnoli) checksum — required by the zarr v3 shard index format."""
    if _lib is not None:
        return _lib.crc32c(data)
    global _warned
    if not _warned:  # (a race can warn twice; harmless)
        _warned = True
        logger.warning(
            "The 'crc32c' package is not installed: OME-Zarr shard checksums use a slow pure-Python loop (~110-180 ms per shard instead of "
            "~30 us). Reinstall the app's dependencies to get it back."
        )
    return _crc32c_python(data)
