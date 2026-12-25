"""The cursor readout of the Image panel: the "(col, row) = value" text on the canvas's top-left corner, and the pixel lookup behind it.

Split out of `panel.py` (maintainability audit item D, batch 2); this class
also owns the label. `CursorOverlay` (panels/cursor_overlay.py, shared with the Histogram plot) calls `value_at` and `set_text`.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pyqtgraph as pg
from lspr_ui import get_active_theme
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel, QWidget

from .no_data import format_pixel_value


class CursorReadout:
    def __init__(self, viewport: QWidget, image_item: pg.ImageItem, *, value_changed: Callable[[float | None], None]) -> None:
        """``viewport``: the canvas viewport the label is drawn on. ``image_item``: the item holding the displayed pixels.
        ``value_changed(value)``: the intensity under the cursor, or ``None`` once the readout is off or the pixel has no value."""
        self._image_item = image_item
        self._value_changed = value_changed
        # Cursor readout text lives on the canvas, top-left (maintainer)
        # - the toggle itself sits in the "General" group.
        self.label = QLabel(viewport)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.label.move(6, 6)
        self.label.hide()

    def restyle(self) -> None:
        theme = get_active_theme()
        self.label.setStyleSheet(
            f"color: {theme.text_primary}; background: rgba(0, 0, 0, 140); padding: 1px 4px; border-radius: 2px;"
        )

    def set_text(self, text: str) -> None:
        """Sink for `CursorOverlay`: shows *text* in the canvas's top-left
        corner, hides the label for an empty string."""
        self.restyle()
        self.label.setText(text)
        self.label.adjustSize()
        self.label.setVisible(bool(text))
        self.label.raise_()
        if not text:
            self._value_changed(None)

    def value_at(self, view_x: float, view_y: float) -> tuple[float, float, str] | None:
        """Floors to the pixel under the cursor and reads its displayed
        intensity - `_image_item.image` is exactly what is on screen
        (post crop/rotate/mask/CC/background, `_on_rendered`'s own float32
        array), so this reads no state this panel doesn't already own.
        **A pointer outside the frame (but over the panel) reads the nearest edge pixel**: the crosshair keeps
        following the pointer along the frame's edge instead of stopping where the last update before leaving
        happened to land (updates are rate-limited, `READOUT_RATE_HZ`), as other image programs do. `None` only
        while there is no image."""
        image = self._image_item.image
        if image is None:
            return None
        height, width = image.shape[:2]
        if height == 0 or width == 0 or not (np.isfinite(view_x) and np.isfinite(view_y)):
            return None
        col = min(max(int(np.floor(view_x)), 0), width - 1)
        row = min(max(int(np.floor(view_y)), 0), height - 1)
        value = float(image[row, col])
        self._value_changed(value if np.isfinite(value) else None)
        return col + 0.5, row + 0.5, f"({col}, {row}) = {format_pixel_value(value)}"
