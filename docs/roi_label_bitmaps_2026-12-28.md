# ROI labels on / off: bitmap cache and bitmaps made together (2026-12-28)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## The stall

In the timed run of 2026-12-27 (`logs/lspri-20261227-150045-10164.jsonl`) switching the ROI labels on in the LbL session (3,754 ROIs) kept
the window busy 1.75 s: two paints of ~0.8 s each (`gui.stall`), both in `RoiLabelItem._bitmap`, the five `drawText` calls that make one
label's bitmap (four for the dark halo, one for the text).

## Cause 1: a cache smaller than the label set (fixed first, eva 6eb5c36)

The bitmap cache held at most 2,000 entries and was emptied when full. With 3,754 labels on screen every paint emptied it part-way and
remade every bitmap, so **every** paint with labels on cost the full ~0.5 s (offscreen; 0.8 s in the app): the toggle (two paints), each
pan, zoom and frame step. Now the cache holds a bitmap for every label text in use; bitmaps of texts no longer labelled are dropped when a
new set of labels arrives; hiding the labels (an empty set) keeps them. 3,754 labels offscreen: repeat paint 474-488 -> 26-30 ms.

## Cause 2: making 3,754 bitmaps one by one

Per bitmap ~100 us at 100 % screen scaling: ~27 us making the pixmap and starting a painter, ~25 us for the text, ~12 us for each of the
four halo copies. Measured alternatives for 3,754 labels (offscreen, scaling 1 / 2):

| Way | 100 % | 200 % | Pixels vs today |
|-----|------|------|------|
| Today: a pixmap per label, five `drawText` | 382 ms | 464 ms | - |
| `QImage` per label instead of `QPixmap` | 386 ms | 453 ms | identical |
| `QStaticText` (layout once), five draws | 407 ms | 512 ms | identical |
| One shared image (atlas), one painter, five draws | 252 ms | 327 ms | identical |
| Atlas, text drawn once, halo by numpy | 453 ms | 1,642 ms | within 1/255 (numpy too slow) |
| **Atlas, text drawn once, halo by Qt image compositing** | **58 ms** | **108 ms** | **identical** |

Built (`RoiLabelItem._make_bitmaps` / `_render_atlas`): every bitmap a paint lacks is made in one batch. The texts are drawn once, white
(or the Reorder preview's accent colour), into an atlas (at most 2048 x 1024 device px; more labels make more atlases); a copy tinted to
the halo colour (`CompositionMode_SourceIn`) is laid four times, shifted one pixel each way, under the text; each label's bitmap is cut out.
A gutter between labels keeps what reaches past a label's own bitmap (glyph overhang, halo) out of its neighbour, as the edge of a bitmap of
its own would cut it off. Each text is placed at a whole device pixel and then scaled, so it lands on the same sub-pixel place as in a
bitmap of its own.

**Measured after** (offscreen, 3,754 labels, 1852 x 1079 view): the whole first paint 469-476 -> 150-161 ms; repaints 26 ms (unchanged
from cause 1). The batch alone: 116-128 ms at 100 %, 204-237 ms at 200 % (also measuring the widths once, which the paint needs anyway,
and cutting the bitmaps out, ~25 ms). Tried and dropped: laying the halo behind the text in place (`DestinationOver`) to save one image:
1/255 rounding differences and no faster.

**Pixels**: identical to the per-label way at 100 % and 200 % for every label (pinned by
`tests/integration/test_lspri_roi_label_painting.py`, which keeps the per-label drawing as its reference, over several atlas rows and
images, names, the `R` prefix and the accent colour).

**Uneven screen scaling (125 %, 150 %, 175 %): maintainer's choice, option (i).** A one-logical-pixel halo shift is 1.25-1.75 device px
there, and an image can only be laid at whole device pixels, so the halo is shifted by ``round(dpr)`` device px (1 at 125 %, 2 at 150 %
and 175 %): up to half a screen pixel thinner or thicker than before. The letters themselves are drawn exactly as before (checked: 0 of 600
labels differ with the text alone); where they differ is the halo, and the halo seen through the soft edge pixels of the letters (6-25 % of
a bitmap's pixels). The alternative (ii), the per-label way at uneven scaling, would keep a second code path for no visible gain; even five
draws into a shared image move some letters by one device pixel at uneven scaling (Qt snaps text by its absolute place).

## Not done

- **Making the bitmaps on a worker thread** (option B, agreed in principle): with the first paint at ~0.15 s for 3,754 labels, decided to
  measure in the app first and add it only if the toggle still feels slow or for much larger sessions. Checked that it is possible: a
  `QImage` made on another thread has the same pixels.
- Hiding labels that are too dense to read: not proposed (it would quietly bend what the button does).
