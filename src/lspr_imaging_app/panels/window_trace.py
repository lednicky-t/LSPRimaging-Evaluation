"""One log record each time a floating plot window comes onto the screen, leaves it or is closed (2026-12-06).

Why: an empty frame titled "LbL series - LSPRi Evaluation" has been left on screen by Windows, with no program behind it, and the log did not say
whether that window had been open. With these records a session shows it: ``plot_window.shown`` without a later ``plot_window.hidden`` (and no
``app.exit``) means the app ended with the window on screen. The position and size let a frame on screen be matched to the window.
"""

from __future__ import annotations

import logging

from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import QWidget

from ..applog import log_event

logger = logging.getLogger(__name__)

_EVENTS = {QEvent.Type.Show: "plot_window.shown", QEvent.Type.Hide: "plot_window.hidden", QEvent.Type.Close: "plot_window.closed"}


class _WindowTrace(QObject):
    def __init__(self, window: QWidget, name: str) -> None:
        super().__init__(window)
        self._name = name
        window.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        told = _EVENTS.get(event.type())
        if told is not None:
            try:
                frame = watched.frameGeometry()
                log_event(
                    logger, told, logging.INFO, window=self._name, x_px=frame.x(), y_px=frame.y(), width_px=frame.width(), height_px=frame.height(),
                    by_system=bool(event.spontaneous()),  # e.g. minimised with the main window, not asked for by the app
                )
            except Exception:  # noqa: BLE001 - an exception escaping a Qt virtual aborts the process in PyQt6; a log line is never worth that
                logger.warning("Could not log a %s of the %s window", told, self._name, exc_info=True)
        return False  # the window handles the event as before


def trace_window(window: QWidget, name: str) -> None:
    """Log every show, hide and close of ``window`` under ``name``; the window itself behaves as before."""
    _WindowTrace(window, name)
