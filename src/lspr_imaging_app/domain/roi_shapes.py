"""ROI shapes and borders (phase 2 of ``docs/roi_shapes_and_linking_plan_2026-11-18.md``). Pure: no Qt, no files, imports nothing from the app.

A ROI's *shape* is what its own region is: a :class:`Circle`, a :class:`Rectangle` (rotated about its centre) or a :class:`MaskShape` (a pixel
mask). Its *border* is the built-in reference region: the pixels whose distance from the shape's edge is between the **gap** ``g`` and ``g + t``
(``t`` = thickness), measured outwards from the edge (a negative gap starts the border inside the shape). For a circle of radius ``R`` that is the
ring ``R + g <= |p - c| <= R + g + t``, the ring the scan always used; the border is therefore defined from the shape, so it follows the shape
when the shape is resized.

``AreaRoi.border`` is ``None`` for "the shared default border" (``AreaRoiDetectionSettings.default_border()``), a :class:`Border` for the ROI's
own, and ``NO_BORDER`` for none.

Units: pixels, in the processed image space (rotation, flip and crop applied), like every ROI coordinate. Angles: degrees, positive turns the
rectangle clockwise as seen on the screen (the image y axis points down).
"""

from __future__ import annotations

from dataclasses import dataclass

import math

import numpy as np


@dataclass(slots=True, eq=False)
class RoiMask:
    """Cropped boolean mask of an irregular region.

    ``mask`` is cropped to its bounding box, not full-image sized; (x0, y0) is the top-left corner of that box in processed-image pixel
    coordinates. Equal when the corner and the pixels are equal (a plain dataclass ``==`` would compare numpy arrays)."""

    x0: int
    y0: int
    mask: np.ndarray

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, RoiMask):
            return NotImplemented
        return self.x0 == other.x0 and self.y0 == other.y0 and np.array_equal(self.mask, other.mask)

    __hash__ = None  # type: ignore[assignment]  # mutable and array-valued


@dataclass(frozen=True, slots=True)
class Circle:
    diameter_px: float


@dataclass(frozen=True, slots=True)
class Rectangle:
    """``width_px`` along the rectangle's own x axis, ``height_px`` along its y axis; both turned by ``angle_deg`` about the ROI centre."""

    width_px: float
    height_px: float
    angle_deg: float = 0.0


@dataclass(frozen=True, slots=True, eq=False)
class MaskShape:
    """A free-form region: its pixels, in the processed-image space the ROI lives in (see :class:`RoiMask`)."""

    mask: RoiMask

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, MaskShape):
            return NotImplemented
        return self.mask == other.mask

    __hash__ = None  # type: ignore[assignment]


Shape = Circle | Rectangle | MaskShape

SHAPE_CIRCLE, SHAPE_RECTANGLE, SHAPE_MASK = "circle", "rectangle", "mask"
SHAPE_KINDS = (SHAPE_CIRCLE, SHAPE_RECTANGLE, SHAPE_MASK)


def shape_kind(shape: Shape) -> str:
    """``"circle"``, ``"rectangle"`` or ``"mask"``."""
    if isinstance(shape, Circle):
        return SHAPE_CIRCLE
    if isinstance(shape, Rectangle):
        return SHAPE_RECTANGLE
    if isinstance(shape, MaskShape):
        return SHAPE_MASK
    raise TypeError(f"not a ROI shape: {shape!r}")


def whole_pixels(value: float) -> int:
    """``value`` (pixels) rounded to the nearest whole pixel, a half going away from zero (+0.5 -> 1, -0.5 -> -1: a wheel step up and down moves a pixel map equally far;
    Python's own ``round`` would send both halves to the nearest even number)."""
    return int(math.floor(abs(float(value)) + 0.5)) * (1 if value >= 0 else -1)


def shifted_mask(mask: RoiMask, dx: int, dy: int) -> RoiMask:
    """The same pixels ``dx`` columns and ``dy`` rows further on (whole pixels). A pixel map is moved like this and never resampled: a fractional move would blur its
    edge into grey pixels and the ROI would measure other pixels than the ones it was drawn on. The array is shared, not copied (a mask is never edited in place)."""
    return RoiMask(int(mask.x0) + int(dx), int(mask.y0) + int(dy), mask.mask)


@dataclass(frozen=True, slots=True)
class Border:
    """The built-in reference region of a shape: ``gap_px`` from its edge, ``thickness_px`` wide (>= 0). ``enabled=False``: no border."""

    gap_px: float
    thickness_px: float
    enabled: bool = True

    def __post_init__(self) -> None:
        if not (float(self.thickness_px) >= 0.0):  # also rejects NaN
            raise ValueError(f"a border's thickness must be >= 0, got {self.thickness_px!r}")

    @classmethod
    def from_ring_diameters(cls, sample_diameter_px: float, inner_diameter_px: float, outer_diameter_px: float) -> Border:
        """The border of a circle of ``sample_diameter_px`` whose ring runs from ``inner_diameter_px`` to ``outer_diameter_px`` (as ROIs
        were described before gap + thickness): same clamping as the old ring (inner >= 0, outer >= inner), and arithmetic arranged so that
        :func:`ring_radii` gives back exactly those radii (exact whenever the subtractions are, i.e. for any ordinary ring; tested)."""
        sample_radius = max(float(sample_diameter_px), 0.0) / 2.0
        inner_radius = max(float(inner_diameter_px), 0.0) / 2.0
        outer_radius = max(float(outer_diameter_px) / 2.0, inner_radius)
        return cls(inner_radius - sample_radius, outer_radius - inner_radius)


NO_BORDER = Border(0.0, 0.0, enabled=False)


def effective_border(own: Border | None, default: Border) -> Border:
    """The border a ROI uses: its own, else the shared default (``None`` means "follow the default")."""
    return default if own is None else own


def border_switched_off(own: Border | None, default: Border) -> Border | None:
    """``own`` (``None`` = the shared default) with its on / off switch turned off, **gap and thickness kept** so `border_switched_on` brings the same rim back. ``own`` itself
    (the same object) when it is off already."""
    current = effective_border(own, default)
    if not current.enabled:
        return own
    return Border(current.gap_px, current.thickness_px, enabled=False)


def border_switched_on(own: Border | None, default: Border) -> Border | None:
    """``own`` with its switch turned on: the numbers it kept while it was off, or the shared default's when it never had a rim of its own size (``NO_BORDER``, thickness 0).
    ``own`` itself (the same object, so ``None`` stays "follow the default") when it is on already."""
    current = effective_border(own, default)
    if current.enabled:
        return own
    if float(current.thickness_px) > 0.0:
        return Border(current.gap_px, current.thickness_px)
    return Border(default.gap_px, default.thickness_px)


def ring_radii(circle: Circle, border: Border) -> tuple[float, float]:
    """``(inner_radius, outer_radius)`` of a circle's border ring, in pixels: ``R + g`` (never below 0) and that plus the thickness. The one
    place the ring radii are computed, in this order, so every reader (scan, drawing, tables) gets the same float64 numbers."""
    inner = max(max(float(circle.diameter_px), 0.0) / 2.0 + float(border.gap_px), 0.0)
    return inner, inner + float(border.thickness_px)


def ring_diameters(circle: Circle, border: Border) -> tuple[float, float]:
    """The same ring as ``(inner_diameter, outer_diameter)``: what the ROI table and the ring-resize gestures show."""
    inner, outer = ring_radii(circle, border)
    return inner * 2.0, outer * 2.0



def reach_radius(shape: Shape, center_x: float, center_y: float) -> float:
    """Radius of the circle about ``(center_x, center_y)`` that holds the whole shape: a circle's radius, a rectangle's half diagonal, and for
    a mask the distance to the far corner of its bounding box. For code that only needs "how far from the centre can this ROI reach"
    (a background exclusion zone, a read box), never for deciding which pixels belong to the ROI."""
    if isinstance(shape, Circle):
        return float(shape.diameter_px) / 2.0
    if isinstance(shape, Rectangle):
        return math.hypot(float(shape.width_px), float(shape.height_px)) / 2.0
    height, width = shape.mask.mask.shape[:2]
    left, top = float(shape.mask.x0) - 0.5, float(shape.mask.y0) - 0.5
    return math.hypot(max(abs(left - center_x), abs(left + width - center_x)), max(abs(top - center_y), abs(top + height - center_y)))


MASK_BORDER_SLACK_PX = 1.5
"""Extra radius a mask's border needs beyond ``reach + gap + thickness`` (:func:`border_reach_radius`). The border of a mask is read off a distance
map at whole pixels: the (source-space) point a target pixel maps to is snapped to its nearest pixel (at most 0.71 px away, along a diagonal) and
that pixel is in the border when its centre is within ``gap + thickness + 0.5`` of a mask pixel's centre (the edge lies half a pixel out), and every
mask pixel centre is within the reach of the centre. So a border pixel lies at most 0.71 + 0.5 = 1.21 px beyond ``reach + gap + thickness``; 1.5
rounds that up. Measured worst case: 0.49 px (4,000 random masks, five affines, 2026-11-18; 0 under the identity). Pinned against the rasterizer by
``tests/unit/test_lspri_roi_shape_reach.py`` (with no slack at all, 1 pair in 1,500 that meet is missed)."""


def border_reach_radius(shape: Shape, center_x: float, center_y: float, border: Border) -> float:
    """Radius of the circle about ``(center_x, center_y)`` that holds every pixel of the shape's **border**, in the ROI's own (source) space. For a
    circle that is the outer radius of its ring (:func:`ring_radii`). For a rectangle it is its :func:`reach_radius` plus how far the border
    reaches beyond the edge, ``max(gap + thickness, 0)`` (every border point is within that of the rectangle, and the rectangle is within its
    reach of the centre). A mask adds :data:`MASK_BORDER_SLACK_PX` for the way its distance map is read. Only for code that asks "how far can this
    ROI's border reach" (which ROIs can touch which, which pixels to read); never for deciding which pixels are in the border. Call it only for a
    border that is enabled."""
    if isinstance(shape, Circle):
        return ring_radii(shape, border)[1]
    reach = reach_radius(shape, center_x, center_y) + max(float(border.gap_px) + float(border.thickness_px), 0.0)
    return reach + MASK_BORDER_SLACK_PX if isinstance(shape, MaskShape) else reach


def scaled_shape(shape: Shape, scale: float) -> Shape:
    """The shape with its sizes multiplied by ``scale`` (a circle keeps at least 2 px across): what a ROI looks like after a chromatic
    affine of that largest stretch, for the overlay's drawing copy. A mask is not resampled (its drawing copy is only ever read for
    its centre and reach)."""
    if isinstance(shape, Circle):
        return Circle(max(float(shape.diameter_px) * scale, 2.0))
    if isinstance(shape, Rectangle):
        return Rectangle(float(shape.width_px) * scale, float(shape.height_px) * scale, shape.angle_deg)
    return shape


def remap_rectangle(rect: Rectangle, center_x: float, center_y: float, remap_point) -> Rectangle:
    """The rectangle after a rotate / flip / crop edit of the image: ``remap_point(x, y)`` maps a point of the old processed space to the new
    one. The size is unchanged (this pipeline never scales); the angle becomes that of the direction the rectangle's own x axis now
    points in. Exact for rotation, flip and crop (orthogonal maps and translations)."""
    angle = math.radians(float(rect.angle_deg))
    x0, y0 = remap_point(center_x, center_y)
    x1, y1 = remap_point(center_x + math.cos(angle), center_y + math.sin(angle))
    return Rectangle(rect.width_px, rect.height_px, math.degrees(math.atan2(y1 - y0, x1 - x0)))


def nominal_diameter(shape: Shape, center_x: float, center_y: float) -> float:
    """One diameter-like number for a ROI of any shape (twice its reach radius; a circle's own diameter), for code that only needs a size
    to scale a grouping band, a label spacing or a default (never to decide which pixels belong to the ROI)."""
    return 2.0 * reach_radius(shape, center_x, center_y)


def axis_extent(shape: Shape, *, along_x: bool) -> float:
    """The ROI's width in x (``along_x``) or its height in y, in px: a circle's diameter, a turned rectangle's
    bounding-box side, a mask's bounding-box side. For telling rows / columns of ROIs apart (`roi/ordering.grid_bands_px`),
    where a long, thin rectangle is narrow across its column even though its diagonal is long."""
    if isinstance(shape, Circle):
        return float(shape.diameter_px)
    if isinstance(shape, Rectangle):
        angle = math.radians(float(shape.angle_deg))
        cos, sin = abs(math.cos(angle)), abs(math.sin(angle))
        width, height = float(shape.width_px), float(shape.height_px)
        return width * cos + height * sin if along_x else width * sin + height * cos
    rows, columns = shape.mask.mask.shape[:2]
    return float(columns if along_x else rows)


def rectangle_signed_distance(sx: np.ndarray, sy: np.ndarray, cx: float, cy: float, rect: Rectangle) -> np.ndarray:
    """Distance of the points from the rectangle's edge, outwards positive (0 on the edge, negative inside). Exact: the outside part is the
    Euclidean distance to the rectangle, so its outer corners are rounded. (Moved from `roi/rasterize.py` on 2026-12-18 so the background
    estimate's exclusion, which may not import `roi`, uses the very same shape.)"""
    angle = np.deg2rad(float(rect.angle_deg))
    cos, sin = np.cos(angle), np.sin(angle)
    dx, dy = sx - cx, sy - cy
    u = dx * cos + dy * sin  # along the rectangle's own x axis
    v = dy * cos - dx * sin
    qx = np.abs(u) - float(rect.width_px) / 2.0
    qy = np.abs(v) - float(rect.height_px) / 2.0
    return np.hypot(np.maximum(qx, 0.0), np.maximum(qy, 0.0)) + np.minimum(np.maximum(qx, qy), 0.0)


def label_outline(shape: Shape, center_x: float, center_y: float) -> tuple[float, float, bool]:
    """What a label is placed around (`panels/image/label_placement.py`): ``(half_width, half_height, is_box)`` about the centre. A circle
    is itself (radius, radius, not a box); a rectangle its bounding box (a turned one's too); a mask the box about its centre that holds
    its bounding box (the centre is its label point, not always the middle). Until 2026-12-18 labels went around the circle of the
    reach, so beside a tall, narrow stripe rectangle a label sat half the rectangle's height away, several columns over."""
    if isinstance(shape, Circle):
        radius = float(shape.diameter_px) / 2.0
        return radius, radius, False
    if isinstance(shape, Rectangle):
        return axis_extent(shape, along_x=True) / 2.0, axis_extent(shape, along_x=False) / 2.0, True
    rows, columns = shape.mask.mask.shape[:2]
    left, top = float(shape.mask.x0) - 0.5, float(shape.mask.y0) - 0.5
    return (
        max(abs(left - center_x), abs(left + columns - center_x)),
        max(abs(top - center_y), abs(top + rows - center_y)),
        True,
    )


def shape_area_px(shape: Shape) -> float:
    """The area of a ROI's own region in px^2, for display (the ROI table's Area column): a circle's ``pi (D / 2)^2``, a rectangle's ``W x H`` (turning it changes
    nothing), a mask's number of pixels (exact). A circle's or rectangle's *measured* pixel count is a whole number that can differ from this by a pixel or two
    at the edge and moves with the centre's sub-pixel position and with each wavelength's chromatic shift, so there is no single count to show: this is the shape's
    own area. Never used to decide which pixels belong to a ROI."""
    if isinstance(shape, Circle):
        return math.pi * (float(shape.diameter_px) / 2.0) ** 2
    if isinstance(shape, Rectangle):
        return float(shape.width_px) * float(shape.height_px)
    return float(np.count_nonzero(shape.mask.mask))
