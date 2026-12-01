"""A click on a greyed-out ribbon button says why it cannot act (2026-11-29).

Screen purpose (none of its own): a ribbon button that cannot act is greyed out and its tooltip says what is missing (`edit_group.py`, `bulk_group.py` ...), but that tooltip only
shows after the pointer rests on the button. A user who simply clicks it saw nothing happen. This puts the same text next to the pointer at the click, for a few seconds.

How it works: a disabled Qt widget gets no ``clicked`` signal, but an event filter still sees its mouse press (checked offscreen, Qt 6). So the filter does not enable anything and
changes nothing: the button stays greyed, nothing it does is reached, and the text is the button's own tooltip (one place to word each reason, no second copy). A button with no
tooltip is left silent. Only the left button counts.

``explain_disabled_buttons(root)`` covers the buttons that exist under `root` when it is called; a button made later needs its own call.
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, QRect, Qt
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QAbstractButton, QToolTip, QWidget

FLASH_MS = 5000  # how long the reason stays next to the pointer


class _DisabledClickHint(QObject):
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton  # type: ignore[attr-defined]
            and isinstance(watched, QAbstractButton)
            and not watched.isEnabled()
        ):
            text = watched.toolTip()
            if text:
                QToolTip.showText(QCursor.pos(), text, watched, QRect(), FLASH_MS)
        return False  # never swallows the event: a disabled button ignores it anyway


def explain_disabled_buttons(root: QWidget) -> int:
    """Make a click on any disabled button under `root` show its tooltip next to the pointer. Calling it again on the same root adds nothing. Returns how many buttons were
    covered (for a test)."""
    hint = root.findChild(_DisabledClickHint)
    if hint is None:
        hint = _DisabledClickHint(root)
    count = 0
    for button in root.findChildren(QAbstractButton):
        if not button.property("_disabled_click_hint"):  # one filter per button, however often this runs
            button.setProperty("_disabled_click_hint", True)
            button.installEventFilter(hint)
        count += 1
    return count
