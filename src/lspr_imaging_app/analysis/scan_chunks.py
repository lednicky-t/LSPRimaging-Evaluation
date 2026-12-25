"""Reading whole cubes of a ``scan.h5`` array faster than h5py does, with the same numbers.

**Why.** ``scan.h5`` keeps each big per-cube array (``mean``, ``std``, the pixel counts) as one compressed chunk per cube: shuffle + gzip
(`scan_store._COMPRESSION`). h5py decompresses those chunks one after the other on one core: on the LbL session (1,973 cubes x 3,754 ROIs) that is
most of the ~22 s the start-up spends reading the file. Here the chunks are taken from the file as they are stored (``read_direct_chunk``: the
compressed bytes, no decoding) and unpacked on a few threads: ``zlib`` inflates them and lets the other threads run meanwhile, and the shuffle is
undone with a numpy transpose (the shuffle filter stores byte 0 of every value, then byte 1, ...; the transpose puts each value's bytes back
together).

**Same numbers.** The decoded bytes are the stored values exactly; the cast to the caller's type (float32 -> float64) is exact. A chunk whose
decoding is not exactly the one above is read by h5py itself: a dataset with other filters or another chunk shape, a chunk stored with a filter
skipped (HDF5 does that when compression would make it larger), or one that does not inflate to its expected size. A cube never written (no chunk
in the file) gets the dataset's fill value, as h5py gives it. Pinned against h5py by ``tests/unit/test_lspri_scan_chunks.py``.

**Threads.** A small fixed pool (`lspr_core.perf` ``pool_threads(READ_THREADS_CAP)``); h5py lets one thread into the HDF5 library at a time, so the
raw reads take turns while the inflating runs side by side. Every chunk lands in its own row: the result does not depend on the thread count.
"""

from __future__ import annotations

import zlib
from concurrent.futures import ThreadPoolExecutor

import h5py
import numpy as np
from lspr_core.perf import get_runtime

H5Z_FILTER_DEFLATE = 1
H5Z_FILTER_SHUFFLE = 2
READ_THREADS_CAP = 4
"""More threads did not read faster on the 4-core laptop (measured 2026-12-25): the raw reads take turns in the HDF5 library."""


def _decodable(dataset: h5py.Dataset) -> bool:
    """The dataset is stored as this module decodes it: one chunk per row of the first axis, shuffle then gzip, little-endian numbers."""
    if dataset.chunks is None or tuple(dataset.chunks) != (1, *dataset.shape[1:]) or dataset.dtype.kind not in "fiu":
        return False
    if dataset.dtype.byteorder == ">" or not hasattr(dataset.id, "get_chunk_info_by_coord"):
        return False
    plist = dataset.id.get_create_plist()
    return [plist.get_filter(i)[0] for i in range(plist.get_nfilters())] == [H5Z_FILTER_SHUFFLE, H5Z_FILTER_DEFLATE]


def read_rows(dataset: h5py.Dataset, rows: slice, dtype: np.dtype | type | None = None) -> np.ndarray:
    """Rows ``rows`` (a slice with step 1) of a per-cube ``scan.h5`` array as ``dtype`` (None: the stored type): the same values as
    ``dataset.astype(dtype)[rows]``. The file must stay open until this returns."""
    dtype = np.dtype(dataset.dtype if dtype is None else dtype)
    start, stop, step = rows.indices(dataset.shape[0])
    if step != 1 or not _decodable(dataset):
        return dataset.astype(dtype)[rows] if dtype != dataset.dtype else dataset[rows]
    n = max(0, stop - start)
    out = np.empty((n, *dataset.shape[1:]), dtype=dtype)
    if n == 0:
        return out
    stored = dataset.dtype
    row_shape = dataset.shape[1:]
    row_bytes = stored.itemsize * int(np.prod(row_shape, dtype=np.int64))
    zeros = (0,) * (dataset.ndim - 1)

    def one(k: int) -> None:
        coord = (start + k, *zeros)
        if dataset.id.get_chunk_info_by_coord(coord).byte_offset is None:  # never written: the fill value, as h5py gives it
            out[k] = dataset.fillvalue
            return
        filter_mask, raw = dataset.id.read_direct_chunk(coord)
        data = zlib.decompress(raw) if filter_mask == 0 else b""
        if len(data) != row_bytes:  # a filter skipped for this chunk, or not what was expected: h5py decodes it
            out[k] = dataset[start + k]
            return
        shuffled = np.frombuffer(data, dtype=np.uint8).reshape(stored.itemsize, -1)
        out[k] = shuffled.T.copy().view(stored).reshape(row_shape)  # undo the shuffle; the assignment casts exactly

    threads = min(n, get_runtime().pool_threads(READ_THREADS_CAP))
    if threads <= 1:
        for k in range(n):
            one(k)
        return out
    with ThreadPoolExecutor(max_workers=threads, thread_name_prefix="scan-chunk-read") as pool:
        for _ in pool.map(one, range(n)):  # (consumed so that an error in a thread is raised here)
            pass
    return out
