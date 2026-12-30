"""The LbL and S_bulk plot windows draw their plot after they are on the screen, never inside `show()`.

Why: drawing a plot window can take a while (one line per ROI or group, hundreds of them), and while the GUI thread draws, Windows gets no answer
from the app. Drawn inside `show()`, the new window has no picture until the drawing ends; when Windows was kept waiting for seconds while such a
window was moved from one screen to another with a different scale, Windows left an empty frame of it on screen that only a log-off removed
(`docs/lbl_window_ghost_frame_2026-12-30.md`). So a window comes up with its last picture first (the items are kept between redraws), and the new
picture is drawn one event-loop turn after that first paint: the old result stays on screen until the new one is ready.

It also draws once per opening: the window's owner hands it new lines when it is on screen (`on_screen`), and the window draws by itself only when
nothing did.
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QEvent, QObject, QTimer
from PyQt6.QtWidgets import QWidget


class DrawAfterShown(QObject):
    """Each time `window` comes on screen, calls `draw` once, in the event-loop turn after the window's first paint. Hidden again before that
    paint: nothing is called. A window that is never painted (shown minimised) is drawn when it first is."""

    def __init__(self, window: QWidget, draw: Callable[[], None]) -> None:
        super().__init__(window)
        self._window = window
        self._draw = draw
        self._waiting = False  # shown, not painted yet
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)  # the next turn of the event loop: the first paint is on the screen by then
        self._timer.timeout.connect(self._run)
        window.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.Show:
            self._waiting = True
        elif kind == QEvent.Type.Hide:
            self._waiting = False
            self._timer.stop()
        elif kind == QEvent.Type.Paint and self._waiting:
            self._waiting = False
            self._timer.start()  # never draw inside a paint
        return False  # the window handles every event as before

    def _run(self) -> None:
        if self._window.isVisible():
            self._draw()
