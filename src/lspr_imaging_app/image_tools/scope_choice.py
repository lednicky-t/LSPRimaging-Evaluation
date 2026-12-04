"""The Persistent / Individual choice behind the Mask's and the ROIs' Scope toggles (2026-12-04, maintainer rule).

The toggle shows what the frame (ROIs: the cube) on screen **has**, and where it has nothing of its own, the user's last choice:

- it has its own mask / ROI change: its kind is shown, and clicking the other one **converts** it (one undo step);
- it has none (it follows an earlier one, or there is none): the user's choice is shown, a click changes no data, and the next
  edit uses it.

So the highlighted button is always what an edit does. This class holds the choice (interaction state, not part of the
document; remembered between launches) and asks two functions it is given (`bind`): what is there, and how to convert it.
Unbound it is just the choice.
"""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import QObject, pyqtSignal


class ScopeChoice(QObject):
    scope_changed = pyqtSignal(object)  # what applies where the user is now: what the toggle shows
    choice_changed = pyqtSignal(object)  # the user's own choice: what is remembered

    def __init__(self, initial: object, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._choice = initial
        self._shown = initial
        self._own: Callable[[object], object] | None = None
        self._convert: Callable[[object], bool] | None = None

    def bind(self, own: Callable[[object], object], convert: Callable[[object], bool]) -> None:
        """``own(where)``: the scope of what `where` (`None`: where the user is now) has itself, `None` if nothing.
        ``convert(scope)``: make what is there now of that scope; ``False`` = refused (it says why itself)."""
        self._own, self._convert = own, convert
        self.refresh()

    def choice(self):
        return self._choice

    def scope(self, where: object = None):
        """What an edit at `where` (`None`: where the user is now) uses."""
        own = None if self._own is None else self._own(where)
        return self._choice if own is None else own

    def set_scope(self, scope: object) -> None:
        """Set the user's choice. Changes no data (a click on the toggle is `pick`)."""
        if scope != self._choice:
            self._choice = scope
            self.choice_changed.emit(scope)
        self.refresh()

    def pick(self, scope: object) -> None:
        """A click on the toggle: convert what is here if it is of the other kind, and take `scope` as the choice."""
        own = None if self._own is None else self._own(None)
        if own is not None and own != scope and not self._convert(scope):
            self._shown = self.scope()
            self.scope_changed.emit(self._shown)  # refused: put the buttons back
            return
        self.set_scope(scope)

    def refresh(self) -> None:
        """What is on screen may have changed (frame, mask, ROIs)."""
        now = self.scope()
        if now != self._shown:
            self._shown = now
            self.scope_changed.emit(now)
