# Persistent masks start at a frame; the Scope toggles show what the frame has (2026-12-04)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

Status: **built, unseen by eye**. Engineering priority served: 1 (a mask is applied exactly to the frames it was meant for, and the highlighted Scope button says what an edit will do) and 2 (older sessions resolve to the same mask on every frame). Changes sections of `mask_rows_2026-10-16.md` (which mask kind a cube row mark means, the right-click menus).

## 1. The question

Individual masks and ROI changes were marked on the slider rows, but the ribbon's Scope buttons (Persistent / Individual) never reacted: they were only a setting for the next edit. So the screen could show an individual mask while "Persistent" was highlighted, and a Persistent edit made there was invisible on that frame and changed other frames.

## 2. Rules (maintainer's)

A mask on a frame is read in one of two ways. **Individual** is an exception: that frame reads it instead of the persistent mask (nothing is layered). **Persistent** holds from its frame on until the next persistent mask.

| Frame on screen | The Scope buttons show | Clicking the other button |
|---|---|---|
| has an individual mask | Individual | makes it persistent from this frame on (**replaces** a persistent mask starting here) |
| is where a persistent mask starts | Persistent | makes it individual; the frames after go back to the persistent mask before |
| has nothing of its own | your last choice | changes no data; the next edit uses it |

- ROIs follow the same table **per cube**, converting all ROI changes of the cube together. The first cube holds the start layout and stays Persistent. ROIs were deliberately left per cube.
- Each conversion is one undo step with a status-bar sentence.
- The order does not matter: "add B, then switch to Persistent" and "switch, then add B" give the same result.
- A persistent edit on a frame that has an individual mask removes that exception in the same undo step, so the frame shows what was just drawn.
- A passing event (A) on one frame together with a lasting one (B): that frame individual with A+B, the next frame persistent with B.

## 3. "From this frame on" means recording order

Within a cube, "after" is the order the frames were recorded: by image time stamps when **every** frame of that cube has one, otherwise by ascending wavelength (`image_tools/mask/frame_order.py` `acquisition_order`). Which of the two was used is logged once per dataset (`mask.frame_order`). Across cubes it is the cube order.

## 4. Data and format: session schema 1.20 -> 1.21

- `MaskChange.whole_cube` (`image_tools/mask/model.py`): a persistent change of a 1.20 or older session. It applies from the start of its cube, while `frame` stays the frame it was drawn at (the geometry its pixels are in).
- In `session.json`, a persistent entry that starts at a frame carries `"from_frame": true` (`storage/session.py`). No mark = whole cube, so **old sessions need no migration** and resolve to the same mask on every frame (`tests/unit/test_lspri_mask_frame_persistence.py`, random timelines against the old rule).
- `SCAN_ALGORITHM_VERSION` unchanged: stored numbers of an old session stay valid.
- **A build older than 1.21 opening a newer session** (minor bump): it reads a mid-cube mask as holding from the start of its cube, keeps only one persistent mask per cube, warns, and never saves over the file.
- Mask PNG export names an old whole-cube mask `..._persistent-cube.png`, and `masks_index.csv` says from which frame each one applies.

## 5. Where it lives

| What | File |
|---|---|
| Lookup (individual, else the latest persistent start at or before the frame), edits, conversions, `own_scope`, `persistent_points` (cube -> start wavelengths) | `image_tools/mask/module.py` |
| Recording order | `image_tools/mask/frame_order.py` |
| The toggle rule, shared by Mask and ROIs: user's choice vs what the frame has (`scope_changed` / `choice_changed`; `set_scope` never converts, `pick` is a click) | `image_tools/scope_choice.py`, `image_tools/mask_scope.py`, `roi/scope.py` |
| What "own" and "convert" mean for each | `panels/image/scope_binding.py` |
| Slider rows: `>` = persistent start(s); the wavelength row now shows persistent starts too; menus | `panels/image/mask_rows.py` |

Only the user's choice is remembered between launches, not what a frame happens to show.

## 6. Worth knowing

- With your choice on Individual, stepping onto a frame where a persistent mask (or ROI layout, including the first cube) starts shows Persistent, and an edit there is persistent. Stepping off returns to your choice.
- An old whole-cube mask counts as starting at its cube's first recorded frame. The toggle converts it at that frame; the cube row's "Make it individual" goes to the frame it was drawn at.

## 6a. Extend a mask to the start of its cube (2026-12-22)

**Why** (maintainer): an ignore mask is drawn at the reference frame (usually the first cube, at the reference wavelength). As a persistent mask it held only from
that wavelength on, so the wavelengths recorded before it in that cube had no mask, although dust or a scratch is there for the whole measurement.

**What:** *Extend mask to the start of this cube* (image right-click, while the frame reads such a mask) and *Extend it to the start of this cube (450 nm)*
(right-click on its mark in either Mask row). `MaskModule.extend_mask_to_cube_start` turns the change into a `whole_cube` one. That is the kind older sessions
already use, so **no format change**: in `session.json` it is an entry without `"from_frame"`.
- The pixels are not resampled: they stay in the geometry of the frame they were drawn at, and are warped from there, as any mask.
- One undo step.

**Offered only when it changes something and hides nothing:**
- the recording order is known;
- the mask starts in this cube after its first recorded frame;
- no other persistent mask of the cube starts before it.

Frames of the cube with an individual mask keep it. The scan's out-of-date check sees the change like any mask edit, so the earlier frames need **Update**.

Considered and not built: moving the mask to the first wavelength (resamples the pixels into another wavelength's geometry, not exactly reversible), and a
persistent kind that runs backwards too (blurs the "until the next persistent mask" rule). A mask that must also cover *earlier cubes* (when the reference
cube is not the first) would need new data, a format change; not needed so far (the reference cube is usually the first).

## 7. Right-click on the image (added later the same day)

With the Mask tab open, a right-click anywhere on the image (not only on a mask pixel) offers Mask > Convert to selection, Delete mask and Clear whole mask; a frame without a mask and no selection has no menu. **Delete mask (this frame only / from this frame on)** follows the Scope buttons and leaves the frame empty (`MaskModule.delete_mask_here`, one undo step); where an earlier persistent mask would show through, an empty mask is stored to stop it. This differs from "Delete" on a slider row mark, which removes that entry and lets the earlier mask return. Code: `panels/image/mask_menu_actions.py` `pointer_entries`.
