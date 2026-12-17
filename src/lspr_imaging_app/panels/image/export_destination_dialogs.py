"""The OME-Zarr tab's two questions about the destination folder (2026-12-17, `docs/ome_zarr_tab_audit_2026-12-17.md` B1, B2).

Screen purpose: before an export starts, (1) say that the folder holds exports that were interrupted and offer to delete them; (2) when the
export's name is already used, ask whether to keep both (the new one gets a free name) or replace the old one.
Main user actions: Delete them / Keep them / Cancel; Keep both / Replace / Cancel.
Important states: an interrupted export that is the only copy of an earlier export (a replacement stopped half-way) is listed with how to
restore it and is never deleted from here.
Validation rules: Replace names what is deleted with the old export (its sessions); Keep both is the default button.
Error messages: none here; the caller reports a failed deletion in the status bar.
"""

from __future__ import annotations

import html

from PyQt6.QtWidgets import QMessageBox, QWidget

from ...dataset import export_destination as ed

KEEP_BOTH = "keep_both"
REPLACE = "replace"
DELETE = "delete"
KEEP = "keep"


def ask_name_taken(parent: QWidget | None, destination_name: str, folder: str, free_name: str, sessions: int) -> str | None:
    """`KEEP_BOTH`, `REPLACE` or None (cancelled)."""
    box = QMessageBox(QMessageBox.Icon.Question, "Export: name already used", f"{destination_name} already exists in {folder}.", parent=parent)
    lost = (f", with its {sessions} session{'s' if sessions != 1 else ''} (ROIs, masks, scan results)" if sessions else "")
    box.setInformativeText(
        f"Keep both: the new export is saved as {free_name}.\n\n"
        f"Replace: the earlier export is deleted once the new one has finished{lost}. This cannot be undone."
    )
    keep_both = box.addButton("Keep both", QMessageBox.ButtonRole.AcceptRole)
    replace = box.addButton("Replace", QMessageBox.ButtonRole.DestructiveRole)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(keep_both)
    box.exec()
    clicked = box.clickedButton()
    box.deleteLater()
    if clicked is keep_both:
        return KEEP_BOTH
    if clicked is replace:
        return REPLACE
    return None


def _leftover_line(leftover: ed.Leftover) -> str:
    size = ed.describe_size(leftover.size_bytes)
    if leftover.kind == ed.KIND_ONLY_COPY:
        return (f"<li>{html.escape(leftover.path.name)} ({size}): the only copy of {html.escape(leftover.final_name)}, whose replacement "
                f"did not finish. Rename it to <b>{html.escape(leftover.final_name)}</b> to restore it; it is not deleted.</li>")
    what = "an export that did not finish" if leftover.kind == ed.KIND_PARTIAL else "an earlier export that was replaced"
    return f"<li>{html.escape(leftover.path.name)} ({size}): {what}</li>"


def ask_leftovers(parent: QWidget | None, leftovers: list[ed.Leftover]) -> str | None:
    """`DELETE` (delete the deletable ones, then export), `KEEP` (export, delete nothing) or None (cancel the export)."""
    deletable = [item for item in leftovers if item.deletable]
    box = QMessageBox(QMessageBox.Icon.Warning, "Interrupted exports", "", parent=parent)
    if deletable:
        total = ed.describe_size(sum(item.size_bytes for item in deletable))
        box.setText(f"This folder holds {len(deletable)} interrupted export folder{'s' if len(deletable) != 1 else ''} ({total}). "
                    "They cannot be opened as datasets.")
    else:
        box.setText("This folder holds an earlier export that was moved aside and not restored.")
    box.setInformativeText("<ul>" + "".join(_leftover_line(item) for item in leftovers) + "</ul>")
    delete = box.addButton("Delete them", QMessageBox.ButtonRole.DestructiveRole) if deletable else None
    keep = box.addButton("Keep them" if deletable else "Continue", QMessageBox.ButtonRole.AcceptRole)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(keep)
    box.exec()
    clicked = box.clickedButton()
    box.deleteLater()
    if delete is not None and clicked is delete:
        return DELETE
    if clicked is keep:
        return KEEP
    return None
