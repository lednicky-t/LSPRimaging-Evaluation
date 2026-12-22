"""What an OME-Zarr export of a dataset would be, before it is written: its image shape and stored type
(`probe_ome_zarr_export_shape`), its folder name, and a summary of its settings that can be compared with an export already on disk
(`OmeZarrExportSummary`: `describe_new_ome_zarr_export`, `read_existing_ome_zarr_summary`, `compare_ome_zarr_summaries`).

Read-only: nothing here writes. The writer is `ome_zarr_export.py`; the Export tab and the Dataset manager show these summaries.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np


from lspr_imaging_app.image_tools.geometry.model import GeometrySettings
from lspr_imaging_app.image_tools.geometry.transform import (
    apply_spatial_preprocessing,
)

from .model import ImageDataset
from ..plane_reader import (
    OME_ZARR_ARRAY_DIRNAME,
    OME_ZARR_LSPR_KEY,
    _ome_zarr_group_cached,
    _require_ome_zarr_support,
)
from .io import _load_image_array_native


def probe_ome_zarr_export_shape(
    dataset: ImageDataset,
    preprocessing: GeometrySettings | None,
) -> tuple[int, int, np.dtype]:
    """Determine the (height, width, dtype) an OME-Zarr export of this dataset
    would produce, without running the full export. Used both by the exporter
    itself and by the GUI to name/compare a destination folder before export
    actually starts, so the two must stay in exact agreement.

    The dtype is the source's (2026-10-20): a rotated export of uint16 data stays uint16 (rounded; the pixels the
    rotation creates are stored as 0 and listed in the `valid_mask` array) instead of float32, which doubled the
    file for the sake of NaN corners. Rounding adds 0.29 counts RMS against a pixel noise of ~490
    (docs/rotated_zarr_export_interpolation_2026-10-20.md).
    """
    records = sorted(dataset.records, key=lambda record: (int(record.key.spectral_cube_index), float(record.key.wavelength_nm)))
    if not records:
        raise ValueError("No images are available for OME-Zarr export.")
    apply_image_tools = preprocessing is not None and bool(getattr(preprocessing, "image_tools_enabled", False))
    first_image = _load_image_array_native(str(records[0].path))
    if first_image.ndim != 2:
        raise ValueError("OME-Zarr export expects 2D image planes.")
    if np.issubdtype(first_image.dtype, np.integer):
        target_dtype = np.dtype(np.uint16 if first_image.dtype.itemsize <= 2 else first_image.dtype)
    else:
        target_dtype = np.dtype(np.float32)
    if apply_image_tools:
        first_image = apply_spatial_preprocessing(first_image, preprocessing)
    height, width = first_image.shape[:2]
    return int(height), int(width), target_dtype


def format_ome_zarr_dtype_tag(dtype: np.dtype) -> str:
    kind_prefix = {"u": "u", "i": "i", "f": "f"}.get(np.dtype(dtype).kind, np.dtype(dtype).kind)
    return f"{kind_prefix}{np.dtype(dtype).itemsize * 8}"


_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")


def sanitize_ome_zarr_export_name(name: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", name.strip()).strip("_")
    return cleaned or "export"


def build_ome_zarr_export_folder_name(
    name: str,
    *,
    width: int,
    height: int,
    spectral_cube_count: int,
    wavelength_count: int,
    chunk_size_px: int,
    shard_mode: str,
    compression_enabled: bool,
    dtype: np.dtype,
    chunk_shape: tuple[int, int] | None = None,
) -> str:
    """Compact, human-scannable folder name: name + the parameters that most
    affect what the dataset actually contains (size, spectral_cube_index/wavelength count,
    chunking/sharding, compression, dtype). Collision-safety against a
    same-named-but-different export is handled separately by comparing the
    destination's actual saved metadata, not by this name alone.
    """
    safe_name = sanitize_ome_zarr_export_name(name)
    shard_tag = "F" if shard_mode == "per_spectral_cube" else "I"
    compression_tag = "Z" if compression_enabled else "N"
    dtype_tag = format_ome_zarr_dtype_tag(dtype)
    chunk_tag = (
        f"{int(chunk_shape[1])}x{int(chunk_shape[0])}"
        if chunk_shape is not None and chunk_shape[0] != chunk_shape[1]
        else f"{int(chunk_size_px)}"
    )
    return (
        f"{safe_name}_{int(width)}x{int(height)}_{int(spectral_cube_count)}x{int(wavelength_count)}"
        f"_c{chunk_tag}{shard_tag}{compression_tag}_{dtype_tag}.ome.zarr"
    )


@dataclass
class OmeZarrExportSummary:
    width: int
    height: int
    spectral_cube_count: int
    wavelength_count: int
    chunk_size_px: int
    shard_mode: str
    compression_enabled: bool
    dtype_str: str
    image_tools_applied: bool
    rotation_angle_deg: float = 0.0
    flip_horizontal: bool = False
    flip_vertical: bool = False
    crop: tuple[int, int, int, int] | None = None
    pixel_size_um: tuple[float, float] | None = None
    source_folder: str | None = None
    chunk_shape: tuple[int, int] | None = None
    """(height, width) of a chunk; ``None`` = square `chunk_size_px`."""
    frame: tuple[int, int, int, int] | None = None
    """Stored window (x0, y0, width, height) of the exported image; ``None`` = the whole image."""

    @property
    def chunk_hw(self) -> tuple[int, int]:
        return self.chunk_shape if self.chunk_shape is not None else (self.chunk_size_px, self.chunk_size_px)

    def field_lines(self) -> list[tuple[str, str]]:
        shard_label = "1 spectral cube per file" if self.shard_mode == "per_spectral_cube" else "1 image per file"
        ch, cw = self.chunk_hw
        lines = [
            ("Image size", f"{self.width} x {self.height} px"),
            ("Spectral cubes x wavelengths", f"{self.spectral_cube_count} x {self.wavelength_count}"),
            ("Chunk / shard", f"{cw}px, {shard_label}" if cw == ch else f"{cw} x {ch}px, {shard_label}"),
            ("Compression", "lz4 + bitshuffle" if self.compression_enabled else "none"),
            ("Dtype", self.dtype_str),
            ("Image tools", "applied (linked)" if self.image_tools_applied else "not applied (raw pixels)"),
        ]
        if self.image_tools_applied:
            lines.append(("Rotation", f"{self.rotation_angle_deg:.2f} deg" if abs(self.rotation_angle_deg) > 1e-9 else "none"))
            flips = [label for enabled, label in ((self.flip_horizontal, "horizontal"), (self.flip_vertical, "vertical")) if enabled]
            lines.append(("Flip", ", ".join(flips) if flips else "none"))
            lines.append(("Crop", f"x={self.crop[0]}, y={self.crop[1]}, w={self.crop[2]}, h={self.crop[3]}" if self.crop else "none"))
        if self.frame is not None:
            x0, y0, fw, fh = self.frame
            lines.append(("Export frame", f"from x={x0}, y={y0} (negative = padded), {fw} x {fh} px"))
        if self.pixel_size_um is not None:
            lines.append(("Pixel size", f"{self.pixel_size_um[0]:.4f} x {self.pixel_size_um[1]:.4f} um/px"))
        if self.source_folder:
            lines.append(("Source folder", self.source_folder))
        return lines


def describe_new_ome_zarr_export(
    dataset: ImageDataset,
    preprocessing: GeometrySettings | None,
    *,
    chunk_size_px: int,
    compression_enabled: bool,
    shard_mode: str,
    chunk_shape: tuple[int, int] | None = None,
    frame: tuple[int, int, int, int] | None = None,
) -> OmeZarrExportSummary:
    height, width, target_dtype = probe_ome_zarr_export_shape(dataset, preprocessing)
    if frame is not None:
        width, height = int(frame[2]), int(frame[3])
    if chunk_shape is not None and chunk_shape[0] == chunk_shape[1]:
        chunk_size_px, chunk_shape = int(chunk_shape[0]), None
    apply_image_tools = preprocessing is not None and bool(getattr(preprocessing, "image_tools_enabled", False))
    crop_tuple = None
    rotation_angle_deg = 0.0
    flip_horizontal = False
    flip_vertical = False
    pixel_size_um = None
    if apply_image_tools and preprocessing is not None:
        rotation_angle_deg = float(preprocessing.rotation_angle_deg)
        flip_horizontal = bool(preprocessing.flip_horizontal)
        flip_vertical = bool(preprocessing.flip_vertical)
        crop = preprocessing.crop
        if crop.enabled and crop.width > 0 and crop.height > 0:
            crop_tuple = (int(crop.x), int(crop.y), int(crop.width), int(crop.height))
        if bool(getattr(preprocessing, "calibration_enabled", False)):
            pixel_size_um = (float(preprocessing.microns_per_pixel_x), float(preprocessing.microns_per_pixel_y))
    return OmeZarrExportSummary(
        width=width,
        height=height,
        spectral_cube_count=len(dataset.spectral_cube_indices),
        wavelength_count=len(dataset.wavelengths_nm),
        chunk_size_px=int(chunk_size_px),
        shard_mode=str(shard_mode),
        compression_enabled=bool(compression_enabled),
        dtype_str=str(target_dtype),
        image_tools_applied=apply_image_tools,
        rotation_angle_deg=rotation_angle_deg,
        flip_horizontal=flip_horizontal,
        flip_vertical=flip_vertical,
        crop=crop_tuple,
        pixel_size_um=pixel_size_um,
        source_folder=str(dataset.folder),
        chunk_shape=(int(chunk_shape[0]), int(chunk_shape[1])) if chunk_shape is not None else None,
        frame=tuple(int(v) for v in frame) if frame is not None else None,
    )


def read_existing_ome_zarr_summary(destination: Path, *, loaded: bool = False) -> OmeZarrExportSummary | None:
    """Read back an existing OME-Zarr export's saved parameters for comparison
    against a prospective new export. Returns None if `destination` isn't a
    recognized LSPR OME-Zarr export (missing/foreign content, or unreadable).

    ``loaded=True``: `destination` is the dataset the app has open; its group is the one the plane readers already opened
    (`plane_reader._ome_zarr_group_cached`) instead of a fresh open, which parses the whole ``zarr.json`` again (15.5 MB on
    the 71,685-plane LbL dataset: a 3.5 s frozen window at every dataset open, `gui.stall` 2026-12-01).
    """
    if not destination.exists():
        return None
    try:
        zarr, _, _, _ = _require_ome_zarr_support()
        from zarr.storage import LocalStore

        group = _ome_zarr_group_cached(str(destination)) if loaded else zarr.open_group(store=LocalStore(str(destination)), mode="r")
        lspr_attrs = dict(group.attrs.get(OME_ZARR_LSPR_KEY, {}))
        if not lspr_attrs:
            return None
        array = group[OME_ZARR_ARRAY_DIRNAME]
        spectral_cube_count, wavelength_count, height, width = array.shape
        image_tools = lspr_attrs.get("image_tools") or {}
        crop = image_tools.get("crop")
        pixel_size = lspr_attrs.get("pixel_size_um")
        shard_mode = str(lspr_attrs.get("shard_mode", "per_image"))
        if shard_mode == "per_frame":  # legacy value from before the frame -> spectral cube rename
            shard_mode = "per_spectral_cube"
        shape_attr = lspr_attrs.get("chunk_shape_px")
        chunk_shape = (int(shape_attr[0]), int(shape_attr[1])) if shape_attr and shape_attr[0] != shape_attr[1] else None
        frame_attr = lspr_attrs.get("export_frame")
        frame = (
            (int(frame_attr["origin_x"]), int(frame_attr["origin_y"]), int(frame_attr["width"]), int(frame_attr["height"]))
            if frame_attr else None
        )
        return OmeZarrExportSummary(
            chunk_shape=chunk_shape,
            frame=frame,
            width=int(width),
            height=int(height),
            spectral_cube_count=int(spectral_cube_count),
            wavelength_count=int(wavelength_count),
            chunk_size_px=int(lspr_attrs.get("chunk_size_px", 0)),
            shard_mode=shard_mode,
            compression_enabled=str(lspr_attrs.get("compression", "none")) != "none",
            dtype_str=str(lspr_attrs.get("dtype", "")),
            image_tools_applied=bool(lspr_attrs.get("image_tools_applied", False)),
            rotation_angle_deg=float(image_tools.get("rotation_angle_deg", 0.0)),
            flip_horizontal=bool(image_tools.get("flip_horizontal", False)),
            flip_vertical=bool(image_tools.get("flip_vertical", False)),
            crop=(int(crop["x"]), int(crop["y"]), int(crop["width"]), int(crop["height"])) if crop else None,
            pixel_size_um=(float(pixel_size["x"]), float(pixel_size["y"])) if pixel_size else None,
            source_folder=lspr_attrs.get("source_folder"),
        )
    except Exception:  # noqa: BLE001 - not an LSPR OME-Zarr export: no metadata, not an error (logged at debug)
        # Expected whenever the destination isn't a recognized LSPR OME-Zarr export
        # (e.g. an unrelated folder, or a partially-written one) — not an error.
        logging.getLogger("lspr_imaging_app.io").debug(
            "Destination %s is not a readable LSPR OME-Zarr export.", destination, exc_info=True
        )
        return None


def compare_ome_zarr_summaries(
    existing: OmeZarrExportSummary,
    new: OmeZarrExportSummary,
) -> tuple[bool, list[tuple[str, str, str]]]:
    """Compare two export summaries field-by-field. Returns (all_match, rows),
    where rows is (field_label, existing_value, new_value) for every field
    present on either side (fields only one side has show as "-" on the other).
    """
    existing_lines = dict(existing.field_lines())
    new_lines = dict(new.field_lines())
    all_labels = list(existing_lines.keys())
    all_labels += [label for label in new_lines.keys() if label not in existing_lines]
    rows: list[tuple[str, str, str]] = []
    all_match = True
    for label in all_labels:
        existing_value = existing_lines.get(label, "-")
        new_value = new_lines.get(label, "-")
        if existing_value != new_value:
            all_match = False
        rows.append((label, existing_value, new_value))
    return all_match, rows
