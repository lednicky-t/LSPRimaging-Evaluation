# Spectra: dashed and dotted lines drawn 1 px wide (2026-12-28)

> **Status: history.** A dated record: why things are as they are, not how they are now (the code and [`../CLAUDE.md`](../CLAUDE.md) win). Open work: [`unfinished_ideas_plan_2026-12-04.md`](unfinished_ideas_plan_2026-12-04.md).

## The stall

The timed run of 2026-12-28 (`logs/lspri-20261228-223125-39032.jsonl`) had the Spectra plot as its top stall with 1,996 ROIs shown. The
maintainer's View menu: dotted line, points 4 px, error bars, fits. Offscreen paint of that plot (1,400 x 800 px, synthetic spectra of the
same shape: 27 wavelengths, 200-point fits) split by part:

| What is drawn | ms per paint |
|---|---|
| everything, as in the app | 2,081 |
| only the dotted lines | 1,883 |
| only solid lines | 71 |
| only points / error bars / fits | 29 / 34 / 168 |

So ~90 % of the paint was the dots of the dotted line, drawn 1.5 px wide (`_LINE_WIDTH`, chosen because Qt's own broken styles at one pixel
read as a faint grey line).

## Why a 1.5 px dotted line costs ~30x a 1 px one

Qt has two ways to draw a line:

- **A line 1 px wide** (pyqtgraph's pens are "cosmetic", so 1 px on screen) goes through Qt's *cosmetic stroker*: it walks along the line
  pixel by pixel and sets each pixel. A dash pattern only tells it which pixels to skip; the gaps cost nothing. Dotted is as fast as solid
  (here even a little faster: fewer pixels set).
- **Any wider line** goes through Qt's *general stroker*: the line is first turned into an outline shape, which is then filled. For a broken
  line every dash (every dot) becomes **its own small polygon** (`QDashStroker`), and each polygon is filled separately. The time then grows
  with the number of dots, not with the length of the line.

Measured with plain Qt (`QPainter.drawPath` of 1,996 polylines into a `QImage`, no pyqtgraph; `QPainterPathStroker` element counts):

| Pen | ms | outline elements |
|---|---|---|
| solid 1 px | 107 | (cosmetic: none) |
| dot 1 px | 73 | (cosmetic: none) |
| solid 1.5 px | 223 | 267,464 |
| dot 1.5 px | 1,314 | 5,960,016 |
| dash 1.5 px, pattern 4,3 | 679 | 2,670,257 |
| dash 1.5 px, pattern 8,6 | 404 | 1,408,965 |
| dot 2 px | 1,112 | 4,498,237 |

The time follows the element count: a longer pattern means fewer dashes and a proportionally shorter paint. With antialiasing on (not used
here) a wide broken line is far worse still: 200 lines dotted 1.5 px antialiased took 2.5 s, and 1,996 did not finish in 40 s.

pyqtgraph per style (1,996 ROIs, lines only): solid 1 px 77 ms, 1.5 px 187; dot 1 px 51, 1.5 px 1,608; dash 1 px 67, 1.5 px 1,111. Custom
patterns at 1 px all stay fast: (2, 2) 59 ms, (1, 2) 50, (4, 3) 64, (3, 2, 1, 2) 56.

## What was built (option A, maintainer 2026-12-28)

- `panels/spectra/plot.py` `_line_pen`: a broken style is drawn **1 px** with its own longer pattern, `THIN_DASH_PATTERNS` (pixels on / off):
  dash (6, 4), dot (2, 3), dash-dot (6, 3, 2, 3). A "dot" of 2 px reads as dots at 1 px width, where Qt's (1, 2) looked grey.
- The old look stays available: View menu, under the line styles, **"Thick dashed and dotted lines (slow with many ROIs)"** (remembered,
  `spectra/thick_broken_lines`, default off). Its tool tip says why it is slow (about 1.6 s instead of 0.05 s per redraw at 2,000 ROIs).
  Ticked: Qt's own broken styles at `THICK_BROKEN_WIDTH` = 1.5 px, exactly as before. Solid lines are 1 px either way.
- The View menu's line-style icons are unchanged (they are drawn at icon size, not with these pens).
- Display only: no number changes. An SVG export takes the same pens (a 1 px dashed line in the SVG).

## Measured after (same offscreen paint, 1,996 ROIs)

| Style | App look, 1 px | App look, thick | Lines only, 1 px | Lines only, thick |
|---|---|---|---|---|
| dot | 320 | 2,290 | 58 | 1,886 |
| dash | 288 | 1,610 | 69 | 1,415 |
| dash-dot | 283 | 1,794 | 73 | 1,631 |
| solid | 287 | 285 | 77 | 74 |

The maintainer's look: **2,290 -> 320 ms per repaint** (every cursor step, pan, zoom and redraw). What is left (~0.3 s) is the fits (~170 ms),
points and error bars.

Not seen by eye yet: whether the 1 px patterns read well on the maintainer's screen. The patterns are one line in `plot.py` to change.

Tests: `tests/integration/test_lspri_spectra_panel.py` (thin pens with their pattern; thick on request; remembered).
