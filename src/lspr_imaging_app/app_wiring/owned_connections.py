"""Connections that end with a widget: a long-lived module's signal connected to a plain function that uses the widget.

**Why.** Qt cuts a connection by itself only when the receiver is a Qt object's own method (``signal.connect(widget.set_text)``). A plain
function or lambda that *uses* a widget (the wiring's closures) stays connected after the widget is deleted, and a late signal then calls
into a deleted widget: ``RuntimeError: wrapped C/C++ object ... has been deleted``, and at worst a crash. The modules (scan results,
selection, ROI toolbox, ...) can outlive a panel: a staleness check that answers after its window closed was one such late signal.

**How.** The slot is wrapped: once the owner's ``destroyed`` has fired, the wrapper does nothing. The connection itself is not cut: PyQt
gives no way to tell whether a bound signal's sender still exists, and ``disconnect`` on a signal of a deleted sender crashes the process
(the modules can be deleted before the widgets at quit).
"""

from __future__ import annotations

import inspect
from collections.abc import Callable

from PyQt6.QtCore import QObject


def _positional_count(slot: Callable[..., object]) -> int | None:
    """How many signal arguments ``slot`` takes (None: any number): PyQt hands a plain function only the arguments it accepts."""
    try:
        params = list(inspect.signature(slot).parameters.values())
    except (TypeError, ValueError):  # no signature to read (a builtin): hand it everything, as PyQt would try first
        return None
    if any(p.kind is p.VAR_POSITIONAL for p in params):
        return None
    return sum(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD) for p in params)


def connect_while_alive(owner: QObject, signal, slot: Callable[..., object]) -> None:
    """Connect ``signal`` (a bound signal of any object) to ``slot``, which then runs only while ``owner`` exists. For a slot that is
    ``owner``'s own method a plain ``connect`` does the same."""
    alive = [True]

    def owner_gone(*_args: object) -> None:  # (touches nothing of `owner`: it is being deleted)
        alive[0] = False

    owner.destroyed.connect(owner_gone)
    count = _positional_count(slot)

    def while_alive(*args: object) -> None:
        if alive[0]:
            slot(*(args if count is None else args[:count]))

    signal.connect(while_alive)
